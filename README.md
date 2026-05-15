# FlowMap

FlowMap is a local explorer for Java Spring Boot codebases.

Point it at a Spring Boot project and you get a browser UI that combines:

- a **static explorer** — REST endpoints, controller → service → repository call graphs, entities and where their fields are read/written
- a **live debugger** — attach a small Java agent to your running app, hit an endpoint, see the actual call timeline as a waterfall with real argument and return values

It is read-only with respect to your project: no source modifications, no class-path changes, no build-system intrusion.

---

## What you get

### Static view

Sidebar with every endpoint, a call graph in the center, and a side panel that breaks down each method's branches and calls.

![Static graph — endpoint + call tree + scenario panel](docs/screenshots/static-graph.png)

- **Endpoints sidebar** — every `@*Mapping` discovered across the project, grouped by controller, with text search.
- **Call graph** — click an endpoint; FlowMap draws a tree from the controller method through services into repositories. Resolved via JavaParser + symbol solver, not regex, so it sees chained calls, generics, lambdas, and interface→impl indirection.
- **Method scenarios** — for any method, see its branches (`if` / `else` / `try` / `catch` / loops) and the calls it makes on each path.
- **Jump-to-source** — every node has an "open in editor" button (defaults to `vscode://`; the file path is also copied to your clipboard).
- **Navigation aids** — breadcrumb, path highlight, reset / fit-to-view, auto-center on expand.

### Entities view

Switch the sidebar to **Entities** and click any `@Entity` class to see its fields, the underlying table, and exactly which services read or write each field. Fields touched by more than one service are flagged as **multi-use** — a quick way to spot shared state.

![Entity field-usage breakdown](docs/screenshots/entity-view.png)

### Live view

Visible when you click the **Live Traces** tab. With the FlowMap agent attached to your Spring Boot app, every request becomes a row in the top strip; click it to inspect the executed call chain as a waterfall.

![Live trace — waterfall + frame inspector with JSON args](docs/screenshots/live-traces.png)

- **Trace strip** at the top — every captured HTTP request as a clickable chip with method, path, status, duration.
- **Waterfall** below — one row per executed method, indented by call depth, with a horizontal time bar showing when the call ran. Tier-colored (controller / service / util / manager / repository) and red-highlighted for thrown exceptions.
- **Frame inspector** — click any row to open the side panel with that frame's arguments and return value rendered as a collapsible JSON tree (depth- and length-capped), plus thrown exceptions with stack traces.

---

## Requirements

| Component | Why | Version |
|---|---|---|
| Python | the explorer (CLI + parser + FastAPI server + web UI) | 3.10+ |
| Java JDK | to run `flowmap-indexer.jar` (static AST analyzer) | 11+ (17 recommended) |
| Maven | to build `flowmap-indexer.jar` and (optionally) `flowmap-agent.jar` | 3.6+ |

The Java agent itself targets Java 8 bytecode, so it attaches to apps running on JDK 8 or newer. The indexer needs JDK 11+ on the FlowMap host.

---

## Installation

### 1. Clone

```bash
git clone <this-repo> flowmap
cd flowmap
```

### 2. Build the static indexer (required)

This produces the JAR FlowMap uses to analyze a target project's Java sources.

```bash
cd flowmap-indexer
mvn -q -DskipTests package
cd ..
```

You should see `flowmap-indexer/target/flowmap-indexer.jar` (~8 MB).

### 3. Install the Python app

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### 4. Build the live-tracing agent (optional — only needed for live view)

```bash
cd flowmap-agent
mvn -q -DskipTests package
cd ..
```

You should see `flowmap-agent/target/flowmap-agent-1.0-SNAPSHOT.jar` (~4–5 MB).

---

## Running

Point FlowMap at any Spring Boot source tree:

```bash
.venv/bin/flowmap serve /path/to/your/spring-boot-project
```

What this does:

- Runs `flowmap-indexer.jar` against the project (~10s for ~1500 files).
- Builds endpoint / entity / call-graph indexes.
- Caches them under `~/.flowmap/cache/`.
- Starts the web UI at `http://localhost:4000` and opens your browser.

### Common flags

```bash
# different port
.venv/bin/flowmap serve /path/to/project --port 5000

# don't open the browser
.venv/bin/flowmap serve /path/to/project --no-open

# force a re-parse (ignore cache)
.venv/bin/flowmap serve /path/to/project --no-cache

# use the legacy regex parser instead of the AST indexer
# (useful for comparison or if the JAR isn't built)
.venv/bin/flowmap serve /path/to/project --analyzer regex

# point at a non-default indexer JAR
.venv/bin/flowmap serve /path/to/project --indexer-jar /abs/path/to/flowmap-indexer.jar
```

If the indexer JAR is missing or `java` isn't on `PATH`, FlowMap automatically falls back to the legacy regex parser with a warning — you'll still get a UI, just with lower call-graph accuracy.

### Quick stats without the UI

```bash
.venv/bin/flowmap stats /path/to/project
```

Example output:

```
Classes:           1334
Endpoints:         596
Entities:          138
Multi-use fields:  408
```

### Stopping the server

`Ctrl-C` in the terminal, or kill the process listening on the port:

```bash
lsof -i :4000 -t | xargs kill
```

---

## Using the UI

### Static workflow

1. Start FlowMap, open `http://localhost:4000`.
2. Find an endpoint in the left sidebar (search by path or controller).
3. Click it — FlowMap renders the controller's call tree.
4. Click any node to expand its calls.
5. Hover a node to highlight its path from the root; click to focus + auto-center.
6. Use the breadcrumb to jump back up the chain.
7. Click the `↗` icon on a node to open the source in VS Code (and copy `path:line` to the clipboard).
8. Click `↺ Reset` to collapse back to the root, `⤢ Fit` to zoom the whole graph into view.
9. Switch to the **Entities** tab in the sidebar to see `@Entity` classes and where their fields are used.

### Live workflow

1. Build the agent (one-time):
   ```bash
   cd flowmap-agent && mvn -q -DskipTests package && cd ..
   ```
2. Start your Spring Boot app with the agent attached. JVM args:
   ```
   -javaagent:/abs/path/to/flowmap-agent/target/flowmap-agent-1.0-SNAPSHOT.jar
   -Dflowmap.endpoint=http://localhost:4000/v1/agent-trace
   ```
   - **IntelliJ**: Run → Edit Configurations → VM options → paste both flags on one line. Stop and restart the app.
   - **`mvn spring-boot:run`**:
     ```bash
     mvn spring-boot:run \
       -Dspring-boot.run.jvmArguments='-javaagent:/abs/path/to/flowmap-agent.jar -Dflowmap.endpoint=http://localhost:4000/v1/agent-trace'
     ```
   - **Plain `java -jar`**: prepend the two flags before `-jar`.
   You should see `[FlowMap] agent installed` very early in the app's stdout.
3. In FlowMap, click the **Live Traces** tab. Polling starts (green pulse on the tab).
4. Hit any endpoint of your app — a chip appears in the trace strip.
5. Click the chip — the waterfall shows every captured method, indented by call depth, with a time bar showing when each ran.
6. Click any waterfall row — the side panel opens with that frame's arguments, return value, and exception (if any) rendered as a collapsible JSON tree.

The **Clear** button drops all traces from FlowMap's in-memory buffer. The **Setup** button shows the exact JVM args you need.

---

## How it works

```
flowmap/
├── flowmap/                     # Python package
│   ├── cli.py                   # CLI entry point
│   ├── cache.py                 # JSON cache, keyed by project + analyzer
│   ├── parser/
│   │   ├── ast_loader.py        # runs flowmap-indexer.jar, loads the JSON
│   │   ├── scanner.py           # legacy regex parser (fallback)
│   │   ├── endpoint_extractor.py
│   │   ├── call_graph.py        # prefers AST resolved_calls, falls back to regex
│   │   ├── scenario_extractor.py
│   │   ├── method_steps.py
│   │   └── entity_extractor.py
│   ├── server/app.py            # FastAPI app + API routes
│   └── web/                     # static UI (vanilla JS + d3 + canvas)
│
├── flowmap-indexer/             # Maven: JavaParser + JavaSymbolSolver
│   └── ...                      # produces flowmap-indexer.jar
│
├── flowmap-agent/               # Maven: ByteBuddy-based JVM agent
│   └── ...                      # produces flowmap-agent-1.0-SNAPSHOT.jar
│
├── baseline/                    # scripts to diff regex vs AST output
└── pyproject.toml
```

**Static analysis pipeline**: the indexer parses every `.java` file under the source roots with JavaParser and resolves call sites with `JavaSymbolSolver`. When overload resolution fails (typically because a Lombok-generated accessor on an argument can't be resolved), it falls back to name-matching the method on the receiver's resolved type. The resulting JSON index is loaded into the same `ClassInfo` shape the legacy regex parser produced, so the rest of the pipeline is unchanged.

**Live tracing**: a ByteBuddy agent instruments `HttpServlet.service()` (both `javax` and `jakarta` namespaces) and any public non-static method on `@Service` impls. On method entry/exit it captures arguments and the return value, serialized to JSON by a hand-rolled walker that respects depth, length, and total-budget caps; refuses to traverse uninitialized Hibernate lazy collections; and identifies CGLIB / Spring / Hibernate proxies without invoking their toString(). Calls are buffered per-request and reported in a single POST to `/v1/agent-trace` when the request completes.

---

## Limitations

- **Static graph still depends on the symbol solver** — methods invoked via reflection, dynamic proxies, or Spring's runtime dispatch may not resolve. Spring Data JPA repository methods (e.g. `findByEmailAndCompanyId`) don't exist as Java source and won't link into the graph.
- **Live trace coverage** is currently limited to `HttpServlet.service` + Spring `@Service` methods. Controller methods are visible as the trace's root frame; calls into `@Component`, `@Repository`, or arbitrary utility classes are not instrumented by default.
- **No SQL capture yet** — `PreparedStatement.execute*` instrumentation is on the roadmap but not implemented.
- **No span tree** — calls currently carry `depth` and `startMs` but not explicit `parentSpanId`. Two siblings at the same depth can't be unambiguously distinguished if they happen to start at the same millisecond.
- **JSON serializer caps** by default: max depth 5, max 12 items per collection, max 24 fields per object, max 500 chars per string, max 8KB per value. Truncated values show explicit markers (`<truncated:depth>`, `<lazy:PersistentBag>`, `<proxy:SomeImpl>`, `__truncated:N`).

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `ast analyzer unavailable (...)` warning on startup | Either `flowmap-indexer.jar` is missing (build it) or `java` is not on `PATH`. FlowMap will continue with the regex parser. |
| Static call graph looks thin / wrong after upgrading | Run with `--no-cache` once to drop the old cache, or delete `~/.flowmap/cache/`. The cache key now includes the analyzer name; switching between `ast` and `regex` automatically uses separate cache slots. |
| Live tab stays empty after attaching the agent | Check the target app's stdout for `[FlowMap] agent installed`. If absent, the `-javaagent` flag never reached the JVM (very common pitfall in IntelliJ: it's in *Program arguments* instead of *VM options*). |
| Live tab shows the request but no method rows | The trace went through a controller but not through any `@Service`-annotated class — try a different endpoint, or extend the matcher in `flowmap-agent/src/main/java/io/flowmap/agent/FlowMapAgent.java`. |
| `[object Object]` in the inspector | You're on an older UI build. Hard-refresh the browser (⌘⇧R / Ctrl-Shift-R). |
| Args show `<lazy:PersistentBag>` | An uninitialized Hibernate lazy collection. The serializer refuses to traverse it because doing so would trigger a DB load. Initialize the relation in your service if you need to inspect it. |
| `vscode://` link doesn't open VS Code | The protocol handler isn't registered on your system. Open VS Code once, then in macOS run `defaults write com.microsoft.VSCode LSHandlers` or simply use the path FlowMap copied to your clipboard. |

---

## Repository workflows

Re-build everything from scratch:

```bash
# Indexer
cd flowmap-indexer && mvn -q -DskipTests package && cd ..

# Agent
cd flowmap-agent && mvn -q -DskipTests package && cd ..

# Python (editable install)
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
```

Run against a target project:

```bash
.venv/bin/flowmap serve /path/to/target-project
```

Compare AST vs regex output on a real codebase:

```bash
.venv/bin/python baseline/capture_baseline.py /path/to/project
.venv/bin/python baseline/capture_ast.py     /path/to/project
.venv/bin/python baseline/diff_graphs.py     <project-dir-name>
```

The diff prints node/edge totals for both analyzers and the top endpoints where they disagree.

---

## What changes when

- Edit `flowmap-indexer/` Java sources → rebuild with `mvn -q -DskipTests package`, restart FlowMap with `--no-cache`.
- Edit `flowmap-agent/` Java sources → rebuild, restart the target Spring Boot app.
- Edit `flowmap/parser/*.py` or `flowmap/server/*.py` → just restart FlowMap (`pip install -e .` only needed for `pyproject.toml` changes).
- Edit `flowmap/web/*` → hard-refresh the browser; no server restart needed.
