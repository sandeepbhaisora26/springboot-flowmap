"""
FastAPI application: parses the project on startup, serves JSON APIs,
and serves the static web UI.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..parser.scanner import scan_project
from ..parser.endpoint_extractor import extract_endpoints, Endpoint
from ..parser.call_graph import build_call_graph
from ..parser.entity_extractor import extract_entities, entity_to_dict
from ..parser.method_steps import extract_steps
from ..parser.scenario_extractor import extract_scenarios
from ..parser import ast_loader
from .. import cache as cache_mod

_WEB_DIR = Path(__file__).parent.parent / "web"


def create_app(
    project_root: str,
    port: int = 4001,
    analyzer: str = "ast",
    indexer_jar: str | None = None,
) -> FastAPI:
    app = FastAPI(title="FlowMap", docs_url=None, redoc_url=None)

    # ── parse / load from cache ──────────────────────────────────────────
    from rich.console import Console
    _console = Console()
    _console.print(f"[bold cyan]Scanning[/bold cyan] {project_root} (analyzer={analyzer}) ...")

    _live_index = _scan_with(project_root, analyzer, indexer_jar, _console)
    _console.print(f"  [green]{len(_live_index)}[/green] classes indexed")

    cached = cache_mod.load(project_root, variant=analyzer)
    if cached:
        _state = cached
        _state["_index"] = _live_index
    else:
        _state = _build_state(project_root, _live_index)
        cache_mod.save(
            project_root,
            {k: v for k, v in _state.items() if k != "_index"},
            variant=analyzer,
        )
    _state["port"] = port
    _state["analyzer"] = analyzer

    # ── routes ───────────────────────────────────────────────────────────

    @app.get("/api/endpoints")
    def api_endpoints():
        return JSONResponse(_state["endpoints"])

    @app.get("/api/flow/{endpoint_id:path}")
    def api_flow(endpoint_id: str):
        graph = _state["graphs"].get(endpoint_id)
        if graph is None:
            raise HTTPException(404, f"No flow found for endpoint: {endpoint_id}")
        return JSONResponse(graph)

    @app.get("/api/mermaid/{endpoint_id:path}")
    def api_mermaid(endpoint_id: str):
        graph = _state["graphs"].get(endpoint_id)
        if graph is None:
            raise HTTPException(404, detail="Not found")
        mermaid = _graph_to_mermaid(graph)
        return JSONResponse({"mermaid": mermaid})

    @app.get("/api/entities")
    def api_entities():
        return JSONResponse(_state["entities"])

    @app.get("/api/entity/{class_name}")
    def api_entity(class_name: str):
        for e in _state["entities"]:
            if e["name"] == class_name:
                return JSONResponse(e)
        raise HTTPException(404, f"Entity not found: {class_name}")

    @app.get("/api/service/{class_name}")
    def api_service(class_name: str):
        svc = _state["services"].get(class_name)
        if svc is None:
            raise HTTPException(404, f"Service not found: {class_name}")
        return JSONResponse(svc)

    @app.get("/api/scenarios/{class_name}/{method_name}")
    def api_scenarios(class_name: str, method_name: str):
        cls = _state["_index"].get(class_name)
        if cls is None:
            raise HTTPException(404, f"Class not found: {class_name}")
        method = next((m for m in cls.methods if m.name == method_name), None)
        if method is None:
            raise HTTPException(404, f"Method not found: {class_name}.{method_name}")
        result = extract_scenarios(method, cls, _state["_index"])
        result["className"] = class_name
        result["methodName"] = method_name
        result["fqn"] = cls.fqn
        return JSONResponse(result)

    @app.get("/api/source/{class_name}/{method_name}")
    def api_source(class_name: str, method_name: str):
        """Return source location for a class.method — used by the UI's
        jump-to-source button. Looks up the method's start_line if AST data
        is available, otherwise falls back to a regex search on raw_source."""
        cls = _state["_index"].get(class_name)
        if cls is None:
            raise HTTPException(404, f"Class not found: {class_name}")
        method = next((m for m in cls.methods if m.name == method_name), None)
        start_line = end_line = 0
        if method is not None:
            start_line = getattr(method, "start_line", 0) or 0
            end_line = getattr(method, "end_line", 0) or 0
            if not start_line and cls.raw_source:
                # Regex fallback: find the method signature line.
                import re as _re
                m = _re.search(
                    r"\b" + _re.escape(method_name) + r"\s*\([^)]*\)\s*(?:throws[^{]*)?\{",
                    cls.raw_source,
                )
                if m:
                    start_line = cls.raw_source[:m.start()].count("\n") + 1
        return JSONResponse({
            "sourcePath": cls.source_path,
            "startLine": start_line,
            "endLine": end_line,
            "fqn": cls.fqn,
        })

    @app.get("/api/steps/{class_name}/{method_name}")
    def api_steps(class_name: str, method_name: str):
        cls = _state["_index"].get(class_name)
        if cls is None:
            raise HTTPException(404, f"Class not found: {class_name}")
        method = next((m for m in cls.methods if m.name == method_name), None)
        if method is None:
            raise HTTPException(404, f"Method not found: {class_name}.{method_name}")
        steps = extract_steps(method, cls, _state["_index"])
        return JSONResponse({
            "className": class_name,
            "methodName": method_name,
            "fqn": cls.fqn,
            "steps": [s.to_dict() for s in steps],
        })

    @app.get("/api/traces")
    def api_traces():
        return JSONResponse(_state.get("traces", []))

    @app.post("/api/traces")
    async def post_trace(request_body: dict):
        if "traces" not in _state:
            _state["traces"] = []
        _state["traces"].insert(0, request_body)
        _state["traces"] = _state["traces"][:50]
        return {"ok": True}

    @app.delete("/api/traces")
    async def clear_traces():
        _state["traces"] = []
        return {"ok": True}

    @app.post("/v1/agent-trace")
    async def agent_trace(request: Request):
        """FlowMap custom Java agent receiver.

        Supports two payload shapes:
          - schemaVersion 2 (current): args are [{name, value: <json>}],
            return is a JSON value, exception is {class, message, stack}.
          - legacy (no schemaVersion): args are [string], return is string,
            error is a string.
        """
        body = await request.json()
        if "traces" not in _state:
            _state["traces"] = []
        schema = body.get("schemaVersion", 1)

        methods = []
        for c in body.get("calls", []):
            methods.append(_normalise_call(c, schema))

        record = {
            "traceId":      body.get("traceId", ""),
            "ts":           body.get("ts", 0),
            "endpoint":     body.get("endpoint", ""),
            "httpMethod":   body.get("httpMethod", ""),
            "httpStatus":   body.get("httpStatus", 0),
            "durationMs":   body.get("durationMs", 0),
            "schemaVersion": schema,
            "methods":      methods,
        }
        _state["traces"].insert(0, record)
        _state["traces"] = _state["traces"][:50]
        return JSONResponse({"ok": True})

    @app.get("/api/traces/setup")
    def api_traces_setup():
        """Return the JVM arguments the user needs to add to their Spring Boot startup."""
        port = _state.get("port", 4001)
        flowmap_args = (
            f"-javaagent:/path/to/flowmap-agent.jar\n"
            f"-Dflowmap.endpoint=http://localhost:{port}/v1/agent-trace"
        )
        return JSONResponse({
            "flowmapAgentArgs": flowmap_args,
            "agentEndpoint": f"http://localhost:{port}/v1/agent-trace",
        })

    @app.get("/api/stats")
    def api_stats():
        out = dict(_state["stats"])
        out["analyzer"] = _state.get("analyzer", "regex")
        return JSONResponse(out)

    # ── static web UI ────────────────────────────────────────────────────
    if _WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(_WEB_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index():
        html_path = _WEB_DIR / "index.html"
        if html_path.exists():
            return html_path.read_text()
        return HTMLResponse("<h1>FlowMap UI not found</h1>", status_code=500)

    return app


# ---------------------------------------------------------------------------


def _normalise_call(c: dict, schema: int) -> dict:
    """Convert a single call record to the trace-method shape the UI consumes.

    The UI expects:
      {
        className, methodName, durationMs, depth,
        args: [{name?, value: <any json>}],     # v2 native, v1 wrapped
        returnValue: <any json>,                # v2 native, v1 string
        exception:   {class, message, stack} | None,
        error:       <legacy string>           | None,
        queries:     [],                        # placeholder for SQL capture
      }
    """
    if schema >= 2:
        raw_args = c.get("args") or []
        # v2 already gives us [{name, value:<json>}].
        args = []
        for a in raw_args:
            if isinstance(a, dict):
                args.append(a)
            else:
                args.append({"value": a})
        return {
            "className":   c.get("className", ""),
            "methodName":  c.get("methodName", ""),
            "durationMs":  c.get("durationMs", 0),
            "startMs":     c.get("startMs", 0),
            "depth":       c.get("depth", 0),
            "args":        args,
            "returnValue": c.get("return"),
            "exception":   c.get("exception"),
            "error":       c.get("error"),
            "queries":     c.get("queries") or [],
        }

    # Legacy v1: args are strings, return is a string, error is a string.
    raw_args = c.get("args") or []
    args = [{"value": a} for a in raw_args]
    return {
        "className":   c.get("className", ""),
        "methodName":  c.get("methodName", ""),
        "durationMs":  c.get("durationMs", 0),
        "startMs":     c.get("startMs", 0),
        "depth":       c.get("depth", 0),
        "args":        args,
        "returnValue": c.get("return", ""),
        "exception":   None,
        "error":       c.get("error"),
        "queries":     [],
    }


def _scan_with(project_root: str, analyzer: str, indexer_jar: str | None, console) -> dict:
    """Build the class index using the requested analyzer.

    Falls back to the regex parser if the AST analyzer is requested but
    unavailable, so the UI never breaks on a missing JAR / JDK.
    """
    if analyzer == "ast":
        try:
            from pathlib import Path as _P
            jar = _P(indexer_jar) if indexer_jar else None
            index, stats = ast_loader.build_index_via_ast(project_root, indexer_jar=jar)
            console.print(
                f"  [dim]ast indexer:[/dim] "
                f"[green]{stats.classes}[/green] classes, "
                f"[green]{stats.methods}[/green] methods, "
                f"[green]{stats.calls_resolved}/{stats.calls}[/green] calls resolved "
                f"in {stats.elapsed_ms} ms"
            )
            return index
        except ast_loader.IndexerUnavailable as e:
            console.print(f"  [yellow]ast analyzer unavailable[/yellow] ({e}); falling back to regex parser")
    return scan_project(project_root)


def _build_state(project_root: str, index: dict) -> dict:
    from rich.console import Console
    console = Console()

    endpoints = extract_endpoints(index)
    console.print(f"  [green]{len(endpoints)}[/green] endpoints found")

    entities = extract_entities(index)
    console.print(f"  [green]{len(entities)}[/green] entities found")

    # Build call graphs for each endpoint
    graphs: dict[str, Any] = {}
    for ep in endpoints:
        ctrl = index.get(ep.controller_class)
        if ctrl is None:
            continue
        graph = build_call_graph(ep.handler_method, ctrl, index)
        if graph:
            graphs[ep.id] = graph.to_dict()

    console.print(f"  [green]{len(graphs)}[/green] call graphs built")

    # Build service detail index
    services: dict[str, Any] = {}
    for name, cls in index.items():
        if not (name.endswith("ServiceImpl") or
                ("Service" in cls.annotations and not name.endswith("Repository"))):
            continue
        callers: list[str] = []
        for ep_id, g in graphs.items():
            if _graph_mentions(g, cls.simple_name):
                callers.append(ep_id)
        services[cls.simple_name] = {
            "name": cls.simple_name,
            "fqn": cls.fqn,
            "methods": [
                {
                    "name": m.name,
                    "annotations": m.annotations,
                    "params": m.params,
                }
                for m in cls.methods
            ],
            "calledByEndpoints": callers,
        }

    entities_dicts = [entity_to_dict(e) for e in entities]
    multi_use_count = sum(
        1 for e in entities_dicts
        for f in e["fields"]
        if f.get("multiUse")
    )

    return {
        "endpoints": [_ep_to_dict(ep) for ep in endpoints],
        "graphs": graphs,
        "entities": entities_dicts,
        "services": services,
        "traces": [],
        "_index": index,
        "stats": {
            "endpointCount": len(endpoints),
            "entityCount": len(entities),
            "serviceCount": len(services),
            "multiUseFieldCount": multi_use_count,
            "projectRoot": project_root,
        },
    }


def _ep_to_dict(ep: Endpoint) -> dict:
    return {
        "id": ep.id,
        "httpMethod": ep.http_method,
        "path": ep.path,
        "controllerClass": ep.controller_class,
        "controllerFqn": ep.controller_fqn,
        "handlerMethod": ep.handler_method,
    }


def _graph_mentions(graph: dict, class_name: str) -> bool:
    if graph.get("className") == class_name:
        return True
    for child in graph.get("children", []):
        if _graph_mentions(child, class_name):
            return True
    return False


def _node_id(label: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "_", label)


import re


_NODE_SHAPES = {
    "controller": ("{{", "}}"),
    "service": ("[", "]"),
    "repository": ("[(", ")]"),
    "external": ("(", ")"),
}


def _graph_to_mermaid(graph: dict) -> str:
    lines = ["flowchart TD"]
    _walk_mermaid(graph, None, lines, set())
    return "\n".join(lines)


def _walk_mermaid(
    node: dict,
    parent_id: str | None,
    lines: list[str],
    seen: set[str],
) -> None:
    raw_id = _node_id(node["label"])
    # deduplicate IDs
    nid = raw_id
    counter = 1
    while nid in seen and counter < 100:
        nid = f"{raw_id}_{counter}"
        counter += 1
    seen.add(nid)

    shape = _NODE_SHAPES.get(node["type"], ("[", "]"))
    label = node["label"].replace('"', "'")
    lines.append(f'  {nid}{shape[0]}"{label}"{shape[1]}')

    if parent_id:
        lines.append(f"  {parent_id} --> {nid}")

    for child in node.get("children", []):
        _walk_mermaid(child, nid, lines, seen)
