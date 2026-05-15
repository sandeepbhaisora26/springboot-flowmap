package io.flowmap.agent;

import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class TraceReporter {
    private static final String ENDPOINT = System.getProperty("flowmap.endpoint", "http://localhost:4000/v1/agent-trace");
    private static final ExecutorService POOL = Executors.newSingleThreadExecutor(r -> {
        Thread t = new Thread(r, "flowmap-reporter");
        t.setDaemon(true);
        return t;
    });

    public static void report(RequestContext ctx, long durationMs) {
        String json = buildJson(ctx, durationMs);
        POOL.submit(() -> {
            try {
                URL url = new URL(ENDPOINT);
                HttpURLConnection conn = (HttpURLConnection) url.openConnection();
                conn.setRequestMethod("POST");
                conn.setRequestProperty("Content-Type", "application/json");
                conn.setDoOutput(true);
                conn.setConnectTimeout(1000);
                conn.setReadTimeout(1000);
                byte[] body = json.getBytes(StandardCharsets.UTF_8);
                conn.setRequestProperty("Content-Length", String.valueOf(body.length));
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(body);
                }
                conn.getInputStream().close();
            } catch (Exception ignored) {
                // FlowMap server might not be running — never fail the app
            }
        });
    }

    private static String buildJson(RequestContext ctx, long durationMs) {
        // Stamp each call's offset from the trace start (in ms) so the UI can
        // place it on a flame-chart time axis.
        for (RequestContext.MethodCall c : ctx.calls) {
            c.startMsFromTrace = Math.max(0, (c.startNs - ctx.startNs) / 1_000_000);
        }

        StringBuilder sb = new StringBuilder(4096);
        sb.append("{");
        sb.append("\"traceId\":\"").append(escape(ctx.requestId)).append("\",");
        sb.append("\"ts\":").append(System.currentTimeMillis()).append(",");
        sb.append("\"endpoint\":\"").append(escape(ctx.httpPath)).append("\",");
        sb.append("\"httpMethod\":\"").append(escape(ctx.httpMethod)).append("\",");
        sb.append("\"httpStatus\":").append(ctx.httpStatus).append(",");
        sb.append("\"durationMs\":").append(durationMs).append(",");
        sb.append("\"schemaVersion\":2,");
        sb.append("\"calls\":[");
        for (int i = 0; i < ctx.calls.size(); i++) {
            if (i > 0) sb.append(",");
            RequestContext.MethodCall c = ctx.calls.get(i);
            sb.append("{");
            sb.append("\"className\":\"").append(escape(c.className)).append("\",");
            sb.append("\"methodName\":\"").append(escape(c.methodName)).append("\",");
            sb.append("\"durationMs\":").append(c.durationMs).append(",");
            sb.append("\"startMs\":").append(c.startMsFromTrace).append(",");
            sb.append("\"depth\":").append(c.depth).append(",");

            // Args as an array of {name, value:<json>}.
            sb.append("\"args\":[");
            int argLen = c.argsJson == null ? 0 : c.argsJson.length;
            for (int j = 0; j < argLen; j++) {
                if (j > 0) sb.append(',');
                sb.append("{");
                if (c.paramNames != null && c.paramNames[j] != null) {
                    sb.append("\"name\":\"").append(escape(c.paramNames[j])).append("\",");
                }
                sb.append("\"value\":");
                String v = c.argsJson[j];
                sb.append(v == null ? "null" : v);
                sb.append("}");
            }
            sb.append("],");

            // Return value as raw JSON (or null).
            sb.append("\"return\":");
            sb.append(c.returnJson == null ? "null" : c.returnJson);

            // Exception detail as raw JSON object (or null).
            if (c.exceptionJson != null) {
                sb.append(",\"exception\":").append(c.exceptionJson);
            }
            // Legacy field for backwards compatibility.
            if (c.errorMessage != null) {
                sb.append(",\"error\":\"").append(escape(c.errorMessage)).append("\"");
            }
            sb.append("}");
        }
        sb.append("]}");
        return sb.toString();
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
}
