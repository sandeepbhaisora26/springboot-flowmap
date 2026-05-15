package io.flowmap.indexer;

import com.fasterxml.jackson.annotation.JsonInclude;

import java.util.*;

/**
 * In-memory + JSON shape of the static index. Field names are intentionally
 * camelCase so Python consumers can read it as-is.
 */
@JsonInclude(JsonInclude.Include.NON_NULL)
public final class IndexModel {

    public int schemaVersion = 1;
    public String projectRoot;
    public List<String> sourceRoots = new ArrayList<>();
    public ScanStats scanStats = new ScanStats();
    public List<ClassInfo> classes = new ArrayList<>();

    @JsonInclude(JsonInclude.Include.NON_NULL)
    public static final class ScanStats {
        public int files;
        public int parseErrors;
        public int classes;
        public int methods;
        public int calls;
        public int callsResolved;
        public int callsUnresolved;
        public long elapsedMs;
    }

    @JsonInclude(JsonInclude.Include.NON_NULL)
    public static final class ClassInfo {
        public String fqn;
        public String simpleName;
        public String pkg;
        public String sourcePath;
        public int startLine;
        public int endLine;
        public String kind;                 // "class" | "interface" | "enum" | "annotation"
        public boolean isAbstract;
        public List<String> annotations = new ArrayList<>();
        public List<Annotation> annotationDetails = new ArrayList<>();
        public String superClass;
        public List<String> interfaces = new ArrayList<>();
        public List<FieldInfo> fields = new ArrayList<>();
        public List<MethodInfo> methods = new ArrayList<>();
    }

    @JsonInclude(JsonInclude.Include.NON_NULL)
    public static final class FieldInfo {
        public String name;
        public String type;                 // resolved FQN if possible, else raw
        public String typeSimple;
        public List<String> annotations = new ArrayList<>();
        public List<Annotation> annotationDetails = new ArrayList<>();
        public Boolean isStatic;
        public Boolean isFinal;
    }

    @JsonInclude(JsonInclude.Include.NON_NULL)
    public static final class MethodInfo {
        public String name;
        public String returnType;
        public String returnTypeSimple;
        public List<Param> params = new ArrayList<>();
        public List<String> annotations = new ArrayList<>();
        public List<Annotation> annotationDetails = new ArrayList<>();
        public int startLine;
        public int endLine;
        public String visibility;            // "public" | "protected" | "private" | "package"
        public Boolean isStatic;
        public Boolean isAbstract;
        public List<CallSite> calls = new ArrayList<>();
        public List<Branch> branches = new ArrayList<>();
        public List<String> throwsTypes = new ArrayList<>();
    }

    @JsonInclude(JsonInclude.Include.NON_NULL)
    public static final class Param {
        public String name;
        public String type;
        public String typeSimple;
        public List<String> annotations = new ArrayList<>();
        public List<Annotation> annotationDetails = new ArrayList<>();
    }

    @JsonInclude(JsonInclude.Include.NON_NULL)
    public static final class CallSite {
        public String calleeClassFqn;
        public String calleeClassSimple;
        public String calleeMethod;
        public List<String> argTypes = new ArrayList<>();
        public String returnType;
        public String receiverExpr;          // raw text of the receiver expression
        public String receiverKind;          // "field" | "param" | "local" | "static" | "this" | "chain" | "unknown"
        public int line;
        public boolean conditional;          // true if inside an if/else/switch/catch/loop guard
        public String conditionPath;         // optional label of the branch ("if", "else", "case X", "catch", "loop")
        public boolean resolved;             // whether JavaParser resolved the call
        public String rawText;               // original source snippet, useful when unresolved
    }

    @JsonInclude(JsonInclude.Include.NON_NULL)
    public static final class Branch {
        public String kind;                  // "if" | "else" | "switch-case" | "switch-default" | "try" | "catch" | "loop" | "ternary"
        public int line;
        public String condition;             // expression text if applicable
    }

    @JsonInclude(JsonInclude.Include.NON_NULL)
    public static final class Annotation {
        public String name;
        public Map<String, String> members = new LinkedHashMap<>();
    }
}
