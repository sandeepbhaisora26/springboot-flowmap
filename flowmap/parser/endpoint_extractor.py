"""
Extracts REST endpoints from @RestController / @Controller classes.
Returns a flat list of Endpoint objects.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .scanner import ClassInfo, MethodInfo


_HTTP_ANNOTATIONS = {
    "GetMapping": "GET",
    "PostMapping": "POST",
    "PutMapping": "PUT",
    "DeleteMapping": "DELETE",
    "PatchMapping": "PATCH",
    "RequestMapping": "ANY",
}

_PATH_RE = re.compile(r'@\w+Mapping\s*\(\s*(?:value\s*=\s*)?["\{]([^"}\)]+)["\}]')
_PATH_ALT_RE = re.compile(r'@\w+Mapping\s*\(\s*(?:value\s*=\s*)?"([^"]+)"')
_MAPPING_ANY_RE = re.compile(
    r'@RequestMapping\s*\([^)]*method\s*=\s*RequestMethod\.(\w+)[^)]*\)'
)


@dataclass
class Endpoint:
    id: str                   # unique: "GET /api/rest/relationship"
    http_method: str          # GET, POST, etc. or ANY
    path: str                 # /api/rest/relationship
    controller_class: str     # simple name
    controller_fqn: str
    handler_method: str       # method name on controller
    handler_method_params: list[str]
    service_fields: list[str] = field(default_factory=list)  # injected service names


def extract_endpoints(index: dict[str, ClassInfo]) -> list[Endpoint]:
    endpoints: list[Endpoint] = []

    for cls in index.values():
        if not _is_controller(cls):
            continue

        class_path = _extract_class_path(cls.raw_source, cls.simple_name)
        injected = _injected_services(cls)

        for method in cls.methods:
            ep = _extract_endpoint(method, cls, class_path, injected)
            if ep:
                endpoints.append(ep)

    endpoints.sort(key=lambda e: (e.path, e.http_method))
    return endpoints


# ---------------------------------------------------------------------------

def _is_controller(cls: ClassInfo) -> bool:
    return any(a in ("RestController", "Controller") for a in cls.annotations)


def _extract_class_path(source: str, class_name: str) -> str:
    m = re.search(
        r'@RequestMapping\s*\(\s*(?:value\s*=\s*)?"([^"]+)"', source
    )
    return m.group(1).rstrip("/") if m else ""


def _extract_endpoint(
    method: MethodInfo,
    cls: ClassInfo,
    class_path: str,
    injected: list[str],
) -> Optional[Endpoint]:
    http_method = None

    for ann in method.annotations:
        if ann in _HTTP_ANNOTATIONS:
            http_method = _HTTP_ANNOTATIONS[ann]
            break

    if http_method is None:
        return None

    # Extract path + resolve actual HTTP method from annotation text
    method_path, resolved_http = _extract_method_annotation(cls.raw_source, method.name)

    if http_method == "ANY":
        # @RequestMapping — use resolved method (GET/POST/etc.) if found, else keep ANY
        http_method = resolved_http or "ANY"

    full_path = (class_path + "/" + method_path.lstrip("/")).rstrip("/") or "/"
    ep_id = f"{http_method} {full_path}"

    return Endpoint(
        id=ep_id,
        http_method=http_method,
        path=full_path,
        controller_class=cls.simple_name,
        controller_fqn=cls.fqn,
        handler_method=method.name,
        handler_method_params=method.params,
        service_fields=injected,
    )


def _extract_method_annotation(source: str, method_name: str) -> tuple[str, Optional[str]]:
    """Find the @*Mapping annotation above the method; return (path, http_method_or_None)."""
    pattern = re.compile(
        r"(@(?:Get|Post|Put|Delete|Patch|Request)Mapping[^)]*\))[^{]*?\b"
        + re.escape(method_name) + r"\s*\(",
        re.DOTALL,
    )
    m = pattern.search(source)
    if not m:
        return "", None

    ann_text = m.group(1)

    # Extract path string
    pm = re.search(r'"([^"]+)"', ann_text)
    path = pm.group(1) if pm else ""

    # Extract explicit HTTP method from @RequestMapping(method = RequestMethod.XXX)
    mm = _MAPPING_ANY_RE.search(ann_text)
    http_method = mm.group(1) if mm else None

    return path, http_method


def _injected_services(cls: ClassInfo) -> list[str]:
    """Return simple names of @Autowired fields whose type doesn't end in Repository."""
    result = []
    for f in cls.fields:
        if "Autowired" in f.annotations or "Inject" in f.annotations:
            type_base = f.type_name.split("<")[0].strip()
            if not type_base.endswith("Repository"):
                result.append(type_base)
    return result
