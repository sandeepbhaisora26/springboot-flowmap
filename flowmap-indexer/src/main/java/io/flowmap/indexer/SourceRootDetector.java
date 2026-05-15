package io.flowmap.indexer;

import java.nio.file.*;
import java.util.*;
import java.util.stream.Stream;

/**
 * Heuristic source-root detection for a project tree.
 *
 * Priority:
 *   1. Maven/Gradle convention: any directory ending in /src/main/java or /src/test/java.
 *   2. Any directory containing a 'package <...>;' file we can find quickly (fallback).
 */
final class SourceRootDetector {

    static List<Path> detect(Path projectRoot) {
        Set<Path> roots = new LinkedHashSet<>();

        // 1) Walk for src/main/java and src/test/java patterns
        try (Stream<Path> stream = Files.walk(projectRoot, 6)) {
            stream.filter(Files::isDirectory)
                    .filter(p -> {
                        String s = p.toString().replace('\\', '/');
                        return (s.endsWith("/src/main/java") || s.endsWith("/src/test/java"))
                                && !s.contains("/target/")
                                && !s.contains("/build/")
                                && !s.contains("/.idea/");
                    })
                    .forEach(roots::add);
        } catch (Exception ignored) {
        }

        if (!roots.isEmpty()) return new ArrayList<>(roots);

        // 2) Fallback: project root itself if it has any .java
        try (Stream<Path> stream = Files.walk(projectRoot, 8)) {
            boolean any = stream.anyMatch(p -> p.toString().endsWith(".java"));
            if (any) roots.add(projectRoot);
        } catch (Exception ignored) {
        }

        return new ArrayList<>(roots);
    }
}
