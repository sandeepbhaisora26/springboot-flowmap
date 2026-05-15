package io.flowmap.agent;

import net.bytebuddy.asm.Advice;

import java.lang.reflect.Method;
import java.lang.reflect.Parameter;

public class ServiceInterceptor {

    @Advice.OnMethodEnter
    public static long onEnter(
            @Advice.Origin Method method,
            @Advice.AllArguments Object[] args
    ) {
        RequestContext ctx = RequestContextHolder.get();
        if (ctx == null) return -1L;

        RequestContextHolder.pushDepth();
        int depth = RequestContextHolder.currentDepth();

        String[] argsJson;
        String[] paramNames;
        if (args == null || args.length == 0) {
            argsJson = new String[0];
            paramNames = new String[0];
        } else {
            argsJson = new String[args.length];
            paramNames = new String[args.length];
            Parameter[] params = null;
            try { params = method.getParameters(); } catch (Throwable ignored) {}
            for (int i = 0; i < args.length; i++) {
                argsJson[i] = JsonSerializer.toJson(args[i]);
                if (params != null && i < params.length) {
                    try { paramNames[i] = params[i].getName(); } catch (Throwable ignored) {}
                }
            }
        }

        String className = method.getDeclaringClass().getSimpleName();
        RequestContext.MethodCall call = new RequestContext.MethodCall(
                className, method.getName(), paramNames, argsJson, depth
        );
        ctx.calls.add(call);
        return System.nanoTime();
    }

    @Advice.OnMethodExit(onThrowable = Throwable.class)
    public static void onExit(
            @Advice.Origin Method method,
            @Advice.Return(typing = net.bytebuddy.implementation.bytecode.assign.Assigner.Typing.DYNAMIC) Object returnValue,
            @Advice.Thrown Throwable thrown,
            @Advice.Enter long startNs
    ) {
        RequestContext ctx = RequestContextHolder.get();
        if (ctx == null || startNs < 0) return;

        RequestContextHolder.popDepth();

        String className = method.getDeclaringClass().getSimpleName();
        String methodName = method.getName();

        // Find the matching enter entry (the most recent unfinished call to
        // the same class+method). durationMs == 0 is our "still open" sentinel.
        for (int i = ctx.calls.size() - 1; i >= 0; i--) {
            RequestContext.MethodCall call = ctx.calls.get(i);
            if (call.className.equals(className) && call.methodName.equals(methodName) && call.durationMs == 0) {
                call.durationMs = Math.max(1, (System.nanoTime() - startNs) / 1_000_000);
                if (thrown != null) {
                    call.exceptionJson = JsonSerializer.exceptionJson(thrown);
                    call.errorMessage  = thrown.getClass().getSimpleName() + ": " + thrown.getMessage();
                } else {
                    call.returnJson = JsonSerializer.toJson(returnValue);
                }
                break;
            }
        }
    }
}
