package io.flowmap.indexer;

import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;

/**
 * Reads a classpath file. Supports either:
 *   - one path per line
 *   - or a single line with system path-separator (':' / ';') joins,
 *     as produced by `mvn dependency:build-classpath`.
 */
final class ClasspathFileReader {

    static List<Path> read(Path file) {
        List<Path> out = new ArrayList<>();
        try {
            String text = new String(Files.readAllBytes(file), StandardCharsets.UTF_8).trim();
            if (text.isEmpty()) return out;

            String sep = System.getProperty("path.separator", ":");
            String[] parts = text.contains(sep) ? text.split(sep) : text.split("\\R");
            for (String p : parts) {
                String trimmed = p.trim();
                if (!trimmed.isEmpty() && trimmed.endsWith(".jar")) {
                    Path resolved = Paths.get(trimmed);
                    if (Files.exists(resolved)) out.add(resolved);
                }
            }
        } catch (Exception e) {
            System.err.println("warn: failed reading classpath file " + file + ": " + e.getMessage());
        }
        return out;
    }
}
