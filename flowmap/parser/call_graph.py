"""
Builds a call-graph DAG for a given endpoint.

Strategy:
  1. Start at the controller handler method.
  2. Find which service fields it calls (via regex on body text).
  3. Resolve the service interface → implementation class.
  4. Find which method on that service is called.
  5. Recurse into service methods (max depth 6, cycle-safe).
  6. Stop at Repository classes (treat as DB leaf nodes).

Returns a list of CallNode objects forming a tree rooted at the endpoint.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .scanner import ClassInfo, MethodInfo, ResolvedCall


@dataclass
class CallNode:
    label: str           # e.g. "RelationshipServiceImpl.get"
    node_type: str       # "controller" | "service" | "repository" | "external"
    class_name: str
    method_name: str
    children: list["CallNode"] = field(default_factory=list)
    # Optional, populated when the AST analyzer is the source of truth:
    fqn: str = ""
    line: int = 0
    conditional: bool = False
    condition_path: str = ""
    resolved: bool = True

    def to_dict(self) -> dict:
        out: dict = {
            "label": self.label,
            "type": self.node_type,
            "className": self.class_name,
            "methodName": self.method_name,
            "children": [c.to_dict() for c in self.children],
        }
        if self.fqn:
            out["fqn"] = self.fqn
        if self.line:
            out["line"] = self.line
        if self.conditional:
            out["conditional"] = True
            if self.condition_path:
                out["conditionPath"] = self.condition_path
        if not self.resolved:
            out["resolved"] = False
        return out


# Max recursion depth to avoid infinite loops in circular service deps
_MAX_DEPTH = 6

# Regex to find method calls: serviceName.methodName(
_CALL_RE = re.compile(r"\b(\w+)\s*\.\s*(\w+)\s*\(")


def build_call_graph(
    handler_method: str,
    controller: ClassInfo,
    index: dict[str, ClassInfo],
) -> Optional[CallNode]:
    method_info = _find_method(controller, handler_method)
    if method_info is None:
        return None

    root = CallNode(
        label=f"{controller.simple_name}.{handler_method}",
        node_type="controller",
        class_name=controller.simple_name,
        method_name=handler_method,
    )

    visited: set[str] = {f"{controller.simple_name}.{handler_method}"}
    _recurse(method_info, controller, index, root, visited, depth=0)
    return root


def _recurse(
    method: MethodInfo,
    cls: ClassInfo,
    index: dict[str, ClassInfo],
    parent: CallNode,
    visited: set[str],
    depth: int,
) -> None:
    if depth >= _MAX_DEPTH:
        return

    if method.resolved_calls is not None:
        _recurse_resolved(method, cls, index, parent, visited, depth)
        return

    # Build a map of field_name → ClassInfo for injected types
    field_map = _field_type_map(cls, index)

    seen_calls: set[str] = set()

    for m in _CALL_RE.finditer(method.body_text):
        receiver, called_method = m.group(1), m.group(2)
        if receiver in ("this", "super", "log", "LOGGER", "logger"):
            continue
        # Skip common utility patterns
        if called_method in ("format", "toString", "isEmpty", "size", "get", "put",
                              "add", "stream", "collect", "map", "filter", "forEach"):
            continue

        target_cls = field_map.get(receiver)
        if target_cls is None:
            # Try to resolve by the receiver name as a class simple name
            target_cls = _resolve_by_name(receiver, index)
        if target_cls is None:
            continue

        sig = f"{target_cls.simple_name}.{called_method}"
        if sig in seen_calls or sig in visited:
            continue
        seen_calls.add(sig)
        visited.add(sig)

        node_type = _classify(target_cls)
        node = CallNode(
            label=sig,
            node_type=node_type,
            class_name=target_cls.simple_name,
            method_name=called_method,
        )
        parent.children.append(node)

        if node_type not in ("repository", "external"):
            target_method = _find_method(target_cls, called_method)
            if target_method:
                _recurse(target_method, target_cls, index, node, visited, depth + 1)


# ---------------------------------------------------------------------------
# AST-resolved variant
# ---------------------------------------------------------------------------


# Library packages we ignore as call-graph nodes — they're not interesting
# for "what does this endpoint do in *our* code" exploration.
_LIB_PACKAGE_PREFIXES = (
    "java.",
    "javax.",
    "jakarta.",
    "kotlin.",
    "scala.",
    "org.slf4j.",
    "org.apache.logging.",
    "org.apache.commons.logging.",
    "lombok.",
)


def _recurse_resolved(
    method: MethodInfo,
    cls: ClassInfo,
    index: dict[str, ClassInfo],
    parent: CallNode,
    visited: set[str],
    depth: int,
) -> None:
    """Build the call graph from AST-resolved call sites.

    Resolution priority for each call:
      1. AST-resolved callee FQN (most accurate).
      2. Receiver-typed field type (still better than name guessing).
      3. Receiver name treated as a class name (matches the regex path).
    """
    fqn_index = _build_fqn_index(index)
    field_map = _field_type_map(cls, index)
    field_fqn_map = _field_fqn_map(cls)

    seen_calls: set[str] = set()

    for call in method.resolved_calls or []:
        target_cls, method_name = _resolve_callee(call, fqn_index, field_map, field_fqn_map, index)
        if target_cls is None:
            continue

        # Skip uninteresting JRE / utility receivers.
        if _is_library_class(target_cls):
            continue

        sig = f"{target_cls.simple_name}.{method_name}"
        if sig in seen_calls or sig in visited:
            continue
        seen_calls.add(sig)
        visited.add(sig)

        node_type = _classify(target_cls)
        node = CallNode(
            label=sig,
            node_type=node_type,
            class_name=target_cls.simple_name,
            method_name=method_name,
            fqn=target_cls.fqn,
            line=call.line or 0,
            conditional=bool(call.conditional),
            condition_path=call.condition_path or "",
            resolved=bool(call.resolved),
        )
        parent.children.append(node)

        if node_type not in ("repository", "external"):
            target_method = _find_method(target_cls, method_name)
            if target_method:
                _recurse(target_method, target_cls, index, node, visited, depth + 1)


def _resolve_callee(
    call: ResolvedCall,
    fqn_index: dict[str, ClassInfo],
    field_map: dict[str, ClassInfo],
    field_fqn_map: dict[str, str],
    index: dict[str, ClassInfo],
) -> tuple[Optional[ClassInfo], str]:
    method_name = call.callee_method or ""

    # 1) AST-resolved FQN — most reliable.
    if call.callee_class_fqn:
        cls = _resolve_fqn(call.callee_class_fqn, fqn_index, index)
        if cls is not None:
            return _prefer_impl(cls, index), method_name

    # 2) Field type — receiver is a known injected field.
    if call.receiver_expr and call.receiver_expr in field_map:
        cls = field_map[call.receiver_expr]
        return _prefer_impl(cls, index), method_name

    if call.receiver_expr and call.receiver_expr in field_fqn_map:
        cls = _resolve_fqn(field_fqn_map[call.receiver_expr], fqn_index, index)
        if cls is not None:
            return _prefer_impl(cls, index), method_name

    # 3) Receiver looks like a class name.
    if call.receiver_expr:
        cls = _resolve_by_name(call.receiver_expr, index)
        if cls is not None:
            return _prefer_impl(cls, index), method_name

    return None, method_name


def _build_fqn_index(index: dict[str, ClassInfo]) -> dict[str, ClassInfo]:
    out: dict[str, ClassInfo] = {}
    for cls in index.values():
        if cls.fqn:
            out[cls.fqn] = cls
    return out


def _field_fqn_map(cls: ClassInfo) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in cls.fields:
        if f.type_fqn:
            out[f.name] = f.type_fqn
    return out


def _resolve_fqn(
    fqn: str,
    fqn_index: dict[str, ClassInfo],
    index: dict[str, ClassInfo],
) -> Optional[ClassInfo]:
    if not fqn:
        return None
    base = fqn.split("<", 1)[0]
    if base in fqn_index:
        return fqn_index[base]
    # Fall back to simple-name lookup on the existing index.
    simple = base.rsplit(".", 1)[-1]
    return index.get(simple)


def _prefer_impl(cls: ClassInfo, index: dict[str, ClassInfo]) -> ClassInfo:
    """If `cls` is an interface and a `<Name>Impl` exists, prefer it.

    Otherwise prefer a class that implements/extends `cls`.
    """
    if cls.kind == "interface" or cls.simple_name.endswith("Service"):
        impl = index.get(cls.simple_name + "Impl")
        if impl is not None and impl.simple_name != cls.simple_name:
            return impl
    return cls


def _is_library_class(cls: ClassInfo) -> bool:
    if not cls.package:
        return False
    pkg_dot = cls.package + "."
    return any(pkg_dot.startswith(prefix) for prefix in _LIB_PACKAGE_PREFIXES)


def _field_type_map(cls: ClassInfo, index: dict[str, ClassInfo]) -> dict[str, ClassInfo]:
    result: dict[str, ClassInfo] = {}
    for f in cls.fields:
        type_base = f.type_name.split("<")[0].strip()
        # Prefer *Impl over the interface so node labels match the services dict
        resolved = index.get(type_base + "Impl") or index.get(type_base)
        if resolved:
            result[f.name] = resolved
    return result


def _resolve_by_name(name: str, index: dict[str, ClassInfo]) -> Optional[ClassInfo]:
    # Prefer *Impl over the interface
    candidate = index.get(name + "Impl") or index.get(name)
    return candidate


def _classify(cls: ClassInfo) -> str:
    name = cls.simple_name
    anns = cls.annotations
    if name.endswith("Repository") or "Repository" in anns:
        return "repository"
    if name.endswith("Controller") or any(a in anns for a in ("RestController", "Controller")):
        return "controller"
    if name.endswith("Service") or name.endswith("ServiceImpl") or "Service" in anns:
        return "service"
    return "external"


def _find_method(cls: ClassInfo, name: str) -> Optional[MethodInfo]:
    for m in cls.methods:
        if m.name == name:
            return m
    return None


def flatten_nodes(root: CallNode) -> list[CallNode]:
    """Return all nodes in BFS order."""
    result: list[CallNode] = []
    queue = [root]
    while queue:
        node = queue.pop(0)
        result.append(node)
        queue.extend(node.children)
    return result
