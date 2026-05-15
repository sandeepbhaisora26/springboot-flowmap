"""
Extracts scenario paths and call metadata from a method body.

Returns:
  - scenarios: list of {label, conditions, outcome_type, outcome, key_calls}
  - complexity: number of distinct paths (used for heat colouring)
  - calls: list of {className, methodName, type, always}
             always=True  → call is outside any if block
             always=False → call is conditional
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .scanner import ClassInfo, MethodInfo, ResolvedCall
from .method_steps import _build_field_map, _find_call_target, _CALL_RE, _BARE_CALL_RE, _KEYWORDS


@dataclass
class CallRef:
    class_name: str
    method_name: str
    node_type: str      # service | repository | controller | self | external
    always: bool        # True = not inside any conditional
    assigned_to: str = ""   # variable the return value is stored in
    args_abbr: str = ""     # abbreviated argument list


@dataclass
class Scenario:
    label: str                    # "Path A", "Path B" …
    conditions: list[str]         # ["mapping not found", "user is active"]
    negate: list[bool]            # True = condition is negated (else branch)
    outcome_type: str             # "return" | "throw" | "loop-return"
    outcome: str                  # "List<X>" | "NotFoundException" | "void"
    key_calls: list[str]          # service/repo calls in this path

    def to_dict(self) -> dict:
        return {
            "label": self.label,
            "conditions": self.conditions,
            "negate": self.negate,
            "outcomeType": self.outcome_type,
            "outcome": self.outcome,
            "keyCalls": self.key_calls,
        }


# ── Public API ─────────────────────────────────────────────────────────────

def extract_scenarios(
    method: MethodInfo,
    cls: ClassInfo,
    index: dict[str, ClassInfo],
) -> dict:
    body = method.body_text
    if not body:
        return {"scenarios": [], "complexity": 1, "calls": []}

    field_map = _build_field_map(cls, index)
    events = _parse_events(body)
    scenarios = _build_scenarios(events)
    if method.resolved_calls is not None:
        calls = _extract_calls_from_ast(method, cls, index)
    else:
        calls = _extract_calls(body, field_map, index, cls)

    # Deduplicate scenarios with identical outcomes
    seen: set[str] = set()
    unique: list[Scenario] = []
    for s in scenarios:
        key = s.outcome_type + ":" + s.outcome
        if key not in seen:
            seen.add(key)
            unique.append(s)
    scenarios = unique

    # Re-label A, B, C …
    for i, s in enumerate(scenarios):
        s.label = f"Path {'ABCDEFGHIJKLMNOPQRSTUVWXYZ'[i % 26]}"

    return {
        "scenarios": [s.to_dict() for s in scenarios],
        "complexity": max(1, len(scenarios)),
        "calls": [c.__dict__ for c in calls],
    }


# ── Event parser ───────────────────────────────────────────────────────────

@dataclass
class _Event:
    depth: int
    kind: str      # if | elseif | else | throw | return | call
    text: str


def _parse_events(body: str) -> list[_Event]:
    """
    Walk method body line-by-line, tracking brace depth.
    Emit events for conditions, returns, and throws.
    """
    lines = body.splitlines()
    events: list[_Event] = []
    depth = 0

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("//") or stripped.startswith("*"):
            continue

        # Compute net depth change BEFORE this line
        line_depth = depth

        if re.match(r"if\s*\(", stripped) and not stripped.startswith("} else if"):
            cond = _extract_condition(stripped)
            events.append(_Event(line_depth, "if", cond))

        elif re.match(r"\}\s*else\s+if\s*\(", stripped):
            cond = _extract_condition(stripped)
            events.append(_Event(line_depth, "elseif", cond))

        elif re.match(r"\}\s*else\s*\{?$", stripped):
            events.append(_Event(line_depth, "else", "else"))

        elif stripped.startswith("throw "):
            exc_m = re.search(r"throw new (\w+Exception|\w+Error|\w+RuntimeException|\w+)", stripped)
            exc = exc_m.group(1) if exc_m else "Exception"
            events.append(_Event(line_depth, "throw", exc))

        elif stripped.startswith("return"):
            ret = stripped[6:].strip().rstrip(";")
            events.append(_Event(line_depth, "return", _shorten_expr(ret, 60)))

        # Track brace depth
        depth += stripped.count("{") - stripped.count("}")
        if depth < 0:
            depth = 0

    return events


def _extract_condition(line: str) -> str:
    m = re.search(r"if\s*\((.+)", line)
    if not m:
        return line
    # Balance parens
    raw = m.group(1)
    depth = 0
    result = []
    for ch in raw:
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                break
            depth -= 1
        result.append(ch)
    cond = "".join(result).strip()
    return _shorten_expr(cond, 70)


# ── Scenario builder ───────────────────────────────────────────────────────

def _build_scenarios(events: list[_Event]) -> list[Scenario]:
    """
    Walk events and produce one Scenario per terminal event (return/throw).
    Tracks the condition stack to describe what must be true to reach each terminal.
    """
    scenarios: list[Scenario] = []
    # condition_stack: list of (depth, condition_text, negated)
    cond_stack: list[tuple[int, str, bool]] = []

    for evt in events:
        # Pop conditions that are no longer in scope (depth has decreased)
        # We estimate: when an else/elseif appears at depth D, the matching
        # if condition at depth D was true on the other branch.
        if evt.kind in ("elseif", "else"):
            # Negate the most recent if at this depth
            new_stack = []
            negated_one = False
            for d, cond, neg in reversed(cond_stack):
                if d >= evt.depth and not negated_one:
                    new_stack.insert(0, (d, cond, True))
                    negated_one = True
                else:
                    new_stack.insert(0, (d, cond, neg))
            cond_stack = new_stack
            if evt.kind == "elseif":
                cond_stack.append((evt.depth, evt.text, False))

        elif evt.kind == "if":
            # Remove stale conditions at same or deeper depth
            cond_stack = [(d, c, n) for d, c, n in cond_stack if d < evt.depth]
            cond_stack.append((evt.depth, evt.text, False))

        elif evt.kind in ("throw", "return"):
            # Collect active conditions
            active = [(c, n) for d, c, n in cond_stack if d < evt.depth + 2]
            conditions = [c for c, n in active]
            negates = [n for c, n in active]

            if evt.kind == "throw":
                scenarios.append(Scenario(
                    label="",
                    conditions=conditions,
                    negate=negates,
                    outcome_type="throw",
                    outcome=evt.text,
                    key_calls=[],
                ))
            else:
                scenarios.append(Scenario(
                    label="",
                    conditions=conditions,
                    negate=negates,
                    outcome_type="return",
                    outcome=evt.text if evt.text else "void",
                    key_calls=[],
                ))

    # If no terminal found, add a default scenario
    if not scenarios:
        scenarios.append(Scenario("Path A", [], [], "return", "void", []))

    return scenarios


# Regex: detect "varName = ..." assignment at start of a statement
_ASSIGN_VAR_RE = re.compile(r'(?:^|.*?)\b(\w+)\s*=\s*(?!=)')
# Regex: detect bare method call anywhere in a line (not preceded by a dot)
_BARE_CALL_SEARCH_RE = re.compile(r'(?<![.\w])([a-z]\w*)\s*\(')


# ── Call extractor ─────────────────────────────────────────────────────────

def _extract_calls(
    body: str,
    field_map: dict[str, ClassInfo],
    index: dict[str, ClassInfo],
    own_cls: ClassInfo,
) -> list[CallRef]:
    """
    Extract all significant method calls from the body.
    Track brace depth to determine if each call is inside an if block.
    Also captures assigned_to (variable the return value is stored in)
    and args_abbr (abbreviated argument list) for each call.
    """
    calls: dict[str, CallRef] = {}  # key = "ClassName.method"

    lines = body.splitlines()
    depth = 0

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("//") or stripped.startswith("*"):
            continue

        is_conditional = depth > 1

        # ── receiver.method( calls ─────────────────────────────────────
        for m in _CALL_RE.finditer(stripped):
            receiver, method = m.group(1), m.group(2)
            if receiver in ("log", "LOGGER", "logger", "System", "Objects", "Math",
                            "String", "Arrays", "Collections", "CollectionUtils",
                            "Optional", "Collectors", "Arrays", "Stream"):
                continue

            target: Optional[ClassInfo] = None
            node_type = "external"

            if receiver in ("this", "super"):
                target = own_cls
                node_type = "self"
            else:
                target = field_map.get(receiver) or _resolve_name(receiver, index)
                if target:
                    node_type = _classify(target)

            if target:
                key = f"{target.simple_name}.{method}"
                assigned, args = _call_site_info(stripped, receiver, method)
                if key not in calls:
                    calls[key] = CallRef(
                        class_name=target.simple_name,
                        method_name=method,
                        node_type=node_type,
                        always=not is_conditional,
                        assigned_to=assigned,
                        args_abbr=args,
                    )
                elif not is_conditional:
                    calls[key].always = True

        # ── bare calls: methodName(...) — includes assignment patterns ─
        for bare_m in _BARE_CALL_SEARCH_RE.finditer(stripped):
            name = bare_m.group(1)
            if name in _KEYWORDS:
                continue
            if not any(om.name == name for om in own_cls.methods):
                continue
            key = f"{own_cls.simple_name}.{name}"
            # Extract assignment: varName = name(...) or Type var = name(...)
            assigned, args = _bare_call_site_info(stripped, name)
            if key not in calls:
                calls[key] = CallRef(
                    class_name=own_cls.simple_name,
                    method_name=name,
                    node_type="self",
                    always=not is_conditional,
                    assigned_to=assigned,
                    args_abbr=args,
                )
            elif not is_conditional:
                calls[key].always = True

        depth += stripped.count("{") - stripped.count("}")
        if depth < 0:
            depth = 0

    # For self calls, only filter truly trivial helpers (setters, toString, etc.)
    # Keep get* self calls — they're often meaningful helper methods
    self_noise = re.compile(r"^(set|is[A-Z]|has[A-Z]|toString|equals|hashCode|compareTo|clone)")
    svc_noise  = re.compile(r"^(set|is[A-Z]|has[A-Z]|toString|equals|hashCode)")

    result = []
    for c in calls.values():
        if c.node_type in ("service", "repository"):
            if not svc_noise.match(c.method_name):
                result.append(c)
        elif c.node_type == "self":
            if not self_noise.match(c.method_name):
                result.append(c)
        # external: skip entirely
    return result


def _call_site_info(line: str, receiver: str, method: str) -> tuple[str, str]:
    """Extract (assigned_to_var, args_abbr) for a receiver.method( call on this line."""
    pat = re.compile(
        r'(?:(\w+)\s*=\s*)?' + re.escape(receiver) + r'\.' + re.escape(method) + r'\s*\(([^;{]*)'
    )
    m = pat.search(line)
    if not m:
        return "", ""
    assigned = m.group(1) or ""
    # Skip if assigned var looks like a type (starts uppercase) — it would be the type decl
    if assigned and assigned[0].isupper():
        # Try to find real var: "Type var = ..."
        var_m = re.search(r'(\w+)\s*=\s*' + re.escape(receiver), line)
        if var_m:
            # The token before = might be the var or the type; take the last one
            before_eq = line[:var_m.start()].strip()
            tokens = re.findall(r'\w+', before_eq)
            assigned = tokens[-1] if tokens else ""
            if assigned and assigned[0].isupper():
                assigned = ""
    if line.strip().startswith("return "):
        assigned = "↩ return"
    raw_args = m.group(2) or ""
    return assigned, _shorten_args(raw_args)


def _bare_call_site_info(line: str, method: str) -> tuple[str, str]:
    """Extract (assigned_to_var, args_abbr) for a bare methodName( call on this line."""
    pat = re.compile(r'(?:(\w+)\s*=\s*)?' + re.escape(method) + r'\s*\(([^;{]*)')
    m = pat.search(line)
    if not m:
        return "", ""
    assigned = m.group(1) or ""
    if assigned and assigned[0].isupper():
        before = line[:m.start()].strip()
        tokens = re.findall(r'\w+', before)
        assigned = tokens[-1] if tokens else ""
        if assigned and assigned[0].isupper():
            assigned = ""
    if line.strip().startswith("return "):
        assigned = "↩ return"
    return assigned, _shorten_args(m.group(2) or "")


def _shorten_args(raw: str) -> str:
    """Abbreviate a raw args string for display."""
    raw = re.sub(r'\s+', ' ', raw).strip().rstrip(')')
    # Extract just the variable/literal names (drop method calls, generics)
    tokens = re.findall(r'\b([a-z]\w*)\b', raw)
    # Remove noise tokens
    skip = {'new', 'null', 'true', 'false', 'this', 'super', 'of', 'stream', 'collect'}
    tokens = [t for t in tokens if t not in skip and len(t) > 1]
    if not tokens:
        return ""
    abbr = ", ".join(tokens[:3])
    if len(tokens) > 3:
        abbr += ", …"
    return abbr


def _classify(cls: ClassInfo) -> str:
    n = cls.simple_name
    if n.endswith("Repository"):
        return "repository"
    if n.endswith("Controller") or any(a in cls.annotations for a in ("RestController", "Controller")):
        return "controller"
    if n.endswith("ServiceImpl") or n.endswith("Service") or n.endswith("Manager") or n.endswith("Helper"):
        return "service"
    return "external"


def _resolve_name(name: str, index: dict[str, ClassInfo]) -> Optional[ClassInfo]:
    return index.get(name + "Impl") or index.get(name)


def _shorten_expr(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[:n - 1] + "…"


# ── AST-resolved call extraction ───────────────────────────────────────────


# Library package prefixes — calls into these are not interesting for "what
# does this method do in our codebase" exploration.
_LIB_PACKAGE_PREFIXES = (
    "java.", "javax.", "jakarta.",
    "kotlin.", "scala.",
    "org.slf4j.", "org.apache.logging.", "org.apache.commons.logging.",
    "lombok.",
)

# Receiver expressions that always represent noise/logging.
_NOISE_RECEIVERS = {"log", "LOGGER", "logger"}

# Method-name prefixes that look like trivial accessors on data classes.
_ACCESSOR_PREFIXES = ("get", "set", "is", "has")

# Class-name suffixes that indicate a pure data class. Calls into these
# are usually field accessors and not interesting for the call graph.
_DATA_CLASS_SUFFIXES = (
    "DTO", "Dto", "Entity", "Request", "Response", "RequestDTO", "ResponseDTO",
    "Payload", "Params", "Vo", "VO", "Bean",
)

# Annotations that indicate the class is a data carrier (JPA, Lombok, etc.).
_DATA_CLASS_ANNOTATIONS = {
    "Entity", "Embeddable", "MappedSuperclass",
    "Data", "Value",
    "Getter", "Setter",
    "AllArgsConstructor", "NoArgsConstructor", "RequiredArgsConstructor",
    "Builder", "ToString", "EqualsAndHashCode",
}

# Cache: ClassInfo.fqn -> bool, computed lazily.
_DATA_CLASS_CACHE: dict[str, bool] = {}


def _extract_calls_from_ast(
    method: MethodInfo,
    own_cls: ClassInfo,
    index: dict[str, ClassInfo],
) -> list[CallRef]:
    """Build CallRef list from JavaParser-resolved call sites.

    Strategy:
      * Drop library calls (java.*, javax.*, etc.).
      * Drop trivial accessors (get/set/is/has) on data classes (*DTO, *Entity, ...).
      * Drop noise loggers (log, LOGGER, logger).
      * Otherwise keep — even Util/Manager/Helper classes count, which is the
        big fix vs the legacy extractor that only kept *Service / *Repository.
      * Preserve source ordering and conditional-branch flag.
    """
    fqn_index = _build_fqn_index_local(index)
    result: list[CallRef] = []
    seen: set[str] = set()

    for call in method.resolved_calls or []:
        if call.receiver_expr in _NOISE_RECEIVERS:
            continue

        target = _lookup_callee(call, fqn_index, index, own_cls)
        node_type, target_for_label = _classify_callee(target, call, own_cls)

        if node_type == "external":
            # Library / unknown receiver. Skip — these clutter the view and
            # are usually third-party utilities the user doesn't care about.
            continue

        if _is_data_accessor(target_for_label, call.callee_method):
            continue

        class_name = target_for_label.simple_name if target_for_label else (
            call.callee_class_simple or "?"
        )
        method_name = call.callee_method

        key = f"{class_name}.{method_name}"
        if key in seen:
            # Still mark always=True if we now see an unconditional occurrence.
            if not call.conditional:
                for existing in result:
                    if f"{existing.class_name}.{existing.method_name}" == key:
                        existing.always = True
                        break
            continue
        seen.add(key)

        result.append(CallRef(
            class_name=class_name,
            method_name=method_name,
            node_type=node_type,
            always=not call.conditional,
            assigned_to="",  # populated later if we extend the indexer to capture LHS
            args_abbr=_args_abbr_from_call(call),
        ))

    return result


def _build_fqn_index_local(index: dict[str, ClassInfo]) -> dict[str, ClassInfo]:
    out: dict[str, ClassInfo] = {}
    for cls in index.values():
        if cls.fqn:
            out[cls.fqn] = cls
    return out


def _lookup_callee(
    call: ResolvedCall,
    fqn_index: dict[str, ClassInfo],
    index: dict[str, ClassInfo],
    own_cls: ClassInfo,
) -> Optional[ClassInfo]:
    """Resolve the call's target ClassInfo, preferring impls over interfaces."""
    if call.receiver_kind == "this":
        return own_cls

    fqn = call.callee_class_fqn
    if fqn:
        base = fqn.split("<", 1)[0]
        cls = fqn_index.get(base) or index.get(base.rsplit(".", 1)[-1])
        if cls is not None:
            # Prefer *Impl when the resolved type is the interface
            if (cls.kind == "interface" or cls.simple_name.endswith("Service")):
                impl = index.get(cls.simple_name + "Impl")
                if impl is not None:
                    return impl
            return cls

    if call.callee_class_simple:
        cls = index.get(call.callee_class_simple + "Impl") or index.get(call.callee_class_simple)
        if cls is not None:
            return cls

    return None


def _classify_callee(
    target: Optional[ClassInfo],
    call: ResolvedCall,
    own_cls: ClassInfo,
) -> tuple[str, Optional[ClassInfo]]:
    """Return (node_type, ClassInfo-for-display).

    Anything that lives in the project (i.e. has a source_path) and isn't a
    library is kept — even Util / Mapper / Validator / Helper classes that
    don't match the strict *Service / *Repository naming.
    """
    if target is None:
        return "external", None

    # Library package check.
    pkg = (target.package or "") + "."
    for prefix in _LIB_PACKAGE_PREFIXES:
        if pkg.startswith(prefix):
            return "external", target

    if target is own_cls:
        return "self", target

    node_type = _classify(target)
    if node_type == "external":
        # Project-internal but didn't match the strict suffix list
        # (e.g. *Util, *Mapper, *Validator, *Factory). Treat as service-tier
        # so the call shows up in the graph.
        node_type = "service"
    return node_type, target


def _is_data_accessor(target: Optional[ClassInfo], method_name: str) -> bool:
    """True if `method_name` is a trivial accessor on a data class."""
    if target is None or not method_name:
        return False
    if not _is_accessor_name(method_name):
        return False
    return _is_data_class(target)


def _is_accessor_name(method_name: str) -> bool:
    """get*/set*/is*/has* where the next char is uppercase."""
    for p in _ACCESSOR_PREFIXES:
        if method_name.startswith(p) and len(method_name) > len(p):
            return method_name[len(p)].isupper()
    return False


def _is_data_class(cls: ClassInfo) -> bool:
    """True if the class is a data carrier: JPA entity, DTO, Lombok @Data, etc."""
    if cls.fqn in _DATA_CLASS_CACHE:
        return _DATA_CLASS_CACHE[cls.fqn]

    result = False
    if cls.simple_name.endswith(_DATA_CLASS_SUFFIXES):
        result = True
    elif any(a in _DATA_CLASS_ANNOTATIONS for a in cls.annotations):
        result = True
    elif cls.methods:
        # Fallback: a class where almost every method is named like an accessor
        # is treated as data even without explicit annotations.
        accessor_methods = sum(
            1 for m in cls.methods
            if _is_accessor_name(m.name)
            or m.name in {"toString", "equals", "hashCode", "<init>", "builder", "toBuilder", "of"}
        )
        if len(cls.methods) >= 4 and accessor_methods / len(cls.methods) >= 0.85:
            result = True

    _DATA_CLASS_CACHE[cls.fqn] = result
    return result


def _args_abbr_from_call(call: ResolvedCall) -> str:
    """Best-effort short arg list. Uses rawText if available, falls back to argTypes."""
    if call.raw_text:
        m = re.search(r"\(([^)]*)\)", call.raw_text)
        if m:
            raw = m.group(1)
            # Tokenize to lower-case names (variables, accessor calls) preferentially.
            tokens = re.findall(r"\b([a-z][\w]*)\b", raw)
            tokens = [t for t in tokens if t not in {"new", "null", "true", "false", "this", "super"}]
            if tokens:
                abbr = ", ".join(tokens[:3])
                if len(tokens) > 3:
                    abbr += ", …"
                return abbr
    # Fallback: use resolved arg types, simple-naming each.
    if call.arg_types:
        simples = [t.split("<", 1)[0].rsplit(".", 1)[-1] for t in call.arg_types]
        abbr = ", ".join(simples[:3])
        if len(simples) > 3:
            abbr += ", …"
        return abbr
    return ""
