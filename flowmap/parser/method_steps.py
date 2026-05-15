"""
Extracts sequential steps from a method body for display in the step trace view.

Each step represents one logical statement:
  - ASSIGN  : variable declared and assigned from a method call
  - CALL    : method called without capturing the result
  - RETURN  : return statement
  - IF      : conditional branch
  - LOOP    : for/while/forEach loop
  - THROW   : exception thrown
  - OTHER   : anything else (simple assignments, etc.)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .scanner import ClassInfo, MethodInfo


@dataclass
class Step:
    index: int
    kind: str           # assign | call | return | if | loop | throw | other
    raw: str            # simplified, readable version of the statement
    var_name: str = ""          # for assign: the variable name
    var_type: str = ""          # for assign: the variable type
    receiver: str = ""          # object the method is called on (field name)
    method_called: str = ""     # method name called
    target_class: str = ""      # resolved class name for the call
    target_fqn: str = ""        # FQN of the target class
    is_db: bool = False         # true if calling a Repository
    args_summary: str = ""      # simplified args string

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


def extract_steps(
    method: MethodInfo,
    cls: ClassInfo,
    index: dict[str, ClassInfo],
) -> list[Step]:
    """Return sequential steps for a method body."""
    body = method.body_text
    if not body:
        return []

    field_map = _build_field_map(cls, index)
    raw_statements = _split_statements(body)

    steps: list[Step] = []
    for i, stmt in enumerate(raw_statements, 1):
        step = _parse_statement(i, stmt, field_map, index, cls)
        if step:
            steps.append(step)
    return steps


# ---------------------------------------------------------------------------
# Statement splitter
# ---------------------------------------------------------------------------

def _split_statements(body: str) -> list[str]:
    """
    Split a method body (including outer braces) into individual statements.
    Handles multi-line statements by tracking depth.
    Stops going deeper than 1 brace level (skips nested class/lambda bodies).
    """
    # Strip outer braces
    body = body.strip()
    if body.startswith("{"):
        body = body[1:]
    if body.endswith("}"):
        body = body[:-1]

    statements: list[str] = []
    current: list[str] = []
    paren_depth = 0
    brace_depth = 0
    i = 0

    lines = body.splitlines()
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("//") or stripped.startswith("*"):
            continue

        # Track paren/brace depth changes on this line
        for ch in line:
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth -= 1
            elif ch == "{":
                brace_depth += 1
            elif ch == "}":
                brace_depth -= 1

        current.append(stripped)

        # Emit a statement when:
        # - ends with ; at brace depth 0, paren depth 0
        # - is a complete if/for/while block at brace depth 0
        if paren_depth <= 0 and brace_depth <= 0:
            if stripped.endswith(";") or stripped == "}" or stripped.endswith("}"):
                stmt_text = " ".join(current).strip()
                if stmt_text and stmt_text not in ("{", "}"):
                    statements.append(stmt_text)
                current = []
                paren_depth = 0
                brace_depth = 0

    # Flush remaining
    if current:
        stmt_text = " ".join(current).strip()
        if stmt_text:
            statements.append(stmt_text)

    # Clean up and filter noise
    return [s for s in statements if _is_interesting(s)]


def _is_interesting(stmt: str) -> bool:
    if len(stmt) < 4:
        return False
    boring = ("import ", "@", "private ", "public ", "protected ", "class ", "interface ")
    return not any(stmt.startswith(p) for p in boring)


# ---------------------------------------------------------------------------
# Statement parser
# ---------------------------------------------------------------------------

# Matches: Type varName = expr  OR  varName = expr
_ASSIGN_RE = re.compile(
    r"^(?:([\w<>\[\],\s]+?)\s+)?(\w+)\s*=\s*(.+)$"
)
# Matches a method call: object.method(...) or method(...)
_CALL_RE = re.compile(r"(\w+)\.(\w+)\s*\(")
# Bare call: methodName(...) with no receiver — implicit this.method()
_BARE_CALL_RE = re.compile(r"^([a-z]\w*)\s*\(")
# Keywords that look like bare calls but aren't
_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "return", "throw", "new", "assert", "synchronized"})


def _parse_statement(
    index: int,
    stmt: str,
    field_map: dict[str, ClassInfo],
    class_index: dict[str, ClassInfo],
    own_cls: Optional[ClassInfo] = None,
) -> Optional[Step]:
    stmt = stmt.rstrip(";").strip()

    # ── return ──────────────────────────────────────────────────────────
    if stmt.startswith("return ") or stmt == "return":
        expr = stmt[7:].strip() if stmt.startswith("return ") else ""
        # Check if the return expression itself contains an interesting call
        target, method_called, receiver = _find_call_target(expr, field_map, class_index, own_cls)
        return Step(
            index=index,
            kind="return",
            raw=_shorten(stmt, 120),
            receiver=receiver,
            method_called=method_called,
            target_class=target.simple_name if target else "",
            target_fqn=target.fqn if target else "",
            is_db=target is not None and target.simple_name.endswith("Repository"),
        )

    # ── throw ────────────────────────────────────────────────────────────
    if stmt.startswith("throw "):
        return Step(index=index, kind="throw", raw=_shorten(stmt, 100))

    # ── if / else if ─────────────────────────────────────────────────────
    if stmt.startswith("if ") or stmt.startswith("if(") or stmt.startswith("} else"):
        condition = re.search(r"if\s*\(([^)]+)\)", stmt)
        cond_text = condition.group(1) if condition else stmt
        return Step(index=index, kind="if", raw=f"if ({_shorten(cond_text, 80)})")

    # ── for / while / forEach ────────────────────────────────────────────
    if stmt.startswith(("for ", "for(", "while ", "while(")):
        return Step(index=index, kind="loop", raw=_shorten(stmt.split("{")[0].strip(), 100))

    # ── try block ────────────────────────────────────────────────────────
    if stmt.startswith("try"):
        return Step(index=index, kind="other", raw="try { ... }")

    # ── assignment or typed variable declaration ─────────────────────────
    m = _ASSIGN_RE.match(stmt)
    if m and "==" not in stmt[:m.end()]:
        type_part = (m.group(1) or "").strip()
        var_name = m.group(2).strip()
        rhs = m.group(3).strip()

        if not rhs.startswith("="):
            target, method_called, receiver = _find_call_target(rhs, field_map, class_index, own_cls)
            args = _extract_args(rhs)
            if target or method_called:
                is_db = target is not None and (
                    target.simple_name.endswith("Repository") or "Repository" in target.annotations
                )
                raw = _format_assign(type_part, var_name, receiver, method_called, args)
                return Step(
                    index=index, kind="assign", raw=raw,
                    var_name=var_name, var_type=type_part or "var",
                    receiver=receiver, method_called=method_called,
                    target_class=target.simple_name if target else "",
                    target_fqn=target.fqn if target else "",
                    is_db=is_db, args_summary=args,
                )
            else:
                return Step(index=index, kind="other", raw=_shorten(stmt, 100))

    # ── standalone receiver.method() call ────────────────────────────────
    call_m = _CALL_RE.search(stmt)
    if call_m:
        receiver = call_m.group(1)
        method_called = call_m.group(2)
        # Skip simple getter/setter chains on local variables (not service fields)
        if receiver not in ("this", "super") and receiver not in field_map:
            resolved = _resolve(receiver, class_index)
            if resolved is None:
                # Probably a local variable — still show as a step but no drill-in
                return Step(index=index, kind="call", raw=_shorten(stmt, 100))
        target, method_called2, receiver2 = _find_call_target(stmt, field_map, class_index, own_cls)
        args = _extract_args(stmt)
        is_db = target is not None and target.simple_name.endswith("Repository")
        raw = _format_call(receiver2 or receiver, method_called2 or method_called, args)
        return Step(
            index=index, kind="call", raw=raw,
            receiver=receiver2 or receiver,
            method_called=method_called2 or method_called,
            target_class=target.simple_name if target else "",
            target_fqn=target.fqn if target else "",
            is_db=is_db, args_summary=args,
        )

    # ── bare this-call: checkPermission(x, y) — implicit this.method() ──
    bare_m = _BARE_CALL_RE.match(stmt)
    if bare_m and bare_m.group(1) not in _KEYWORDS:
        method_name = bare_m.group(1)
        if own_cls and any(m.name == method_name for m in own_cls.methods):
            args = _extract_args(stmt)
            return Step(
                index=index, kind="call",
                raw=f"this.{method_name}({args})",
                receiver="this", method_called=method_name,
                target_class=own_cls.simple_name,
                target_fqn=own_cls.fqn,
                is_db=False, args_summary=args,
            )

    # ── fallback ─────────────────────────────────────────────────────────
    short = _shorten(stmt, 100)
    if short:
        return Step(index=index, kind="other", raw=short)
    return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _find_call_target(
    expr: str,
    field_map: dict[str, ClassInfo],
    class_index: dict[str, ClassInfo],
    own_cls: Optional[ClassInfo],
) -> tuple[Optional[ClassInfo], str, str]:
    """
    Given an expression string, find the most significant method call target.
    Returns (resolved_class, method_name, receiver_name).
    Prefers service/repo calls over local-variable calls.
    """
    # First pass: find all receiver.method( matches
    matches = list(_CALL_RE.finditer(expr))
    if not matches:
        # Check for bare call
        bare_m = _BARE_CALL_RE.match(expr.strip())
        if bare_m and bare_m.group(1) not in _KEYWORDS and own_cls:
            name = bare_m.group(1)
            if any(m.name == name for m in own_cls.methods):
                return own_cls, name, "this"
        return None, "", ""

    # Score each match: prefer field_map hits (injected services) > index hits > nothing
    best: tuple[Optional[ClassInfo], str, str] = (None, "", "")
    best_score = -1

    for m in matches:
        receiver, method = m.group(1), m.group(2)
        if receiver in ("this", "super", "log", "LOGGER", "logger", "System"):
            # this.method() → resolve to own class
            if receiver in ("this", "super") and own_cls:
                score = 1
                if best_score < score:
                    best = (own_cls, method, receiver)
                    best_score = score
            continue

        target = field_map.get(receiver)
        if target:
            score = 3 if not target.simple_name.endswith("Repository") else 2
        else:
            target = _resolve(receiver, class_index)
            score = 1 if target else 0

        if target and score > best_score:
            best = (target, method, receiver)
            best_score = score

    return best


def _build_field_map(cls: ClassInfo, index: dict[str, ClassInfo]) -> dict[str, ClassInfo]:
    result: dict[str, ClassInfo] = {}
    for f in cls.fields:
        type_base = f.type_name.split("<")[0].strip()
        resolved = index.get(type_base + "Impl") or index.get(type_base)
        if resolved:
            result[f.name] = resolved
    return result


def _resolve(name: str, index: dict[str, ClassInfo]) -> Optional[ClassInfo]:
    return index.get(name + "Impl") or index.get(name)


def _extract_args(stmt: str) -> str:
    m = re.search(r"\(([^)]*)\)", stmt)
    if not m:
        return ""
    args = m.group(1).strip()
    # Shorten long arg lists
    if len(args) > 60:
        parts = args.split(",")
        if len(parts) > 2:
            return f"{parts[0].strip()}, ... ({len(parts)} args)"
        return args[:60] + "…"
    return args


def _format_assign(type_part: str, var: str, receiver: str, method: str, args: str) -> str:
    type_str = f"({type_part}) " if type_part else ""
    return f"{type_str}{var}  =  {receiver}.{method}({args})"


def _format_call(receiver: str, method: str, args: str) -> str:
    return f"{receiver}.{method}({args})"


def _shorten(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[:n - 1] + "…"
