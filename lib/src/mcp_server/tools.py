"""Tool implementations for the Capsule Cinema MCP server.

Each function here maps one MCP tool onto an existing runtime capability.
The tools are deliberately thin: they validate their inputs, call the
library or the wrapper scripts, and return plain dictionaries that an agent
can act on directly.

Two groups of tools exist:

* Read-only discovery tools (``list_capsules``, ``show_capsule``,
  ``doctor_capsule``, ``check_environment``) are cheap and safe.
* Production tools (``plan_capsule``, ``produce_capsule``,
  ``produce_video``) may create files and, for AI routes, may call paid
  providers. They state that cost in their descriptions so an agent can ask
  the user before running them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .bridge import (
    PROJECT_ROOT,
    SCRIPTS_DIR,
    CommandResult,
    load_env,
    resolve_capsule_root,
    resolve_output_dir,
    run_command_async,
    validate_name,
)


def _envelope(result: CommandResult, *, tool: str) -> dict[str, Any]:
    """Shape a command result into the payload agents receive.

    The wrappers print a full result envelope, so its ``ok``, ``status``,
    ``data``, and ``issues`` fields are lifted to the top level instead of
    being nested one level deeper. An agent then reads the same shape from
    every tool.
    """
    payload: dict[str, Any] = {"tool": tool}

    inner = result.data
    if isinstance(inner.get("ok"), bool):
        payload["ok"] = inner["ok"]
        payload["status"] = inner.get("status", "")
        inner_data = inner.get("data")
        payload["data"] = inner_data if isinstance(inner_data, dict) else {}
        issues = inner.get("issues")
        payload["issues"] = issues if isinstance(issues, list) else []
    else:
        payload["ok"] = result.ok
        payload["status"] = "ok" if result.ok else "failed"
        payload["data"] = inner
        payload["issues"] = []

    if not payload["ok"]:
        payload["error"] = (
            result.error
            or _first_issue_message(payload["issues"])
            or "Command failed."
        )
    if result.stderr.strip():
        tail = result.stderr.strip().splitlines()[-25:]
        payload["stderr_tail"] = "\n".join(tail)
    return payload


def _first_issue_message(issues: Any) -> str | None:
    """Return the message of the first issue, if the list has one."""
    if not isinstance(issues, list):
        return None
    for item in issues:
        if isinstance(item, dict):
            message = item.get("message")
            if message:
                return str(message)
            if item.get("code"):
                return str(item["code"])
    return None


def _invalid_request(error: str) -> dict[str, Any]:
    """Build the standard rejection payload.

    Every tool answers with the same envelope, so an agent can read
    ``ok``, ``status``, ``data``, and ``issues`` the same way everywhere.
    """
    return {
        "ok": False,
        "status": "invalid_request",
        "data": {},
        "issues": [{"code": "invalid_request", "message": error, "severity": "error"}],
        "error": error,
    }


def _capsule_search_roots() -> list[str]:
    return [str(resolve_capsule_root())]


# --------------------------------------------------------------------------
# Discovery tools
# --------------------------------------------------------------------------


def list_capsules() -> dict[str, Any]:
    """List every active capsule package with its summary and inputs."""
    from src.capsules.catalog import discover_capsules

    load_env()
    envelope = discover_capsules(_capsule_search_roots())
    payload = envelope.model_dump()
    payload["ok"] = envelope.ok
    payload["status"] = envelope.status
    return payload


def show_capsule(name: str) -> dict[str, Any]:
    """Show one capsule: promise, match rules, inputs, and read order."""
    from src.capsules.catalog import show_capsule as _show

    load_env()
    try:
        safe_name = validate_name(name, "capsule name")
    except ValueError as exc:
        return _invalid_request(str(exc))

    envelope = _show(safe_name, _capsule_search_roots())
    payload = envelope.model_dump()
    payload["ok"] = envelope.ok
    payload["status"] = envelope.status
    return payload


def doctor_capsule(name: str) -> dict[str, Any]:
    """Diagnose a capsule: check its files, inputs, and runtime readiness."""
    from src.capsules.doctor import doctor_capsule as _doctor

    load_env()
    try:
        safe_name = validate_name(name, "capsule name")
    except ValueError as exc:
        return _invalid_request(str(exc))

    envelope = _doctor(safe_name, _capsule_search_roots())
    payload = envelope.model_dump()
    payload["ok"] = envelope.ok
    payload["status"] = envelope.status
    return payload


async def check_environment() -> dict[str, Any]:
    """Report the runtime state: Python, FFmpeg, providers, and open routes.

    The check only reports whether a credential variable is set. It never
    calls a paid API and never prints a secret value.
    """
    load_env()
    result = await run_command_async(
        [str(SCRIPTS_DIR / "quickstart.py"), "--json"],
        timeout=180,
    )
    payload = _envelope(result, tool="check_environment")
    if result.data:
        payload["data"] = result.data
    return payload


async def list_providers() -> dict[str, Any]:
    """List the registered providers and which capabilities they unlock."""
    load_env()
    result = await run_command_async(
        [str(SCRIPTS_DIR / "provider_menu.py"), "--json"],
        timeout=120,
    )
    payload = _envelope(result, tool="list_providers")
    if result.data:
        payload["data"] = result.data
    return payload


# --------------------------------------------------------------------------
# Planning and production tools
# --------------------------------------------------------------------------


async def plan_capsule(
    name: str,
    topic: str,
    params: dict[str, Any] | None = None,
    output_dir: str | None = None,
) -> dict[str, Any]:
    """Preview a capsule run without generating any media.

    Use this first. It validates the request against the capsule contract
    and reports the production plan and the lifecycle digest, so a bad
    request is caught before any paid call happens.
    """
    load_env()
    try:
        safe_name = validate_name(name, "capsule name")
        target = resolve_output_dir(output_dir, default_name=f"plan_{safe_name}")
    except ValueError as exc:
        return _invalid_request(str(exc))

    args = [
        str(SCRIPTS_DIR / "capsule.py"),
        "plan",
        safe_name,
        "--topic",
        topic,
        "--params-json",
        json.dumps(params or {}, ensure_ascii=False),
        "--output-dir",
        str(target),
    ]
    result = await run_command_async(args, timeout=600)
    payload = _envelope(result, tool="plan_capsule")
    payload.setdefault("output_dir", str(target))

    # Echo the recipe contract next to the plan. A plan that validates can
    # still miss a material the recipe expects the caller to supply, so the
    # agent needs the required inputs and the usage boundary in one place.
    contract = _contract_summary(safe_name)
    if contract:
        payload["capsule_contract"] = contract
    return payload


def _contract_summary(name: str) -> dict[str, Any] | None:
    """Return the public contract of a capsule, or None when unavailable."""
    try:
        from src.capsules.catalog import show_capsule as _show

        envelope = _show(name, _capsule_search_roots())
    except Exception:  # noqa: BLE001 - the contract is a bonus, not a gate
        return None
    if not envelope.ok:
        return None
    capsule = envelope.data.get("capsule")
    if not isinstance(capsule, dict):
        return None
    return {
        "summary": capsule.get("summary"),
        "when_to_use": capsule.get("when_to_use"),
        "when_not_to_use": capsule.get("when_not_to_use"),
        "required_inputs": capsule.get("required_inputs"),
        "inputs": capsule.get("inputs"),
    }


async def produce_capsule(
    name: str,
    topic: str,
    params: dict[str, Any] | None = None,
    output_dir: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Produce a video with a capsule recipe.

    This runs the real production pipeline and may call paid image, video,
    or TTS providers. Run ``plan_capsule`` first, and confirm the cost with
    the user before calling this on an AI-backed recipe.

    Set ``dry_run`` to validate the request without generating media.
    """
    load_env()
    try:
        safe_name = validate_name(name, "capsule name")
        target = resolve_output_dir(output_dir, default_name=f"run_{safe_name}")
    except ValueError as exc:
        return _invalid_request(str(exc))

    args = [
        str(SCRIPTS_DIR / "capsule.py"),
        "run",
        safe_name,
        "--topic",
        topic,
        "--params-json",
        json.dumps(params or {}, ensure_ascii=False),
        "--output-dir",
        str(target),
    ]
    if dry_run:
        # The `run` subcommand has no dry-run flag; the dry run is the
        # `plan` action, which validates the request and generates nothing.
        args[1] = "plan"

    result = await run_command_async(args, timeout=3600)
    payload = _envelope(result, tool="produce_capsule")
    payload.setdefault("output_dir", str(target))
    payload.setdefault("capsule", safe_name)
    if not payload.get("ok"):
        # A failed run usually means a missing material the recipe expects.
        # Hand back the contract so the agent can fix the request and retry.
        contract = _contract_summary(safe_name)
        if contract:
            payload["capsule_contract"] = contract
    return payload


async def produce_video(
    requirements: str,
    capsule: str | None = None,
    capsule_params: dict[str, Any] | None = None,
    target_duration: int | None = None,
    aspect_ratio: str | None = None,
    storyboard_only: bool = False,
    output_dir: str | None = None,
    storyboard_path: str | None = None,
) -> dict[str, Any]:
    """Produce a short video from a free-text requirement.

    This is the general route when no specific capsule fits. It may call paid
    providers for images, video, and voice. Use ``storyboard_only`` to get a
    storyboard and shot list without generating any media, which is the
    cheapest way to confirm the direction first. Pass ``storyboard_path`` to
    lock a rea-video storyboard: the studio skips the planner and uses that
    shot list verbatim, on the general route as well as with a capsule.
    """
    load_env()
    if not (requirements or "").strip():
        return _invalid_request("requirements must not be empty.")

    try:
        if capsule:
            safe_capsule = validate_name(capsule, "capsule name")
        else:
            safe_capsule = None
        target = resolve_output_dir(output_dir, default_name="mcp_video_run")
    except ValueError as exc:
        return _invalid_request(str(exc))

    # Validate the locked storyboard up front with the same rules the flow uses
    # when it reads it, so a bad path fails as a readable invalid_argument here
    # instead of blowing up mid-run. Reuse the resolved absolute path downstream.
    if storyboard_path:
        from src.contracts.locked_storyboard import validate_locked_storyboard_path

        try:
            storyboard_path = str(validate_locked_storyboard_path(storyboard_path))
        except ValueError as exc:
            return _invalid_request(str(exc))

    args = [
        str(SCRIPTS_DIR / "run_video.py"),
        "--user_requirements",
        requirements,
    ]
    if safe_capsule:
        args += ["--capsule", safe_capsule]
    if capsule_params:
        args += [
            "--capsule_params_json",
            json.dumps(capsule_params, ensure_ascii=False),
        ]
    if target_duration:
        args += ["--target_duration", str(int(target_duration))]
    if aspect_ratio:
        args += ["--aspect_ratio", aspect_ratio]
    if storyboard_only:
        args.append("--storyboard_only")
    if storyboard_path:
        args += ["--storyboard_path", storyboard_path]

    result = await run_command_async(args, timeout=3600)
    payload = _envelope(result, tool="produce_video")
    payload.setdefault("storyboard_only", storyboard_only)
    payload.setdefault("requirements", requirements)
    return payload


async def repair_scene(
    workspace_dir: str,
    scene_id: str,
    image_prompt: str | None = None,
    video_prompt: str | None = None,
    skip_image: bool = False,
) -> dict[str, Any]:
    """Regenerate one failing scene inside an existing workspace.

    Use this when a run finished with QA blockers on a single shot, instead
    of rerunning the whole video. It may call paid providers for the
    regenerated scene.
    """
    load_env()
    workspace = Path(workspace_dir).expanduser()
    if not workspace.is_absolute():
        workspace = (PROJECT_ROOT / workspace).resolve()
    if not workspace.is_dir():
        return _invalid_request(f"workspace_dir does not exist: {workspace}")

    args = [
        str(SCRIPTS_DIR / "run_scene.py"),
        "--workspace_dir",
        str(workspace),
        "--scene_id",
        str(scene_id),
    ]
    if image_prompt:
        args += ["--image_prompt", image_prompt]
    if video_prompt:
        args += ["--video_prompt", video_prompt]
    if skip_image:
        args.append("--skip_image")

    result = await run_command_async(args, timeout=1800)
    payload = _envelope(result, tool="repair_scene")
    payload.setdefault("workspace_dir", str(workspace))
    payload.setdefault("scene_id", str(scene_id))
    return payload


async def reassemble_workspace(
    workspace_dir: str,
    video_files: list[str] | None = None,
) -> dict[str, Any]:
    """Reassemble a workspace into a final video.

    Use this after ``repair_scene`` fixed a shot: the repaired clip is
    written into the workspace, and this re-runs voice, subtitles, music,
    and the final assembly. Reads the storyboard order when ``video_files``
    is omitted.
    """
    load_env()
    workspace = Path(workspace_dir).expanduser()
    if not workspace.is_absolute():
        workspace = (PROJECT_ROOT / workspace).resolve()
    if not workspace.is_dir():
        return _invalid_request(f"workspace_dir does not exist: {workspace}")

    args = [
        str(SCRIPTS_DIR / "run_concat.py"),
        "--workspace_dir",
        str(workspace),
    ]
    if video_files:
        args += [
            "--video_files",
            json.dumps(list(video_files), ensure_ascii=False),
        ]

    result = await run_command_async(args, timeout=3600)
    payload = _envelope(result, tool="reassemble_workspace")
    payload.setdefault("workspace_dir", str(workspace))
    return payload


async def inspect_workspace(workspace_dir: str) -> dict[str, Any]:
    """Inspect an existing run directory and report its artifacts and state.

    Read-only. Use it to find the video, storyboard, QA report, release
    checkpoint, and any blockers left by a previous run.
    """
    load_env()
    workspace = Path(workspace_dir).expanduser()
    if not workspace.is_absolute():
        workspace = (PROJECT_ROOT / workspace).resolve()
    if not workspace.is_dir():
        return _invalid_request(f"workspace_dir does not exist: {workspace}")

    result = await run_command_async(
        [str(SCRIPTS_DIR / "capsule.py"), "list"],
        timeout=120,
    )
    artifacts: dict[str, Any] = {}
    for pattern, key in (
        ("*.mp4", "videos"),
        ("*.json", "json_files"),
        ("*.md", "markdown_files"),
        ("*.png", "images"),
        ("*.jpg", "images"),
    ):
        found = sorted(p.name for p in workspace.rglob(pattern))
        if found:
            artifacts.setdefault(key, [])
            artifacts[key] = artifacts[key] + found

    checkpoint = workspace / "release" / "release_checkpoint.json"
    if checkpoint.is_file():
        try:
            artifacts["release_checkpoint"] = json.loads(
                checkpoint.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            artifacts["release_checkpoint"] = {"error": "unreadable"}

    return {
        "ok": True,
        "status": "workspace_inspected",
        "data": {
            "workspace_dir": str(workspace),
            "artifacts": artifacts,
            "capsule_count": (
                len(result.data.get("capsules", [])) if result.ok else None
            ),
        },
        "issues": [],
    }


async def _run_edit_tool(tool: str, operation: str, *args: Any) -> dict[str, Any]:
    import asyncio

    try:
        from src import editable_project
        from src.editable_media import ProviderUnavailable
    except ImportError as exc:
        return _edit_failure("edit_unavailable", str(exc))

    def invoke() -> dict:
        if operation in {"read_snapshot", "start_preview"}:
            load_env()
        return getattr(editable_project, operation)(*args)

    try:
        data = await asyncio.to_thread(invoke)
        if data.get("state") == "failed":
            return _edit_failure(data["code"], data["message"], data={"state": "failed"})
        return _envelope(CommandResult(ok=True, returncode=0, stdout="", stderr="", data=data), tool=tool)
    except editable_project.EditError as exc:
        return _edit_failure(exc.code, str(exc))
    except ProviderUnavailable as exc:
        return _edit_failure("provider_unavailable", str(exc))
    except ValueError as exc:
        return _edit_failure("invalid_request", str(exc))
    except Exception as exc:
        return _edit_failure("edit_failed", str(exc) or type(exc).__name__)


def _edit_failure(code: str, message: str, *, data: dict | None = None) -> dict[str, Any]:
    payload = _invalid_request(message)
    payload["status"] = "invalid_request" if code == "invalid_request" else "failed"
    payload["error"] = {"code": code, "message": message}
    payload["issues"][0]["code"] = code
    if data is not None:
        payload["data"] = data
    return payload


async def read_editable_project(workspace_dir: str) -> dict[str, Any]:
    return await _run_edit_tool("read_editable_project", "read_snapshot", workspace_dir)


async def preview_edit(
    workspace_dir: str,
    revision: str,
    request_id: str,
    edit: dict[str, Any],
) -> dict[str, Any]:
    return await _run_edit_tool("preview_edit", "start_preview", workspace_dir, revision, request_id, edit)


async def get_edit_job(workspace_dir: str, job_id: str) -> dict[str, Any]:
    return await _run_edit_tool("get_edit_job", "get_job", workspace_dir, job_id)


async def render_edit_version(
    workspace_dir: str,
    revision: str,
    request_id: str,
    preview_ids: list[str],
) -> dict[str, Any]:
    return await _run_edit_tool(
        "render_edit_version", "render_version", workspace_dir, revision, request_id, preview_ids,
    )
