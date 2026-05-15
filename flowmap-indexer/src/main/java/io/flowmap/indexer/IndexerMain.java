package io.flowmap.indexer;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;

import java.io.OutputStream;
import java.io.PrintStream;
import java.nio.file.*;
import java.util.*;

/**
 * Entry point for the FlowMap static indexer.
 *
 * Args:
 *   --project <path>          (required) target project root
 *   --out <file>              (optional) output JSON path. stdout if absent
 *   --source-root <path>      (repeatable) Java source roots. Auto-detected if omitted
 *   --jar <path>              (repeatable) additional JARs for type resolution
 *   --jars-classpath <file>   (optional) file containing : or newline separated jar paths
 *   --pretty                  (flag) pretty-print JSON
 */
public final class IndexerMain {

    public static void main(String[] args) throws Exception {
        Args parsed = Args.parse(args);
        if (parsed.project == null) {
            System.err.println("error: --project is required");
            System.exit(2);
        }

        Path projectRoot = Paths.get(parsed.project).toAbsolutePath().normalize();
        if (!Files.isDirectory(projectRoot)) {
            System.err.println("error: not a directory: " + projectRoot);
            System.exit(2);
        }

        List<Path> sourceRoots = parsed.sourceRoots.isEmpty()
                ? SourceRootDetector.detect(projectRoot)
                : toPaths(parsed.sourceRoots);
        if (sourceRoots.isEmpty()) {
            System.err.println("error: no Java source roots found under " + projectRoot);
            System.exit(2);
        }

        List<Path> jars = new ArrayList<>(toPaths(parsed.jars));
        if (parsed.jarsClasspathFile != null) {
            jars.addAll(ClasspathFileReader.read(Paths.get(parsed.jarsClasspathFile)));
        }

        long t0 = System.currentTimeMillis();
        ProjectScanner scanner = new ProjectScanner(projectRoot, sourceRoots, jars);
        IndexModel model = scanner.scan();
        long t1 = System.currentTimeMillis();
        model.scanStats.elapsedMs = (t1 - t0);

        ObjectMapper mapper = new ObjectMapper();
        if (parsed.pretty) mapper.enable(SerializationFeature.INDENT_OUTPUT);

        if (parsed.out == null) {
            mapper.writeValue(System.out, model);
        } else {
            Path outPath = Paths.get(parsed.out).toAbsolutePath();
            Files.createDirectories(outPath.getParent());
            try (OutputStream os = Files.newOutputStream(outPath)) {
                mapper.writeValue(os, model);
            }
        }

        // Progress to stderr so stdout stays clean if used for output
        PrintStream err = System.err;
        err.println("flowmap-indexer: " +
                model.scanStats.files + " files, " +
                model.scanStats.classes + " classes, " +
                model.scanStats.methods + " methods, " +
                model.scanStats.calls + " calls (" +
                model.scanStats.callsResolved + " resolved, " +
                model.scanStats.callsUnresolved + " unresolved) in " +
                (t1 - t0) + " ms");
    }

    private static List<Path> toPaths(List<String> raw) {
        List<Path> out = new ArrayList<>();
        for (String r : raw) out.add(Paths.get(r).toAbsolutePath().normalize());
        return out;
    }

    static final class Args {
        String project;
        String out;
        List<String> sourceRoots = new ArrayList<>();
        List<String> jars = new ArrayList<>();
        String jarsClasspathFile;
        boolean pretty;

        static Args parse(String[] argv) {
            Args a = new Args();
            for (int i = 0; i < argv.length; i++) {
                String tok = argv[i];
                switch (tok) {
                    case "--project":           a.project           = argv[++i]; break;
                    case "--out":               a.out               = argv[++i]; break;
                    case "--source-root":       a.sourceRoots.add(argv[++i]); break;
                    case "--jar":               a.jars.add(argv[++i]); break;
                    case "--jars-classpath":    a.jarsClasspathFile = argv[++i]; break;
                    case "--pretty":            a.pretty            = true; break;
                    default:
                        System.err.println("unknown arg: " + tok);
                        System.exit(2);
                }
            }
            return a;
        }
    }
}
