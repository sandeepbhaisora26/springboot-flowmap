"""
Capture baseline parser output for a target project.

Dumps:
  baseline/<target-name>/stats.json
  baseline/<target-name>/endpoints.json
  baseline/<target-name>/sample_graphs.json  (5 representative endpoints)

Used as the "before" reference for the AST-based analyzer comparison.
Run from repo root:  python baseline/capture_baseline.py <project_path>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from flowmap.parser.scanner import scan_project
from flowmap.parser.endpoint_extractor import extract_endpoints
from flowmap.parser.call_graph import build_call_graph
from flowmap.parser.entity_extractor import extract_entities


def main(target: str) -> None:
    target_path = Path(target).resolve()
    out_dir = Path(__file__).parent / target_path.name
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"Scanning {target_path} ...")
    index = scan_project(str(target_path))
    print(f"  {len(index)} classes indexed")

    endpoints = extract_endpoints(index)
    entities = extract_entities(index)

    graphs = {}
    for ep in endpoints:
        ctrl = index.get(ep.controller_class)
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

    # Pick representative samples: a few short, a few deep, a few wide.
    samples = []
    by_size = sorted(graphs.items(), key=lambda kv: _node_count(kv[1]))
    if by_size:
        samples.append(by_size[len(by_size) // 4])
        samples.append(by_size[len(by_size) // 2])
        samples.append(by_size[(3 * len(by_size)) // 4])
        samples.append(by_size[-1])
        samples.append(by_size[-2])

    (out_dir / "sample_graphs.json").write_text(json.dumps({
        ep_id: graph for ep_id, graph in samples
    }, indent=2))

    # Full graphs dump for later diffing (this can be large)
    (out_dir / "all_graphs.json").write_text(json.dumps(graphs, indent=2))

    print(f"Wrote baseline to {out_dir}")


def _node_count(g: dict) -> int:
    n = 1
    for c in g.get("children", []):
        n += _node_count(c)
    return n


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: python capture_baseline.py <project_path>")
        sys.exit(1)
    main(sys.argv[1])
