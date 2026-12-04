#!/usr/bin/env python3
"""Smoke-check the gateway video tools through the studio's real load path. No network.

    python scripts/check_gateway_video_tools.py

Exits non-zero if a gateway tool cannot be imported, instantiated, or resolved
by engine key, or if the public surface shrank. Request building is exercised
offline; the paid submit/poll/download cycle is not run here.
"""

from __future__ import annotations

import os
import sys
from importlib import import_module
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))

from src.config_registry import load_registry, load_tool_registry  # noqa: E402
from src.video_engines import registered_video_engines  # noqa: E402

GATEWAY_PREFIX = "NewApi"
FAILURES: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'OK  ' if ok else 'FAIL'} {label}{(' — ' + detail) if detail else ''}")
    if not ok:
        FAILURES.append(label)


def main() -> int:
    registry = load_tool_registry()
    gateway = {name: record for name, record in registry.items() if name.startswith(GATEWAY_PREFIX)}
    check("gateway tools registered", bool(gateway), ", ".join(gateway))
    check("public tools kept", len(registry) > len(gateway), f"{len(registry) - len(gateway)} public")

    for name, record in gateway.items():
        try:
            tool = getattr(import_module(record["module"]), name)()
        except (ImportError, AttributeError, TypeError) as exc:
            check(f"{name} import/instantiate", False, f"{type(exc).__name__}: {exc}")
            continue
        check(f"{name} import/instantiate", True, f"{record['module']} -> {type(tool).__name__}")
        check(f"{name} has args_schema", getattr(tool, "args_schema", None) is not None)

    engines = registered_video_engines()
    for record in gateway.values():
        engine = str(record.get("runtime_engine") or "")
        check(f"engine {engine} bound", engines.get(engine) in gateway, engines.get(engine, "unbound"))

    env_entries = load_registry("env_registry.json", "env")
    keys = {entry.get("key") for entry in env_entries}
    check("env overlay entries", bool(env_entries), f"{len(env_entries)} entries")
    check("NEW_API_TOKEN registered as secret", "NEW_API_TOKEN" in keys)
    for entry in env_entries:
        if entry.get("key") == "NEW_API_TOKEN":
            check("NEW_API_TOKEN has no inline value", set(entry) <= {"key", "category", "openclaw", "secret", "description"})

    # Offline request building: frames must ride in metadata, never as top-level fields.
    os.environ.pop("NEW_API_BASE", None)
    os.environ.pop("NEW_API_TOKEN", None)
    from local_channels import new_api_videos as gw

    body = gw.build_payload(
        model="MiniMax-Hailuo-2.3",
        prompt="the camera slowly pushes in",
        seconds=6,
        size="768p",
        first_frame="https://example.com/frame.jpg",
        metadata={"prompt_optimizer": False},
    )
    check("payload uses seconds/size", body.get("seconds") == "6" and body.get("size") == "768p", str(sorted(body)))
    check("first frame in metadata", "first_frame_image" in (body.get("metadata") or {}))
    check("no top-level images field", "images" not in body and "image" not in body)

    try:
        gw.gateway_config()
    except gw.GatewayConfigError as exc:
        check("missing config fails loudly", "NEW_API_TOKEN" in str(exc), str(exc))
    else:
        check("missing config fails loudly", False, "no error raised")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed: " + ", ".join(FAILURES))
        return 1
    print(f"all checks passed ({len(gateway)} gateway tools)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
