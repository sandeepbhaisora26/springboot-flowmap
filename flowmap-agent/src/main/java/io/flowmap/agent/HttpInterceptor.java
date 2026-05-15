package io.flowmap.agent;

import net.bytebuddy.asm.Advice;

public class HttpInterceptor {

    @Advice.OnMethodEnter
    public static void onEnter(
            @Advice.Argument(0) Object request,
            @Advice.Argument(1) Object response
    ) {
        try {
            String method = (String) request.getClass().getMethod("getMethod").invoke(request);
            String uri    = (String) request.getClass().getMethod("getRequestURI").invoke(request);
            RequestContextHolder.start(method, uri);
        } catch (Exception ignored) {
            RequestContextHolder.start("?", "?");
        }
    }

    @Advice.OnMethodExit(onThrowable = Throwable.class)
    public static void onExit(
            @Advice.Argument(1) Object response,
            @Advice.Thrown Throwable thrown
    ) {
        try {
            if (thrown == null) {
                int status = (int) response.getClass().getMethod("getStatus").invoke(response);
                RequestContextHolder.end(status);
            } else {
                RequestContextHolder.end(500);
            }
        } catch (Exception ignored) {
            RequestContextHolder.end(0);
        }

        RequestContext ctx = RequestContextHolder.get();
        if (ctx != null) {
            long durationMs = (System.nanoTime() - ctx.startNs) / 1_000_000;
            TraceReporter.report(ctx, durationMs);
        }
        RequestContextHolder.clear();
    }
}
