"""
Diff baseline (regex) vs ast call graphs for a target project.

Reports aggregate node/edge counts and prints the top endpoints where the
AST analyzer adds or removes the most nodes vs the regex analyzer.

Run:  python baseline/diff_graphs.py <target-name>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from collections import Counter


def _flatten(node: dict) -> list[str]:
    out = [f"{node.get('className')}.{node.get('methodName')}"]
    for c in node.get("children", []):
        out.extend(_flatten(c))
    return out


def _edges(node: dict) -> set[tuple[str, str]]:
    label = f"{node.get('className')}.{node.get('methodName')}"
    out: set[tuple[str, str]] = set()
    for c in node.get("children", []):
        out.add((label, f"{c.get('className')}.{c.get('methodName')}"))
        out |= _edges(c)
    return out


def main(target: str) -> None:
    root = Path(__file__).parent / target
    regex_path = root / "all_graphs.json"
    ast_path = root / "ast" / "all_graphs.json"
    if not regex_path.exists() or not ast_path.exists():
        print(f"missing inputs at {root}")
        sys.exit(1)

    regex_graphs = json.loads(regex_path.read_text())
    ast_graphs = json.loads(ast_path.read_text())

    all_ids = sorted(set(regex_graphs) | set(ast_graphs))

    regex_total_nodes = 0
    ast_total_nodes = 0
    regex_total_edges = 0
    ast_total_edges = 0

    per_ep_delta: list[tuple[str, int, int, int]] = []   # (id, regex_nodes, ast_nodes, delta)
    edge_only_in_ast: Counter[tuple[str, str]] = Counter()
    edge_only_in_regex: Counter[tuple[str, str]] = Counter()

    for ep_id in all_ids:
        r = regex_graphs.get(ep_id)
        a = ast_graphs.get(ep_id)
        r_nodes = _flatten(r) if r else []
        a_nodes = _flatten(a) if a else []
        r_edges = _edges(r) if r else set()
        a_edges = _edges(a) if a else set()

        regex_total_nodes += len(r_nodes)
        ast_total_nodes += len(a_nodes)
        regex_total_edges += len(r_edges)
        ast_total_edges += len(a_edges)

        per_ep_delta.append((ep_id, len(r_nodes), len(a_nodes), len(a_nodes) - len(r_nodes)))

        for e in (a_edges - r_edges):
            edge_only_in_ast[e] += 1
        for e in (r_edges - a_edges):
            edge_only_in_regex[e] += 1

    print(f"endpoints: regex={len(regex_graphs)} ast={len(ast_graphs)}")
    print(f"total nodes: regex={regex_total_nodes} ast={ast_total_nodes} delta={ast_total_nodes - regex_total_nodes:+d}")
    print(f"total edges: regex={regex_total_edges} ast={ast_total_edges} delta={ast_total_edges - regex_total_edges:+d}")
    print()

    print("=== endpoints where AST adds the most nodes ===")
    for ep, r, a, d in sorted(per_ep_delta, key=lambda x: -x[3])[:10]:
        print(f"  +{d:>3}  regex={r:>3} ast={a:>3}  {ep}")
    print()

    print("=== endpoints where AST removes the most nodes (likely false-positive edges in regex) ===")
    for ep, r, a, d in sorted(per_ep_delta, key=lambda x: x[3])[:10]:
        if d >= 0:
            break
        print(f"  {d:>3}  regex={r:>3} ast={a:>3}  {ep}")
    print()

    print(f"=== unique edges in AST only: {len(edge_only_in_ast)} ===")
    for (a, b), n in edge_only_in_ast.most_common(15):
        print(f"  {n:>3}x  {a}  →  {b}")
    print()

    print(f"=== unique edges in regex only: {len(edge_only_in_regex)} ===")
    for (a, b), n in edge_only_in_regex.most_common(15):
        print(f"  {n:>3}x  {a}  →  {b}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: python diff_graphs.py <target-name>")
        sys.exit(1)
    main(sys.argv[1])
