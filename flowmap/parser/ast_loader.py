"""
Loads the static index produced by the JavaParser+SymbolSolver indexer
(flowmap-indexer/) and converts it into the ClassInfo shape that the rest
of the FlowMap parser pipeline consumes.

Strategy:
  1. Invoke flowmap-indexer.jar as a subprocess.
  2. Parse the JSON output.
  3. Build a dict[simple_name | fqn] → ClassInfo, populating the optional
     resolved_calls / branches / type_fqn fields.
  4. The result is drop-in compatible with the existing endpoint_extractor,
     entity_extractor, scenario_extractor, etc. — they continue to use the
     legacy fields (annotations, params, body_text), while call_graph picks
     up resolved_calls automatically when present.

If the indexer JAR or a JDK isn't available, raises IndexerUnavailable so
the caller can fall back to the regex parser.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .scanner import (
    BranchInfo,
    ClassInfo,
    FieldInfo,
    MethodInfo,
    ResolvedCall,
)


class IndexerUnavailable(RuntimeError):
    pass


@dataclass
class IndexerStats:
    files: int
    classes: int
    methods: int
    calls: int
    calls_resolved: int
    calls_unresolved: int
    elapsed_ms: int
    parse_errors: int


def default_indexer_jar() -> Path:
    """Default path: flowmap-indexer/target/flowmap-indexer.jar relative to repo root."""
    here = Path(__file__).resolve()
    # flowmap/parser/ast_loader.py -> repo root is two parents up
    return here.parent.parent.parent / "flowmap-indexer" / "target" / "flowmap-indexer.jar"


def build_index_via_ast(
    project_root: str,
    indexer_jar: Optional[Path] = None,
    extra_jars: Optional[list[Path]] = None,
    java_bin: Optional[str] = None,
    timeout_s: int = 600,
) -> tuple[dict[str, ClassInfo], IndexerStats]:
    """Run the indexer JAR and return (class_index, stats).

    Raises IndexerUnavailable if the JAR or JDK is missing.
    """
    jar = Path(indexer_jar) if indexer_jar else default_indexer_jar()
    if not jar.exists():
        raise IndexerUnavailable(f"flowmap-indexer JAR not found at {jar}")

    java = java_bin or shutil.which("java")
    if not java:
        raise IndexerUnavailable("`java` binary not on PATH")

    cmd = [java, "-jar", str(jar), "--project", str(project_root)]
    if extra_jars:
        for j in extra_jars:
            cmd.extend(["--jar", str(j)])

    try:
        proc = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired as e:
        raise IndexerUnavailable(f"indexer timed out after {timeout_s}s") from e
    except FileNotFoundError as e:
        raise IndexerUnavailable(str(e)) from e

    if proc.returncode != 0:
        raise IndexerUnavailable(
            f"indexer exited {proc.returncode}: {proc.stderr.decode('utf-8', 'ignore')[:500]}"
        )

    try:
        raw = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise IndexerUnavailable(f"indexer output was not valid JSON: {e}") from e

    return _build_class_index(raw, project_root)


def load_index_from_file(path: str) -> tuple[dict[str, ClassInfo], IndexerStats]:
    """Load a previously-saved indexer JSON file (useful for tests/debug)."""
    raw = json.loads(Path(path).read_text())
    project_root = raw.get("projectRoot", "")
    return _build_class_index(raw, project_root)


def _build_class_index(
    raw: dict,
    project_root: str,
) -> tuple[dict[str, ClassInfo], IndexerStats]:
    stats_raw = raw.get("scanStats", {})
    stats = IndexerStats(
        files=stats_raw.get("files", 0),
        classes=stats_raw.get("classes", 0),
        methods=stats_raw.get("methods", 0),
        calls=stats_raw.get("calls", 0),
        calls_resolved=stats_raw.get("callsResolved", 0),
        calls_unresolved=stats_raw.get("callsUnresolved", 0),
        elapsed_ms=stats_raw.get("elapsedMs", 0),
        parse_errors=stats_raw.get("parseErrors", 0),
    )

    classes_raw = raw.get("classes", [])
    index: dict[str, ClassInfo] = {}

    # First pass: build all ClassInfo records. Re-read source files on demand
    # (cheap relative to AST parsing — and existing scenario/steps code needs raw text).
    source_cache: dict[str, str] = {}

    for cls_raw in classes_raw:
        ci = _to_class_info(cls_raw, source_cache)
        if ci is None:
            continue
        _insert(index, ci)

    return index, stats


def _to_class_info(raw: dict, source_cache: dict[str, str]) -> Optional[ClassInfo]:
    simple = raw.get("simpleName")
    if not simple:
        return None
    pkg = raw.get("pkg") or ""
    fqn = raw.get("fqn") or (f"{pkg}.{simple}" if pkg else simple)
    source_path = raw.get("sourcePath") or ""

    annotations = list(raw.get("annotations") or [])
    annotation_details = list(raw.get("annotationDetails") or [])

    fields: list[FieldInfo] = []
    for f in raw.get("fields") or []:
        fields.append(FieldInfo(
            name=f.get("name", ""),
            type_name=f.get("typeSimple") or f.get("type") or "?",
            annotations=list(f.get("annotations") or []),
            type_fqn=f.get("type"),
            annotation_details=list(f.get("annotationDetails") or []),
        ))

    methods: list[MethodInfo] = []
    for m in raw.get("methods") or []:
        methods.append(_to_method_info(m, source_path, source_cache))

    interfaces_fqn = list(raw.get("interfaces") or [])
    # Keep `interfaces` field as simple names for back-compat with extractors
    interfaces_simple = [_simple_name(i) for i in interfaces_fqn]
    superclass_fqn = raw.get("superClass")
    superclass_simple = _simple_name(superclass_fqn) if superclass_fqn else None

    raw_source = _load_source(source_path, source_cache) if source_path else ""

    return ClassInfo(
        simple_name=simple,
        fqn=fqn,
        package=pkg,
        source_path=source_path,
        annotations=annotations,
        interfaces=interfaces_simple,
        superclass=superclass_simple,
        fields=fields,
        methods=methods,
        raw_source=raw_source,
        interface_fqns=interfaces_fqn,
        superclass_fqn=superclass_fqn,
        annotation_details=annotation_details,
        kind=raw.get("kind", "class"),
    )


def _to_method_info(m: dict, source_path: str, source_cache: dict[str, str]) -> MethodInfo:
    params_simple: list[str] = []
    params_fqn: list[str] = []
    param_names: list[str] = []
    for p in m.get("params") or []:
        params_simple.append(p.get("typeSimple") or p.get("type") or "?")
        params_fqn.append(p.get("type") or p.get("typeSimple") or "?")
        param_names.append(p.get("name") or "")

    calls: list[ResolvedCall] = []
    for c in m.get("calls") or []:
        calls.append(ResolvedCall(
            callee_method=c.get("calleeMethod", ""),
            callee_class_fqn=c.get("calleeClassFqn"),
            callee_class_simple=c.get("calleeClassSimple"),
            receiver_expr=c.get("receiverExpr"),
            receiver_kind=c.get("receiverKind"),
            line=c.get("line", 0),
            conditional=bool(c.get("conditional")),
            condition_path=c.get("conditionPath"),
            resolved=bool(c.get("resolved")),
            return_type=c.get("returnType"),
            arg_types=list(c.get("argTypes") or []),
            raw_text=c.get("rawText"),
        ))

    branches: list[BranchInfo] = []
    for b in m.get("branches") or []:
        branches.append(BranchInfo(
            kind=b.get("kind", ""),
            line=b.get("line", 0),
            condition=b.get("condition"),
        ))

    # Body text extraction by line range — used by legacy scenario/step extractors.
    body_text = _extract_body_lines(
        source_path,
        m.get("startLine", 0),
        m.get("endLine", 0),
        source_cache,
    )

    return MethodInfo(
        name=m.get("name", ""),
        annotations=list(m.get("annotations") or []),
        params=params_simple,
        body_text=body_text,
        resolved_calls=calls,
        branches=branches,
        return_type=m.get("returnType"),
        return_type_simple=m.get("returnTypeSimple"),
        param_names=param_names,
        param_type_fqns=params_fqn,
        annotation_details=list(m.get("annotationDetails") or []),
        start_line=m.get("startLine", 0),
        end_line=m.get("endLine", 0),
    )


def _insert(index: dict[str, ClassInfo], ci: ClassInfo) -> None:
    key = ci.simple_name
    if key in index:
        existing = index.pop(key)
        index[existing.fqn] = existing
        index[ci.fqn] = ci
    else:
        index[key] = ci


def _simple_name(fqn: Optional[str]) -> str:
    if not fqn:
        return ""
    # Strip generic args, then take the last segment.
    base = fqn.split("<", 1)[0]
    return base.rsplit(".", 1)[-1]


def _load_source(path: str, cache: dict[str, str]) -> str:
    if not path:
        return ""
    if path in cache:
        return cache[path]
    try:
        text = Path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        text = ""
    cache[path] = text
    return text


def _extract_body_lines(
    source_path: str,
    start_line: int,
    end_line: int,
    cache: dict[str, str],
) -> str:
    """Return the method body between its outermost braces, excluding the signature.

    The legacy regex extractors treat any 'name(' pattern as a potential call,
    so if we leave the signature line in we'd match the method's own name as
    a self-call. Start at the first '{' that appears at or after start_line.
    """
    if not source_path or start_line <= 0 or end_line <= 0:
        return ""
    src = _load_source(source_path, cache)
    if not src:
        return ""
    lines = src.splitlines()
    s = max(0, start_line - 1)
    e = min(len(lines), end_line)
    region = "\n".join(lines[s:e])
    brace = region.find("{")
    if brace == -1:
        return region
    # Body is everything from the first '{' (inclusive) to the matching '}'.
    return region[brace:]
