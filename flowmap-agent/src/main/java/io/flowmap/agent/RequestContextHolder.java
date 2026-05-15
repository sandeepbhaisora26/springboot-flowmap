package io.flowmap.agent;

import java.util.ArrayDeque;
import java.util.Deque;
import java.util.UUID;

public class RequestContextHolder {
    private static final ThreadLocal<RequestContext> CTX = new ThreadLocal<>();
    private static final ThreadLocal<Deque<Integer>> DEPTH = new ThreadLocal<>();

    public static RequestContext start(String httpMethod, String httpPath) {
        RequestContext ctx = new RequestContext(UUID.randomUUID().toString().replace("-", "").substring(0, 16));
        ctx.httpMethod = httpMethod;
        ctx.httpPath = httpPath;
        CTX.set(ctx);
        DEPTH.set(new ArrayDeque<>());
        DEPTH.get().push(0);
        return ctx;
    }

    public static RequestContext get() {
        return CTX.get();
    }

    public static void end(int status) {
        RequestContext ctx = CTX.get();
        if (ctx != null) ctx.httpStatus = status;
    }

    public static void clear() {
        CTX.remove();
        DEPTH.remove();
    }

    public static int currentDepth() {
        Deque<Integer> d = DEPTH.get();
        return d == null || d.isEmpty() ? 0 : d.peek();
    }

    public static void pushDepth() {
        Deque<Integer> d = DEPTH.get();
        if (d != null) d.push(d.isEmpty() ? 1 : d.peek() + 1);
    }

    public static void popDepth() {
        Deque<Integer> d = DEPTH.get();
        if (d != null && !d.isEmpty()) d.pop();
    }
}
