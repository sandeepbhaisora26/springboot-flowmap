package io.flowmap.agent;

import java.util.ArrayList;
import java.util.List;

public class RequestContext {
    public final String requestId;
    public final long startNs;
    public String httpMethod;
    public String httpPath;
    public int httpStatus;
    public final List<MethodCall> calls = new ArrayList<>();

    public RequestContext(String requestId) {
        this.requestId = requestId;
        this.startNs = System.nanoTime();
    }

    public static class MethodCall {
        public final String className;
        public final String methodName;
        public final String[] paramNames;        // optional, may be null if unknown
        public final String[] argsJson;           // per-arg JSON snapshot, captured at enter
        public String returnJson;                 // JSON snapshot of return value
        public String exceptionJson;              // JSON {class,message,stack} when thrown
        public String errorMessage;               // legacy string form (also populated)
        public final long startNs;
        public long startMsFromTrace;             // computed at report time
        public long durationMs;
        public final int depth;

        public MethodCall(String className, String methodName,
                          String[] paramNames, String[] argsJson, int depth) {
            this.className = className;
            this.methodName = methodName;
            this.paramNames = paramNames;
            this.argsJson = argsJson;
            this.startNs = System.nanoTime();
            this.depth = depth;
        }
    }
}