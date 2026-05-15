"""
Extracts @Entity classes and identifies fields that appear in multiple
distinct calling flows (multi-use fields).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .scanner import ClassInfo, FieldInfo


@dataclass
class EntityField:
    name: str
    type_name: str
    column_name: str        # from @Column(name=...) or snake_case of field name
    annotations: list[str]
    used_in_services: list[str] = field(default_factory=list)  # service simple names
    is_multi_use: bool = False


@dataclass
class EntityInfo:
    simple_name: str
    fqn: str
    table_name: str         # from @Table(name=...) or class name
    fields: list[EntityField]


def extract_entities(index: dict[str, ClassInfo]) -> list[EntityInfo]:
    entities: list[EntityInfo] = []

    service_sources: dict[str, str] = {
        name: cls.raw_source
        for name, cls in index.items()
        if (name.endswith("ServiceImpl") or name.endswith("Service"))
        and not name.endswith("Repository")
    }

    for cls in index.values():
        if not _is_entity(cls):
            continue
        entity = _build_entity_info(cls, service_sources)
        entities.append(entity)

    entities.sort(key=lambda e: e.simple_name)
    return entities


def entity_to_dict(e: EntityInfo) -> dict:
    return {
        "name": e.simple_name,
        "fqn": e.fqn,
        "tableName": e.table_name,
        "fields": [
            {
                "name": f.name,
                "type": f.type_name,
                "column": f.column_name,
                "annotations": f.annotations,
                "usedIn": f.used_in_services,
                "multiUse": f.is_multi_use,
            }
            for f in e.fields
        ],
    }


# ---------------------------------------------------------------------------

_TABLE_RE = re.compile(r'@Table\s*\(\s*(?:name\s*=\s*)?["\']?(\w+)["\']?')
_COLUMN_RE = re.compile(r'@Column\s*\([^)]*name\s*=\s*"([^"]+)"')


def _is_entity(cls: ClassInfo) -> bool:
    return "Entity" in cls.annotations


def _camel_to_snake(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def _build_entity_info(
    cls: ClassInfo, service_sources: dict[str, str]
) -> EntityInfo:
    # table name
    table_m = _TABLE_RE.search(cls.raw_source)
    table_name = table_m.group(1) if table_m else _camel_to_snake(cls.simple_name)

    fields: list[EntityField] = []
    for f in cls.fields:
        if any(a in ("Transient", "Id") for a in f.annotations):
            continue
        col_m = _COLUMN_RE.search(cls.raw_source[
            max(0, cls.raw_source.find(f" {f.name}") - 300):
            cls.raw_source.find(f" {f.name}") + 20
        ])
        col_name = col_m.group(1) if col_m else _camel_to_snake(f.name)

        used_in = _find_service_usages(cls.simple_name, f.name, service_sources)
        ef = EntityField(
            name=f.name,
            type_name=f.type_name,
            column_name=col_name,
            annotations=f.annotations,
            used_in_services=used_in,
            is_multi_use=len(used_in) > 1,
        )
        fields.append(ef)

    return EntityInfo(
        simple_name=cls.simple_name,
        fqn=cls.fqn,
        table_name=table_name,
        fields=fields,
    )


def _find_service_usages(
    entity_name: str, field_name: str, service_sources: dict[str, str]
) -> list[str]:
    """Find which services reference this entity's field (by name)."""
    results: list[str] = []
    patterns = [
        re.compile(r"\b" + re.escape(field_name) + r"\b"),
        re.compile(r"\." + re.escape(field_name) + r"\b"),
        re.compile(r"get" + field_name[0].upper() + field_name[1:] + r"\b"),
    ]
    for service_name, source in service_sources.items():
        # Only include if entity class is mentioned (reduces false positives)
        if entity_name not in source:
            continue
        if any(p.search(source) for p in patterns):
            # Use simple name (strip Impl suffix for display)
            display = service_name.replace("Impl", "")
            results.append(display)
    return sorted(set(results))
