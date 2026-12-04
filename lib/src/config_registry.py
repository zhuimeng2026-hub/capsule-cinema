"""Load public registries with optional, Git-ignored local overlays.

The public repository contains only approved official integrations and
publishable workflow examples. A developer may keep additional adapters in
``local-channels/`` without adding provider names, endpoints, or credentials to
the Git history.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import yaml


LIB_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = LIB_DIR.parent
PUBLIC_CONFIG_DIR = LIB_DIR / "config"


def local_channels_dir() -> Path:
    configured = os.getenv("CAPSULE_CINEMA_LOCAL_CHANNELS_DIR", "").strip()
    return Path(configured).expanduser() if configured else PROJECT_DIR / "local-channels"


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    if path.suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _merge(public: Any, local: Any) -> Any:
    """Overlay ``local`` on ``public``, keeping the shape the file uses.

    Mappings merge by key (local wins). Lists of records keyed by ``key`` (the
    ``env`` registry) merge by that key, so an overlay adds or replaces entries
    instead of dropping the public ones. Anything else: local wins outright.
    """

    public = public if public is not None else type(local)()
    if local in (None, {}, []) or type(local) is not type(public):
        return public if local in (None, {}, []) else local
    if isinstance(public, dict):
        return {**public, **local}
    if isinstance(public, list):
        if not public or not all(isinstance(item, dict) and "key" in item for item in public + local):
            return local
        merged = {item["key"]: item for item in public}
        merged.update({item["key"]: item for item in local})
        return list(merged.values())
    return local


def load_registry(filename: str, mapping_key: str) -> Any:
    """Merge a public section with an optional local section of the same name.

    Local records replace public records with the same key. This is deliberate:
    a local checkout may preserve compatibility aliases, while a clean public
    clone sees only the audited official surface. A missing section yields an
    empty container so callers can iterate without a None check.
    """

    public = _read(PUBLIC_CONFIG_DIR / filename).get(mapping_key)
    local = _read(local_channels_dir() / filename).get(mapping_key)
    if local is None:
        return public if public is not None else {}
    return _merge(public, local)


def load_tool_registry() -> dict[str, Any]:
    return load_registry("tool_registry.yaml", "tools")


def load_tool_capabilities() -> dict[str, Any]:
    return load_registry("tool_capabilities.yaml", "tools")
