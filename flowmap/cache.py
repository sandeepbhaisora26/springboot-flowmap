"""
File-based JSON cache for parsed project data.
Keyed by (project_path, list of (file_path, mtime)) — invalidates when any
Java file changes.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Optional


_CACHE_ROOT = Path.home() / ".flowmap" / "cache"


def _project_key(project_root: str) -> str:
    return hashlib.md5(os.path.abspath(project_root).encode()).hexdigest()


def _mtimes_hash(project_root: str) -> str:
    h = hashlib.md5()
    for p in sorted(Path(project_root).rglob("*.java")):
        try:
            h.update(f"{p}:{p.stat().st_mtime}".encode())
        except OSError:
            pass
    return h.hexdigest()


def _cache_dir(project_root: str, variant: str = "") -> Path:
    suffix = f"-{variant}" if variant else ""
    return _CACHE_ROOT / (_project_key(project_root) + suffix)


def load(project_root: str, variant: str = "") -> Optional[dict]:
    d = _cache_dir(project_root, variant)
    data_file = d / "data.json"
    key_file = d / "mtime_key.txt"

    if not data_file.exists() or not key_file.exists():
        return None

    stored_key = key_file.read_text().strip()
    current_key = _mtimes_hash(project_root)
    if stored_key != current_key:
        return None

    try:
        return json.loads(data_file.read_text())
    except Exception:
        return None


def save(project_root: str, data: Any, variant: str = "") -> None:
    d = _cache_dir(project_root, variant)
    d.mkdir(parents=True, exist_ok=True)
    (d / "mtime_key.txt").write_text(_mtimes_hash(project_root))
    (d / "data.json").write_text(json.dumps(data, default=str))
