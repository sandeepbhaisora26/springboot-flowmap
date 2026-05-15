"""
Capture AST-analyzer parser output for a target project, mirroring the
shape that baseline/capture_baseline.py produces. Used for diffing.

Run from repo root:  python baseline/capture_ast.py <project_path>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from flowmap.parser import ast_loader
from flowmap.parser.endpoint_extractor import extract_endpoints
from flowmap.parser.call_graph import build_call_graph
from flowmap.parser.entity_extractor import extract_entities


def main(target: str) -> None:
    target_path = Path(target).resolve()
    out_dir = Path(__file__).parent / target_path.name / "ast"
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"Indexing {target_path} via AST ...")
    index, stats = ast_loader.build_index_via_ast(str(target_path))
    print(f"  classes={stats.classes} methods={stats.methods} "
          f"calls={stats.calls} resolved={stats.calls_resolved} "
          f"unresolved={stats.calls_unresolved} elapsed={stats.elapsed_ms}ms")

    endpoints = extract_endpoints(index)
    entities = extract_entities(index)

    graphs = {}
    for ep in endpoints:
        ctrl = index.get(ep.controller_class) or index.get(ep.controller_fqn)
        if not ctrl:
            continue
        g = build_call_graph(ep.handler_method, ctrl, index)
        if g:
            graphs[ep.id] = g.to_dict()

    print(f"  {len(endpoints)} endpoints, {len(graphs)} graphs, {len(entities)} entities")

    (out_dir / "stats.json").write_text(json.dumps({
        "classCount": len(index),
        "endpointCount": len(endpoints),
        "entityCount": len(entities),
        "graphCount": len(graphs),
        "indexerStats": {
            "files": stats.files,
            "classes": stats.classes,
            "methods": stats.methods,
            "calls": stats.calls,
            "callsResolved": stats.calls_resolved,
            "callsUnresolved": stats.calls_unresolved,
            "elapsedMs": stats.elapsed_ms,
            "parseErrors": stats.parse_errors,
        },
        "target": str(target_path),
    }, indent=2))

    (out_dir / "endpoints.json").write_text(json.dumps([
        {
            "id": ep.id,
            "httpMethod": ep.http_method,
            "path": ep.path,
            "controllerClass": ep.controller_class,
            "handlerMethod": ep.handler_method,
        }
        for ep in endpoints
    ], indent=2))

    (out_dir / "all_graphs.json").write_text(json.dumps(graphs, indent=2))

    print(f"Wrote AST output to {out_dir}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: python capture_ast.py <project_path>")
        sys.exit(1)
    main(sys.argv[1])
