package io.flowmap.agent;

import java.lang.reflect.Field;
import java.lang.reflect.Modifier;
import java.util.Collection;
import java.util.Date;
import java.util.IdentityHashMap;
import java.util.Map;

/**
 * Hand-rolled JSON serializer for trace payloads. Designed to NEVER throw
 * and never trigger user-visible side effects (no toString() on user types,
 * no getter calls — pure field-reflection on declared fields only).
 *
 * Caps are deliberately tight; the goal is "enough for a debugger view",
 * not faithful serialization.
 */
public final class JsonSerializer {

    public static final int MAX_DEPTH        = 5;
    public static final int MAX_COLLECTION   = 12;
    public static final int MAX_FIELDS       = 24;
    public static final int MAX_STRING       = 500;
    public static final int MAX_TOTAL_CHARS  = 8_000;

    /** Top-level entry: returns a JSON value (object/array/scalar) as a string. */
    public static String toJson(Object obj) {
        StringBuilder sb = new StringBuilder(256);
        Ctx ctx = new Ctx(sb);
        try {
            write(obj, 0, ctx);
        } catch (Throwable t) {
            // Last-resort: emit whatever we managed plus a sentinel.
            if (sb.length() == 0) {
                return "\"<unserializable: " + escape(t.getClass().getSimpleName()) + ">\"";
            }
            sb.append("\"<truncated:error>\"");
        }
        return sb.toString();
    }

    /** Write a thrown exception as JSON: {class, message, stack:[...]}. */
    public static String exceptionJson(Throwable t) {
        if (t == null) return "null";
        StringBuilder sb = new StringBuilder(512);
        sb.append("{\"class\":\"").append(escape(t.getClass().getName()))
                .append("\",\"message\":");
        appendString(sb, t.getMessage(), MAX_STRING);
        sb.append(",\"stack\":[");
        StackTraceElement[] stack = t.getStackTrace();
        int limit = Math.min(stack.length, 12);
        for (int i = 0; i < limit; i++) {
            if (i > 0) sb.append(',');
            sb.append('"').append(escape(stack[i].toString())).append('"');
        }
        sb.append(']');
        // Include the cause shallowly (one level).
        Throwable cause = t.getCause();
        if (cause != null && cause != t) {
            sb.append(",\"cause\":{\"class\":\"").append(escape(cause.getClass().getName()))
                    .append("\",\"message\":");
            appendString(sb, cause.getMessage(), MAX_STRING);
            sb.append('}');
        }
        sb.append('}');
        return sb.toString();
    }

    // ─── Internals ─────────────────────────────────────────────────────────

    private static final class Ctx {
        final StringBuilder out;
        final IdentityHashMap<Object, Boolean> seen = new IdentityHashMap<>();
        boolean budgetExceeded;

        Ctx(StringBuilder out) { this.out = out; }
    }

    private static void write(Object obj, int depth, Ctx ctx) {
        if (ctx.budgetExceeded || ctx.out.length() >= MAX_TOTAL_CHARS) {
            // Tag once and stop appending.
            if (!ctx.budgetExceeded) {
                ctx.out.append("\"<truncated:budget>\"");
                ctx.budgetExceeded = true;
            }
            return;
        }

        if (obj == null) { ctx.out.append("null"); return; }

        if (isScalar(obj)) { writeScalar(obj, ctx.out); return; }

        if (depth >= MAX_DEPTH) {
            ctx.out.append("\"<truncated:depth ").append(obj.getClass().getSimpleName()).append(">\"");
            return;
        }

        if (ctx.seen.containsKey(obj)) {
            ctx.out.append("\"<cycle:").append(obj.getClass().getSimpleName()).append(">\"");
            return;
        }
        ctx.seen.put(obj, Boolean.TRUE);

        try {
            if (obj instanceof Map) { writeMap((Map<?, ?>) obj, depth, ctx); return; }
            if (obj instanceof Collection) { writeCollection((Collection<?>) obj, depth, ctx); return; }
            if (obj.getClass().isArray()) { writeArray(obj, depth, ctx); return; }
            // Bean fallback: reflective field walk.
            writeBean(obj, depth, ctx);
        } finally {
            ctx.seen.remove(obj);
        }
    }

    private static boolean isScalar(Object obj) {
        if (obj == null) return true;
        if (obj instanceof CharSequence) return true;
        if (obj instanceof Number) return true;
        if (obj instanceof Boolean) return true;
        if (obj instanceof Character) return true;
        if (obj instanceof Date) return true;
        if (obj instanceof Enum) return true;
        if (obj instanceof java.time.temporal.Temporal) return true;
        if (obj instanceof java.util.UUID) return true;
        Class<?> cls = obj.getClass();
        return cls.isPrimitive();
    }

    private static void writeScalar(Object obj, StringBuilder out) {
        if (obj instanceof Number || obj instanceof Boolean) {
            out.append(obj.toString());
            return;
        }
        if (obj instanceof Character) {
            appendString(out, String.valueOf((char) (Character) obj), 1);
            return;
        }
        if (obj instanceof Date) {
            // Use millis since epoch — UI can format.
            out.append(((Date) obj).getTime());
            return;
        }
        if (obj instanceof Enum) {
            appendString(out, ((Enum<?>) obj).name(), 64);
            return;
        }
        // CharSequence, Temporal, UUID, primitives → wrap as string.
        appendString(out, obj.toString(), MAX_STRING);
    }

    private static void writeMap(Map<?, ?> map, int depth, Ctx ctx) {
        ctx.out.append('{');
        int written = 0;
        for (Map.Entry<?, ?> e : map.entrySet()) {
            if (written >= MAX_COLLECTION) {
                appendOverflow(ctx, ", \"__truncated\":" + (map.size() - MAX_COLLECTION));
                break;
            }
            if (written > 0) ctx.out.append(',');
            Object k = e.getKey();
            String keyStr = k == null ? "null" : (k instanceof CharSequence ? k.toString() : k.toString());
            appendString(ctx.out, keyStr, 80);
            ctx.out.append(':');
            write(e.getValue(), depth + 1, ctx);
            written++;
            if (ctx.budgetExceeded) break;
        }
        ctx.out.append('}');
    }

    private static void writeCollection(Collection<?> col, int depth, Ctx ctx) {
        // Hibernate lazy-collection guard: their toString() is fine but iteration
        // would trigger a DB load. Heuristic: a PersistentBag/PersistentList that
        // isn't initialised. We can detect via class name.
        if (isUninitializedLazy(col)) {
            ctx.out.append("\"<lazy:").append(col.getClass().getSimpleName()).append(">\"");
            return;
        }

        ctx.out.append('[');
        int written = 0;
        for (Object v : col) {
            if (written >= MAX_COLLECTION) {
                appendOverflow(ctx, ", \"__truncated:" + (col.size() - MAX_COLLECTION) + "\"");
                break;
            }
            if (written > 0) ctx.out.append(',');
            write(v, depth + 1, ctx);
            written++;
            if (ctx.budgetExceeded) break;
        }
        ctx.out.append(']');
    }

    private static void writeArray(Object arr, int depth, Ctx ctx) {
        int len = java.lang.reflect.Array.getLength(arr);
        ctx.out.append('[');
        int limit = Math.min(len, MAX_COLLECTION);
        for (int i = 0; i < limit; i++) {
            if (i > 0) ctx.out.append(',');
            write(java.lang.reflect.Array.get(arr, i), depth + 1, ctx);
            if (ctx.budgetExceeded) break;
        }
        if (len > limit) {
            ctx.out.append(",\"__truncated:").append(len - limit).append("\"");
        }
        ctx.out.append(']');
    }

    private static void writeBean(Object obj, int depth, Ctx ctx) {
        Class<?> cls = obj.getClass();

        // Spring/Hibernate proxy / CGLIB / Java proxy — emit class only.
        String name = cls.getName();
        if (isProxyClassName(name) || name.startsWith("java.lang.reflect.Proxy")) {
            ctx.out.append("\"<proxy:").append(escape(cls.getSuperclass() != null ? cls.getSuperclass().getName() : name)).append(">\"");
            return;
        }

        ctx.out.append("{\"__type\":");
        appendString(ctx.out, cls.getSimpleName(), 80);

        int written = 0;
        Class<?> c = cls;
        outer:
        while (c != null && c != Object.class) {
            Field[] fields;
            try {
                fields = c.getDeclaredFields();
            } catch (Throwable t) {
                break;
            }
            for (Field f : fields) {
                if (written >= MAX_FIELDS) {
                    ctx.out.append(",\"__truncated\":true");
                    break outer;
                }
                int mods = f.getModifiers();
                if (Modifier.isStatic(mods) || Modifier.isTransient(mods)) continue;
                if (f.isSynthetic()) continue;
                // Skip Hibernate / Lombok scaffolding fields.
                String fname = f.getName();
                if (fname.startsWith("$") || fname.startsWith("_$") || "this$0".equals(fname)) continue;

                Object value;
                try {
                    f.setAccessible(true);
                    value = f.get(obj);
                } catch (Throwable t) {
                    continue;
                }

                ctx.out.append(',');
                appendString(ctx.out, fname, 80);
                ctx.out.append(':');
                write(value, depth + 1, ctx);
                written++;
                if (ctx.budgetExceeded) break outer;
            }
            c = c.getSuperclass();
        }
        ctx.out.append('}');
    }

    private static boolean isProxyClassName(String name) {
        return name.contains("$$EnhancerByCGLIB$$")
            || name.contains("$$EnhancerBySpringCGLIB$$")
            || name.contains("$HibernateProxy$")
            || name.contains("ByteBuddy");
    }

    private static boolean isUninitializedLazy(Collection<?> col) {
        String cn = col.getClass().getName();
        if (!(cn.startsWith("org.hibernate.collection") || cn.startsWith("org.eclipse.persistence"))) {
            return false;
        }
        // We can't safely call isInitialized() without classloader knowledge.
        // Be conservative — touching size() on an uninitialized lazy collection
        // also triggers a load. We treat all such collections as opaque.
        return true;
    }

    private static void appendOverflow(Ctx ctx, String tag) {
        ctx.out.append(tag);
    }

    private static void appendString(StringBuilder out, String s, int max) {
        if (s == null) { out.append("null"); return; }
        boolean truncated = s.length() > max;
        if (truncated) s = s.substring(0, max);
        out.append('"').append(escape(s));
        if (truncated) out.append("…");
        out.append('"');
    }

    private static String escape(String s) {
        if (s == null) return "";
        StringBuilder sb = new StringBuilder(s.length() + 8);
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"':  sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\n': sb.append("\\n");  break;
                case '\r': sb.append("\\r");  break;
                case '\t': sb.append("\\t");  break;
                case '\b': sb.append("\\b");  break;
                case '\f': sb.append("\\f");  break;
                default:
                    if (c < 0x20) {
                        sb.append(String.format("\\u%04x", (int) c));
                    } else {
                        sb.append(c);
                    }
            }
        }
        return sb.toString();
    }

    private JsonSerializer() {}
}
