package io.flowmap.indexer;

import com.github.javaparser.JavaParser;
import com.github.javaparser.ParseResult;
import com.github.javaparser.ParserConfiguration;
import com.github.javaparser.Position;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Modifier;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.NodeList;
import com.github.javaparser.ast.body.*;
import com.github.javaparser.ast.expr.*;
import com.github.javaparser.ast.stmt.*;
import com.github.javaparser.ast.type.Type;
import com.github.javaparser.resolution.declarations.*;
import com.github.javaparser.resolution.types.ResolvedType;
import com.github.javaparser.symbolsolver.JavaSymbolSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.*;

import java.io.IOException;
import java.nio.file.*;
import java.util.*;
import java.util.stream.Stream;

import io.flowmap.indexer.IndexModel.*;

/**
 * Walks source roots, parses each .java file with JavaParser + symbol solver,
 * and builds an {@link IndexModel}.
 */
final class ProjectScanner {

    private final Path projectRoot;
    private final List<Path> sourceRoots;
    private final List<Path> jars;
    private final JavaParser parser;

    ProjectScanner(Path projectRoot, List<Path> sourceRoots, List<Path> jars) {
        this.projectRoot = projectRoot;
        this.sourceRoots = sourceRoots;
        this.jars = jars;

        CombinedTypeSolver solver = new CombinedTypeSolver();
        solver.add(new ReflectionTypeSolver(false));
        for (Path root : sourceRoots) {
            try {
                solver.add(new JavaParserTypeSolver(root));
            } catch (Exception e) {
                System.err.println("warn: failed to add source root " + root + ": " + e.getMessage());
            }
        }
        for (Path jar : jars) {
            try {
                solver.add(new JarTypeSolver(jar));
            } catch (Exception e) {
                // Skip unreadable jars silently — these are usually missing optional deps.
            }
        }

        ParserConfiguration cfg = new ParserConfiguration()
                .setLanguageLevel(ParserConfiguration.LanguageLevel.JAVA_17)
                .setSymbolResolver(new JavaSymbolSolver(solver));
        this.parser = new JavaParser(cfg);
    }

    IndexModel scan() {
        IndexModel model = new IndexModel();
        model.projectRoot = projectRoot.toString();
        for (Path root : sourceRoots) model.sourceRoots.add(root.toString());

        List<Path> files = new ArrayList<>();
        for (Path root : sourceRoots) {
            try (Stream<Path> stream = Files.walk(root)) {
                stream.filter(p -> p.toString().endsWith(".java") && Files.isRegularFile(p))
                        .forEach(files::add);
            } catch (IOException e) {
                System.err.println("warn: walk failed on " + root + ": " + e.getMessage());
            }
        }
        model.scanStats.files = files.size();

        for (Path file : files) {
            try {
                ParseResult<CompilationUnit> result = parser.parse(file);
                if (!result.isSuccessful() || !result.getResult().isPresent()) {
                    model.scanStats.parseErrors++;
                    continue;
                }
                CompilationUnit cu = result.getResult().get();
                String pkg = cu.getPackageDeclaration()
                        .map(p -> p.getNameAsString()).orElse("");
                for (TypeDeclaration<?> td : cu.findAll(TypeDeclaration.class)) {
                    if (td instanceof ClassOrInterfaceDeclaration || td instanceof EnumDeclaration
                            || td instanceof AnnotationDeclaration) {
                        ClassInfo ci = extractClass(td, pkg, file, model);
                        if (ci != null) model.classes.add(ci);
                    }
                }
            } catch (Exception e) {
                model.scanStats.parseErrors++;
                System.err.println("warn: failed parsing " + file + ": " + e.getMessage());
            }
        }

        return model;
    }

    private ClassInfo extractClass(TypeDeclaration<?> td, String pkg, Path file, IndexModel model) {
        ClassInfo ci = new ClassInfo();
        ci.simpleName = td.getNameAsString();
        ci.pkg = pkg;
        ci.fqn = pkg.isEmpty() ? ci.simpleName : pkg + "." + ci.simpleName;
        ci.sourcePath = file.toString();
        ci.startLine = td.getBegin().map(p -> p.line).orElse(0);
        ci.endLine = td.getEnd().map(p -> p.line).orElse(0);

        if (td instanceof ClassOrInterfaceDeclaration) {
            ClassOrInterfaceDeclaration coid = (ClassOrInterfaceDeclaration) td;
            ci.kind = coid.isInterface() ? "interface" : "class";
            ci.isAbstract = coid.isAbstract();
            if (!coid.isInterface() && !coid.getExtendedTypes().isEmpty()) {
                ci.superClass = resolveTypeFqn(coid.getExtendedTypes(0));
            }
            for (Type it : coid.getImplementedTypes()) ci.interfaces.add(resolveTypeFqn(it));
            if (coid.isInterface()) {
                for (Type ext : coid.getExtendedTypes()) ci.interfaces.add(resolveTypeFqn(ext));
            }
        } else if (td instanceof EnumDeclaration) {
            ci.kind = "enum";
        } else if (td instanceof AnnotationDeclaration) {
            ci.kind = "annotation";
        } else {
            ci.kind = "class";
        }

        for (AnnotationExpr a : td.getAnnotations()) {
            Annotation ann = annotation(a);
            ci.annotations.add(ann.name);
            ci.annotationDetails.add(ann);
        }

        for (BodyDeclaration<?> member : td.getMembers()) {
            if (member instanceof FieldDeclaration) {
                addFields(ci, (FieldDeclaration) member);
            } else if (member instanceof MethodDeclaration) {
                MethodInfo mi = extractMethod((MethodDeclaration) member, model);
                if (mi != null) {
                    ci.methods.add(mi);
                    model.scanStats.methods++;
                }
            } else if (member instanceof ConstructorDeclaration) {
                MethodInfo mi = extractConstructor((ConstructorDeclaration) member, ci.simpleName, model);
                if (mi != null) {
                    ci.methods.add(mi);
                    model.scanStats.methods++;
                }
            }
        }

        model.scanStats.classes++;
        return ci;
    }

    private void addFields(ClassInfo ci, FieldDeclaration fd) {
        List<Annotation> anns = new ArrayList<>();
        List<String> annNames = new ArrayList<>();
        for (AnnotationExpr a : fd.getAnnotations()) {
            Annotation ann = annotation(a);
            anns.add(ann);
            annNames.add(ann.name);
        }
        boolean isStatic = fd.isStatic();
        boolean isFinal = fd.isFinal();

        for (VariableDeclarator vd : fd.getVariables()) {
            FieldInfo fi = new FieldInfo();
            fi.name = vd.getNameAsString();
            fi.type = resolveTypeFqn(vd.getType());
            fi.typeSimple = vd.getTypeAsString();
            fi.annotations = new ArrayList<>(annNames);
            fi.annotationDetails = new ArrayList<>(anns);
            if (isStatic) fi.isStatic = true;
            if (isFinal) fi.isFinal = true;
            ci.fields.add(fi);
        }
    }

    private MethodInfo extractMethod(MethodDeclaration md, IndexModel model) {
        MethodInfo mi = new MethodInfo();
        mi.name = md.getNameAsString();
        mi.returnType = resolveTypeFqn(md.getType());
        mi.returnTypeSimple = md.getType().asString();
        mi.startLine = md.getBegin().map(p -> p.line).orElse(0);
        mi.endLine = md.getEnd().map(p -> p.line).orElse(0);
        mi.visibility = visibility(md.getModifiers());
        if (md.isStatic()) mi.isStatic = true;
        if (md.isAbstract()) mi.isAbstract = true;

        for (AnnotationExpr a : md.getAnnotations()) {
            Annotation ann = annotation(a);
            mi.annotations.add(ann.name);
            mi.annotationDetails.add(ann);
        }
        for (Parameter p : md.getParameters()) {
            Param pi = new Param();
            pi.name = p.getNameAsString();
            pi.type = resolveTypeFqn(p.getType());
            pi.typeSimple = p.getType().asString();
            for (AnnotationExpr a : p.getAnnotations()) {
                Annotation ann = annotation(a);
                pi.annotations.add(ann.name);
                pi.annotationDetails.add(ann);
            }
            mi.params.add(pi);
        }
        for (com.github.javaparser.ast.type.ReferenceType t : md.getThrownExceptions()) {
            mi.throwsTypes.add(resolveTypeFqn(t));
        }

        md.getBody().ifPresent(body -> {
            extractCalls(body, mi, model);
            extractBranches(body, mi);
        });

        return mi;
    }

    private MethodInfo extractConstructor(ConstructorDeclaration cd, String simpleName, IndexModel model) {
        MethodInfo mi = new MethodInfo();
        mi.name = "<init>";
        mi.returnType = simpleName;
        mi.returnTypeSimple = simpleName;
        mi.startLine = cd.getBegin().map(p -> p.line).orElse(0);
        mi.endLine = cd.getEnd().map(p -> p.line).orElse(0);
        mi.visibility = visibility(cd.getModifiers());
        for (AnnotationExpr a : cd.getAnnotations()) {
            Annotation ann = annotation(a);
            mi.annotations.add(ann.name);
            mi.annotationDetails.add(ann);
        }
        for (Parameter p : cd.getParameters()) {
            Param pi = new Param();
            pi.name = p.getNameAsString();
            pi.type = resolveTypeFqn(p.getType());
            pi.typeSimple = p.getType().asString();
            mi.params.add(pi);
        }
        extractCalls(cd.getBody(), mi, model);
        extractBranches(cd.getBody(), mi);
        return mi;
    }

    private void extractCalls(Node body, MethodInfo mi, IndexModel model) {
        for (MethodCallExpr call : body.findAll(MethodCallExpr.class)) {
            CallSite cs = new CallSite();
            cs.calleeMethod = call.getNameAsString();
            cs.line = call.getBegin().map(p -> p.line).orElse(0);
            cs.rawText = truncate(call.toString(), 240);

            Optional<Expression> scope = call.getScope();
            if (scope.isPresent()) {
                String scopeText = scope.get().toString();
                cs.receiverExpr = truncate(scopeText, 120);
                cs.receiverKind = classifyReceiver(scope.get(), scopeText);
            } else {
                cs.receiverExpr = "this";
                cs.receiverKind = "this";
            }

            // Resolve via symbol solver
            try {
                ResolvedMethodDeclaration resolved = call.resolve();
                cs.calleeClassFqn = resolved.declaringType().getQualifiedName();
                cs.calleeClassSimple = resolved.declaringType().getName();
                cs.calleeMethod = resolved.getName();
                try {
                    cs.returnType = resolved.getReturnType().describe();
                } catch (Exception ignored) {}
                for (int i = 0; i < resolved.getNumberOfParams(); i++) {
                    try {
                        cs.argTypes.add(resolved.getParam(i).getType().describe());
                    } catch (Exception ignored) {
                        cs.argTypes.add("?");
                    }
                }
                cs.resolved = true;
                model.scanStats.callsResolved++;
            } catch (Throwable t) {
                // Overload resolution often fails when one or more arg types
                // can't be resolved (typical with Lombok-generated accessors).
                // Fall back to the receiver type: if we can figure out what
                // type `receiver` is, we can name-match the method on it.
                boolean resolved = tryResolveByReceiver(call, scope.orElse(null), cs);
                if (resolved) {
                    model.scanStats.callsResolved++;
                } else {
                    cs.resolved = false;
                    model.scanStats.callsUnresolved++;
                }
            }

            BranchContext ctx = branchContext(call);
            cs.conditional = ctx.conditional;
            cs.conditionPath = ctx.path;

            mi.calls.add(cs);
            model.scanStats.calls++;
        }
    }

    private void extractBranches(Node body, MethodInfo mi) {
        for (IfStmt iff : body.findAll(IfStmt.class)) {
            Branch b = new Branch();
            b.kind = "if";
            b.line = iff.getBegin().map(p -> p.line).orElse(0);
            b.condition = truncate(iff.getCondition().toString(), 160);
            mi.branches.add(b);
            iff.getElseStmt().ifPresent(es -> {
                Branch eb = new Branch();
                eb.kind = "else";
                eb.line = es.getBegin().map(p -> p.line).orElse(0);
                mi.branches.add(eb);
            });
        }
        for (SwitchStmt sw : body.findAll(SwitchStmt.class)) {
            for (SwitchEntry e : sw.getEntries()) {
                Branch b = new Branch();
                b.kind = e.getLabels().isEmpty() ? "switch-default" : "switch-case";
                b.line = e.getBegin().map(p -> p.line).orElse(0);
                if (!e.getLabels().isEmpty()) {
                    b.condition = truncate(e.getLabels().get(0).toString(), 80);
                }
                mi.branches.add(b);
            }
        }
        for (TryStmt ts : body.findAll(TryStmt.class)) {
            Branch tb = new Branch();
            tb.kind = "try";
            tb.line = ts.getBegin().map(p -> p.line).orElse(0);
            mi.branches.add(tb);
            for (CatchClause cc : ts.getCatchClauses()) {
                Branch cb = new Branch();
                cb.kind = "catch";
                cb.line = cc.getBegin().map(p -> p.line).orElse(0);
                cb.condition = cc.getParameter().getType().asString();
                mi.branches.add(cb);
            }
        }
        for (ForStmt fs : body.findAll(ForStmt.class)) addLoop(mi, fs);
        for (ForEachStmt fe : body.findAll(ForEachStmt.class)) addLoop(mi, fe);
        for (WhileStmt ws : body.findAll(WhileStmt.class)) addLoop(mi, ws);
        for (DoStmt ds : body.findAll(DoStmt.class)) addLoop(mi, ds);
    }

    private void addLoop(MethodInfo mi, Node loop) {
        Branch b = new Branch();
        b.kind = "loop";
        b.line = loop.getBegin().map(p -> p.line).orElse(0);
        mi.branches.add(b);
    }

    /**
     * Fallback resolver: when overload resolution fails (often because a
     * Lombok-generated accessor on an arg can't be resolved), try to figure
     * out the receiver's type and name-match the called method on it.
     *
     * Less precise — won't disambiguate overloads — but vastly better than
     * "unresolved".
     */
    private static boolean tryResolveByReceiver(MethodCallExpr call, Expression scope, CallSite cs) {
        if (scope == null) return false;
        try {
            ResolvedType scopeType = scope.calculateResolvedType();
            if (!scopeType.isReferenceType()) return false;
            ResolvedReferenceTypeDeclaration decl = scopeType.asReferenceType()
                    .getTypeDeclaration().orElse(null);
            if (decl == null) return false;

            String methodName = call.getNameAsString();

            // Walk declared methods on the type and its supertypes.
            ResolvedMethodDeclaration match = null;
            for (ResolvedMethodDeclaration m : decl.getDeclaredMethods()) {
                if (m.getName().equals(methodName)) {
                    match = m;
                    break;
                }
            }
            if (match == null) {
                for (com.github.javaparser.resolution.types.ResolvedReferenceType anc
                        : decl.getAllAncestors()) {
                    ResolvedReferenceTypeDeclaration ad = anc.getTypeDeclaration().orElse(null);
                    if (ad == null) continue;
                    for (ResolvedMethodDeclaration m : ad.getDeclaredMethods()) {
                        if (m.getName().equals(methodName)) {
                            match = m;
                            break;
                        }
                    }
                    if (match != null) break;
                }
            }
            if (match == null) {
                // Last resort: just record the receiver's type so call_graph
                // still has a class to follow.
                cs.calleeClassFqn = decl.getQualifiedName();
                cs.calleeClassSimple = decl.getName();
                cs.resolved = true;
                return true;
            }

            cs.calleeClassFqn = match.declaringType().getQualifiedName();
            cs.calleeClassSimple = match.declaringType().getName();
            cs.calleeMethod = match.getName();
            try {
                cs.returnType = match.getReturnType().describe();
            } catch (Exception ignored) {}
            for (int i = 0; i < match.getNumberOfParams(); i++) {
                try {
                    cs.argTypes.add(match.getParam(i).getType().describe());
                } catch (Exception ignored) {
                    cs.argTypes.add("?");
                }
            }
            cs.resolved = true;
            return true;
        } catch (Throwable ignored) {
            return false;
        }
    }

    private static String classifyReceiver(Expression scope, String text) {
        if (scope instanceof ThisExpr) return "this";
        if (scope instanceof SuperExpr) return "super";
        if (scope instanceof MethodCallExpr || scope instanceof ObjectCreationExpr) return "chain";
        if (scope instanceof FieldAccessExpr) return "field";
        if (scope instanceof NameExpr) {
            // Could be local var, parameter, field, or static class ref.
            // We classify by best-effort: capital starting letter → likely static class.
            if (!text.isEmpty() && Character.isUpperCase(text.charAt(0))) return "static";
            return "field"; // most common in Spring code — refined by Python side if needed
        }
        return "unknown";
    }

    private static BranchContext branchContext(Node n) {
        BranchContext ctx = new BranchContext();
        Node cur = n;
        while (cur != null) {
            Optional<Node> parent = cur.getParentNode();
            if (!parent.isPresent()) break;
            Node p = parent.get();
            if (p instanceof IfStmt) {
                IfStmt iff = (IfStmt) p;
                if (iff.getThenStmt() == cur) { ctx.conditional = true; ctx.path = "if"; return ctx; }
                if (iff.getElseStmt().isPresent() && iff.getElseStmt().get() == cur) { ctx.conditional = true; ctx.path = "else"; return ctx; }
            } else if (p instanceof SwitchEntry) {
                ctx.conditional = true;
                SwitchEntry se = (SwitchEntry) p;
                ctx.path = se.getLabels().isEmpty() ? "default" : ("case " + se.getLabels().get(0));
                return ctx;
            } else if (p instanceof CatchClause) {
                ctx.conditional = true; ctx.path = "catch"; return ctx;
            } else if (p instanceof ForStmt || p instanceof ForEachStmt
                    || p instanceof WhileStmt || p instanceof DoStmt) {
                ctx.conditional = true; ctx.path = "loop"; return ctx;
            } else if (p instanceof ConditionalExpr) {
                ctx.conditional = true; ctx.path = "ternary"; return ctx;
            } else if (p instanceof MethodDeclaration || p instanceof ConstructorDeclaration
                    || p instanceof LambdaExpr) {
                return ctx;
            }
            cur = p;
        }
        return ctx;
    }

    private static String visibility(NodeList<Modifier> mods) {
        for (Modifier m : mods) {
            switch (m.getKeyword()) {
                case PUBLIC: return "public";
                case PROTECTED: return "protected";
                case PRIVATE: return "private";
                default: break;
            }
        }
        return "package";
    }

    private static String resolveTypeFqn(Type t) {
        try {
            ResolvedType rt = t.resolve();
            return rt.describe();
        } catch (Throwable e) {
            return t.asString();
        }
    }

    private static String truncate(String s, int max) {
        if (s == null) return null;
        if (s.length() <= max) return s;
        return s.substring(0, max) + "…";
    }

    private static Annotation annotation(AnnotationExpr a) {
        Annotation out = new Annotation();
        out.name = a.getNameAsString();
        if (a instanceof SingleMemberAnnotationExpr) {
            out.members.put("value", truncate(((SingleMemberAnnotationExpr) a).getMemberValue().toString(), 200));
        } else if (a instanceof NormalAnnotationExpr) {
            for (MemberValuePair pair : ((NormalAnnotationExpr) a).getPairs()) {
                out.members.put(pair.getNameAsString(), truncate(pair.getValue().toString(), 200));
            }
        }
        return out;
    }

    private static final class BranchContext {
        boolean conditional;
        String path;
    }
}
