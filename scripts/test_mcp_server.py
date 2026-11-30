#!/usr/bin/env python3
"""End-to-end check for the Capsule Cinema MCP server.

Speaks the real MCP protocol over stdio: it initializes a session, lists the
tools, and calls the read-only ones. A tool that only "looks" wired up will
fail here rather than in a client's tool list.

Run it with:

    python scripts/test_mcp_server.py
"""

from __future__ import annotations

import asyncio
import json
import sys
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

    failures: list[str] = []

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            print(f"server: {init.serverInfo.name} v{init.serverInfo.version}")

            tools = await session.list_tools()
            names = [tool.name for tool in tools.tools]
            print(f"tools ({len(names)}): {', '.join(names)}")

            expected = {
                "check_environment",
                "list_capsules",
                "show_capsule",
                "doctor_capsule",
                "list_providers",
                "plan_capsule",
                "produce_capsule",
                "produce_video",
                "repair_scene",
                "reassemble_workspace",
                "inspect_workspace",
            }
            missing = expected - set(names)
            if missing:
                failures.append(f"missing tools: {sorted(missing)}")

            for tool in tools.tools:
                if not tool.description:
                    failures.append(f"tool {tool.name} has no description")
                if tool.inputSchema.get("type") != "object":
                    failures.append(
                        f"tool {tool.name} has no object input schema"
                    )

            # Call the read-only tools and confirm they answer with real data.
            result = await _timed(session, "list_capsules", {})
            payload = _first_json(result)
            if not payload or not payload.get("ok"):
                failures.append("list_capsules did not return ok=True")
            else:
                capsules = payload.get("data", {}).get("capsules", [])
                print(f"list_capsules -> {len(capsules)} capsules")
                if capsules:
                    first = capsules[0]["name"]
                    shown = await _timed(
                        session, "show_capsule", {"name": first}
                    )
                    shown_payload = _first_json(shown)
                    if not shown_payload or not shown_payload.get("ok"):
                        failures.append(f"show_capsule({first}) failed")
                    else:
                        print(f"show_capsule({first}) -> ok")

                    doctor = await _timed(
                        session, "doctor_capsule", {"name": first}
                    )
                    doctor_payload = _first_json(doctor)
                    if doctor_payload is None:
                        failures.append(f"doctor_capsule({first}) returned no data")
                    else:
                        print(
                            f"doctor_capsule({first}) -> "
                            f"status={doctor_payload.get('status')}"
                        )

            env = await _timed(session, "check_environment", {})
            env_payload = _first_json(env)
            if not env_payload or not env_payload.get("ok"):
                failures.append("check_environment did not return ok=True")
            else:
                print("check_environment -> ok")
            providers = await _timed(session, "list_providers", {})
            providers_payload = _first_json(providers)
            if providers_payload is None:
                failures.append("list_providers returned no data")
            else:
                print("list_providers -> ok")

            # A bad capsule name must fail as data, not as a server crash.
            bad = await _timed(session, "show_capsule", {"name": "../escape"})
            bad_payload = _first_json(bad)
            if bad_payload is None or bad_payload.get("ok"):
                failures.append(
                    "show_capsule accepted a traversal name; it must be rejected"
                )
            else:
                print("show_capsule('../escape') -> rejected as expected")

            # Every tool must answer with the same envelope shape.
            for tool, arguments in (
                ("list_capsules", {}),
                ("check_environment", {}),
                ("list_providers", {}),
                ("inspect_workspace", {"workspace_dir": str(PROJECT_ROOT / "output")}),
            ):
                payload = _first_json(await _timed(session, tool, arguments))
                if payload is None:
                    failures.append(f"{tool} returned no payload")
                    continue
                for key in ("ok", "status", "data", "issues"):
                    if key not in payload:
                        failures.append(f"{tool} payload is missing '{key}'")
                if payload.get("ok") is not True:
                    failures.append(f"{tool} reported ok=False")

            # A rejected request must also carry the full envelope.
            rejected = _first_json(
                await _timed(
                    session, "inspect_workspace", {"workspace_dir": "/nope/not/here"}
                )
            )
            if rejected is None:
                failures.append("rejected request returned no payload")
            else:
                for key in ("ok", "status", "data", "issues", "error"):
                    if key not in rejected:
                        failures.append(f"rejected payload is missing '{key}'")
                if rejected.get("ok") is not False:
                    failures.append("rejected request reported ok=True")

    if failures:
        print("\nFAILED:")
        for item in failures:
            print(f"  - {item}")
        return 1

    print("\nAll MCP checks passed.")
    return 0


async def _timed(session: Any, tool: str, arguments: dict[str, Any]) -> Any:
    """Call a tool and report how long it took."""
    import time

    started = time.monotonic()
    result = await session.call_tool(tool, arguments)
    elapsed = time.monotonic() - started
    print(f"  [{tool}] took {elapsed:.1f}s")
    return result


def _first_json(result: Any) -> dict[str, Any] | None:
    """Return the first JSON payload carried by a tool result."""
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
