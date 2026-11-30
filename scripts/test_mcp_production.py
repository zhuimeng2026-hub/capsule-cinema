#!/usr/bin/env python3
"""Prove the MCP server can drive a real local production run.

This is the end-to-end check that matters: it calls the MCP server over the
real protocol and asks it to render a video with the `repo_signal_grid`
recipe, which runs locally with Pillow and FFmpeg and needs no provider
credentials.

The render is CPU-bound and takes minutes, so this is a separate script
from the fast protocol suite.

Run it with:

    python scripts/test_mcp_production.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
for import_root in (PROJECT_ROOT / "lib", PROJECT_ROOT / "scripts"):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))


async def run() -> int:
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ModuleNotFoundError:
        print("SKIP: the MCP SDK is not installed.")
        return 0

    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(PROJECT_ROOT / "scripts" / "mcp_server.py")],
        cwd=str(PROJECT_ROOT),
    )

    output_dir = "output/mcp_production_check"

    # The recipe needs the browser screenshots and the profile that a real
    # agent prepares before rendering. Reuse a known-good parameter set when
    # one exists so this check exercises the render path, not the setup.
    params = _production_params()
    if params is None:
        print(
            "SKIP: no prepared params/profile.json found to render from.\n"
            "Run the repo_signal_grid recipe once by hand, then re-run this check."
        )
        return 0

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            print("planning...")
            plan = await session.call_tool(
                "plan_capsule",
                {"name": "repo_signal_grid", "topic": "Capsule Cinema 项目介绍",
                 "params": params,
                 "output_dir": f"{output_dir}_plan"},
            )
            plan_payload = _first_json(plan)
            if not plan_payload or not plan_payload.get("ok"):
                print(f"plan failed: {plan_payload}")
                return 1
            print(f"plan ok, digest={plan_payload['data']['lifecycle']['plan_digest'][:16]}")

            print("producing (this renders a real video, please wait)...")
            started = time.monotonic()
            produced = await session.call_tool(
                "produce_capsule",
                {"name": "repo_signal_grid", "topic": "Capsule Cinema 项目介绍",
                 "params": params,
                 "output_dir": output_dir},
            )
            elapsed = time.monotonic() - started
            payload = _first_json(produced)
            if not payload:
                print("production returned no payload")
                return 1

            print(f"production finished in {elapsed:.0f}s")
            print(f"ok={payload.get('ok')} status={payload.get('status')}")
            if not payload.get("ok"):
                print(f"error: {payload.get('error')}")
                print((payload.get("stderr_tail") or "")[-2000:])
                return 1

            run_dir = Path(payload["data"].get("output_dir", output_dir))
            videos = sorted(run_dir.rglob("*.mp4"))
            if not videos:
                print("no .mp4 was produced")
                return 1

            for video in videos:
                size_mb = video.stat().st_size / (1024 * 1024)
                print(f"video: {video} ({size_mb:.2f} MB)")

            # The workspace must be inspectable afterwards.
            inspected = await session.call_tool(
                "inspect_workspace", {"workspace_dir": str(run_dir)}
            )
            inspected_payload = _first_json(inspected)
            if not inspected_payload or not inspected_payload.get("ok"):
                print("inspect_workspace failed")
                return 1
            artifact_groups = inspected_payload.get("data", {}).get("artifacts", {})
            print(f"inspect_workspace -> {len(artifact_groups)} artifact groups")

    print("\nProduction check passed.")
    return 0


def _production_params() -> dict[str, Any] | None:
    """Load a prepared profile, if a previous run left one behind."""
    for profile in sorted((PROJECT_ROOT / "output").glob("*/params/profile.json")):
        try:
            data = json.loads(profile.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and data.get("scenes"):
            return data
    return None


def _first_json(result: Any) -> dict[str, Any] | None:
    content = getattr(result, "content", None) or []
    for item in content:
        text = getattr(item, "text", None)
        if not text:
            continue
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured
    return None


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
