"""
Walks a Java project and builds a class index: package, annotations,
fields (name + type + annotations), and methods (name + annotations + body text).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

try:
    import javalang
    _JAVALANG = True
except Exception:
    _JAVALANG = False


@dataclass
class FieldInfo:
    name: str
    type_name: str
    annotations: list[str]
    # Optional FQN of the field type, populated only by the AST analyzer.
    type_fqn: Optional[str] = None
    annotation_details: list[dict] = field(default_factory=list)


@dataclass
class ResolvedCall:
    """Structured call site produced by the AST analyzer.

    `callee_class_fqn` is None when the symbol solver couldn't resolve it.
    `conditional` is True when the call is inside an if/else/switch/catch/loop.
    """
    callee_method: str
    callee_class_fqn: Optional[str]
    callee_class_simple: Optional[str]
    receiver_expr: Optional[str]
    receiver_kind: Optional[str]
    line: int = 0
    conditional: bool = False
    condition_path: Optional[str] = None
    resolved: bool = False
    return_type: Optional[str] = None
    arg_types: list[str] = field(default_factory=list)
    raw_text: Optional[str] = None


@dataclass
class BranchInfo:
    kind: str        # "if" | "else" | "switch-case" | "catch" | "loop" | "try" | "ternary"
    line: int = 0
    condition: Optional[str] = None


@dataclass
class MethodInfo:
    name: str
    annotations: list[str]
    params: list[str]
    body_text: str  # raw source between braces (used for call-graph resolution)
    # Optional, populated only by the AST analyzer:
    resolved_calls: Optional[list[ResolvedCall]] = None
    branches: Optional[list[BranchInfo]] = None
    return_type: Optional[str] = None
    return_type_simple: Optional[str] = None
    param_names: list[str] = field(default_factory=list)
    param_type_fqns: list[str] = field(default_factory=list)
    annotation_details: list[dict] = field(default_factory=list)
    start_line: int = 0
    end_line: int = 0


@dataclass
class ClassInfo:
    simple_name: str
    fqn: str                    # com.example.Foo
    package: str
    source_path: str
    annotations: list[str]
    interfaces: list[str]
    superclass: Optional[str]
    fields: list[FieldInfo]
    methods: list[MethodInfo]
    raw_source: str             # full file text
    # Optional, populated only by the AST analyzer:
    interface_fqns: list[str] = field(default_factory=list)
    superclass_fqn: Optional[str] = None
    annotation_details: list[dict] = field(default_factory=list)
    kind: str = "class"          # "class" | "interface" | "enum" | "annotation"


def scan_project(root: str) -> dict[str, ClassInfo]:
    """Return a dict keyed by simple class name → ClassInfo.
    When two classes share a simple name, FQN is used as key.
    """
    index: dict[str, ClassInfo] = {}
    root_path = Path(root)

    java_files = list(root_path.rglob("*.java"))

    for path in java_files:
        try:
            source = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue

        info = _parse_file(str(path), source)
        if info is None:
            continue

        key = info.simple_name
        if key in index:
            # collision — re-key both by FQN
            existing = index.pop(key)
            index[existing.fqn] = existing
            index[info.fqn] = info
        else:
            index[key] = info

    return index


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_ANNOTATION_RE = re.compile(r"@(\w+)(?:\([^)]*\))?")
_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)
_CLASS_RE = re.compile(
    r"(?:public\s+)?(?:abstract\s+)?(?:class|interface|enum)\s+(\w+)"
    r"(?:\s+extends\s+(\w+))?(?:\s+implements\s+([\w\s,<>]+))?"
)
_METHOD_RE = re.compile(
    r"(?:(?:public|protected|private|static|final|synchronized|@\w+(?:\([^)]*\))?)\s+)*"
    r"[\w<>\[\]]+\s+(\w+)\s*\([^)]*\)\s*(?:throws\s+[\w,\s]+)?\s*\{",
    re.MULTILINE,
)


def _parse_file(path: str, source: str) -> Optional[ClassInfo]:
    if _JAVALANG:
        return _parse_with_javalang(path, source)
    return _parse_with_regex(path, source)


def _parse_with_javalang(path: str, source: str) -> Optional[ClassInfo]:
    try:
        tree = javalang.parse.parse(source)
    except Exception:
        return _parse_with_regex(path, source)

    package = tree.package.name if tree.package else ""

    for _, node in tree.filter(javalang.tree.TypeDeclaration):
        if not isinstance(node, (javalang.tree.ClassDeclaration,
                                  javalang.tree.InterfaceDeclaration)):
            continue

        annotations = [a.name for a in (node.annotations or [])]
        # ClassDeclaration has implements; InterfaceDeclaration has extends (list)
        if isinstance(node, javalang.tree.InterfaceDeclaration):
            interfaces = [_type_name(i) for i in (node.extends or [])]
            superclass = None
        else:
            interfaces = [_type_name(i) for i in (node.implements or [])]
            superclass = _type_name(node.extends) if hasattr(node, "extends") and node.extends else None

        fields: list[FieldInfo] = []
        for _, fdecl in _walk(node, javalang.tree.FieldDeclaration):
            type_name = _type_name(fdecl.type)
            fannotations = [a.name for a in (fdecl.annotations or [])]
            for decl in fdecl.declarators:
                fields.append(FieldInfo(
                    name=decl.name,
                    type_name=type_name,
                    annotations=fannotations,
                ))

        methods: list[MethodInfo] = []
        for _, mdecl in _walk(node, javalang.tree.MethodDeclaration):
            mannotations = [a.name for a in (mdecl.annotations or [])]
            params = [_type_name(p.type) for p in (mdecl.parameters or [])]
            body_text = _extract_method_body(source, mdecl.name)
            methods.append(MethodInfo(
                name=mdecl.name,
                annotations=mannotations,
                params=params,
                body_text=body_text,
            ))

        fqn = f"{package}.{node.name}" if package else node.name
        return ClassInfo(
            simple_name=node.name,
            fqn=fqn,
            package=package,
            source_path=path,
            annotations=annotations,
            interfaces=interfaces,
            superclass=superclass,
            fields=fields,
            methods=methods,
            raw_source=source,
        )
    return None


def _walk(node, target_type):
    """Yield all descendants of target_type."""
    for child in getattr(node, "body", []) or []:
        if isinstance(child, target_type):
            yield None, child
        if hasattr(child, "body"):
            yield from _walk(child, target_type)


def _type_name(t) -> str:
    if t is None:
        return "?"
    if isinstance(t, str):
        return t
    if hasattr(t, "name"):
        name = t.name
        if hasattr(t, "arguments") and t.arguments:
            args = ", ".join(_type_name(a.type) for a in t.arguments if hasattr(a, "type"))
            return f"{name}<{args}>"
        return name
    return str(t)


def _extract_method_body(source: str, method_name: str) -> str:
    """Crude extraction of a method body by finding the method signature then
    walking braces. Returns raw text (used only for string-search call-graph)."""
    pattern = re.compile(
        r"\b" + re.escape(method_name) + r"\s*\([^)]*\)[^{]*\{", re.MULTILINE
    )
    m = pattern.search(source)
    if not m:
        return ""

    start = m.end() - 1  # position of opening brace
    depth = 0
    for i, ch in enumerate(source[start:], start):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[start : i + 1]
    return ""


def _parse_with_regex(path: str, source: str) -> Optional[ClassInfo]:
    """Fallback regex-based parser for files javalang can't handle."""
    pkg_m = _PACKAGE_RE.search(source)
    package = pkg_m.group(1) if pkg_m else ""

    cls_m = _CLASS_RE.search(source)
    if not cls_m:
        return None

    simple_name = cls_m.group(1)
    superclass = cls_m.group(2)
    implements_raw = cls_m.group(3) or ""
    interfaces = [i.strip().split("<")[0] for i in implements_raw.split(",") if i.strip()]

    annotations = _ANNOTATION_RE.findall(source[:cls_m.start()])

    # fields: lines with @Autowired or simple typed field patterns
    fields: list[FieldInfo] = []
    field_re = re.compile(
        r"@(\w+(?:\([^)]*\))?)\s+(?:private|protected|public)?\s*([\w<>, \[\]]+)\s+(\w+)\s*;"
    )
    for fm in field_re.finditer(source):
        fields.append(FieldInfo(
            name=fm.group(3),
            type_name=fm.group(2).strip(),
            annotations=[fm.group(1).split("(")[0]],
        ))

    # methods: grab names from signatures
    methods: list[MethodInfo] = []
    seen: set[str] = set()
    for mm in _METHOD_RE.finditer(source):
        name = mm.group(1)
        if name in seen or name in {"if", "while", "for", "switch", "catch"}:
            continue
        seen.add(name)
        body = _extract_method_body(source, name)
        methods.append(MethodInfo(name=name, annotations=[], params=[], body_text=body))

    fqn = f"{package}.{simple_name}" if package else simple_name
    return ClassInfo(
        simple_name=simple_name,
        fqn=fqn,
        package=package,
        source_path=path,
        annotations=annotations,
        interfaces=interfaces,
        superclass=superclass,
        fields=fields,
        methods=methods,
        raw_source=source,
    )
