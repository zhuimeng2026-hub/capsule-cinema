"""Capsule Cinema MCP server.

Serves the local Capsule Cinema studio over the Model Context Protocol so
any MCP-capable agent can discover capsules, diagnose a run, plan a
production, and generate videos without knowing the runtime layout.

The server speaks stdio, which is what Claude Desktop, Cursor, WorkBuddy,
and most other MCP clients expect from a local command. The stdout channel
carries protocol traffic only; all logging goes to stderr.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

from . import tools
from .bridge import PROJECT_ROOT, load_env

SERVER_NAME = "capsule-cinema"
SERVER_VERSION = "2.0.0"

INSTRUCTIONS = """\
Capsule Cinema is a recipe-driven local video studio. Each "capsule" is a
reusable production recipe with a declared promise, a match rule, and typed
inputs.

Working order that avoids wasted work and wasted money:

1. `check_environment` — see whether FFmpeg, a browser, and provider
   credentials are available, and which routes are open right now.
2. `list_capsules` — see the active recipes.
3. `show_capsule` — read one recipe's contract, required inputs, and the
   `when_to_use` / `when_not_to_use` guidance before committing to it.
4. `doctor_capsule` — check that a specific capsule is runnable.
5. `plan_capsule` — validate the request and preview the production plan.
   This costs nothing.
6. `produce_capsule` or `produce_video` — run the real pipeline. These may
   call paid image, video, and TTS providers, so confirm with the user first
   unless they already approved the spend.

For repair work, use `repair_scene` against an existing workspace instead
of rerunning a whole video, then `reassemble_workspace` to join the repaired
shot back into the final cut. Use `inspect_workspace` to locate the outputs
of a previous run.

Prefer the cheapest route that answers the question: `storyboard_only=True`
confirms direction without generating media, and `plan_capsule` validates a
request without any provider call.\
"""


def build_server() -> Any:
    """Create the FastMCP server and register every tool."""
    from mcp.server.fastmcp import FastMCP

    # The SDK logs every request at INFO by default. Keep the console quiet so
    # the client sees a clean server, and let a developer opt back in.
    log_level = os.environ.get("CAPSULE_CINEMA_MCP_LOG_LEVEL", "WARNING").upper()
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        log_level = "WARNING"

    server = FastMCP(
        SERVER_NAME,
        instructions=INSTRUCTIONS,
        log_level=log_level,
    )

    @server.tool(
        name="check_environment",
        title="Check runtime environment",
        description=(
            "Report the local runtime state: Python and FFmpeg versions, whether a "
            "browser for page capture was found, which provider credentials are "
            "configured, and which production routes are open. Read-only, never "
            "calls a paid API, and never prints a secret value. Call this first when "
            "you are unsure what the machine can do right now."
        ),
    )
    async def check_environment() -> dict[str, Any]:
        return await tools.check_environment()
    @server.tool(
        name="list_capsules",
        title="List video recipes",
        description=(
            "List every active capsule package: name, display name, category, "
            "summary, required inputs, and tags. Read-only. Use this to find a "
            "recipe that matches the request before showing its full contract."
        ),
    )
    def list_capsules() -> dict[str, Any]:
        return tools.list_capsules()

    @server.tool(
        name="show_capsule",
        title="Show one recipe contract",
        description=(
            "Show the full contract of one capsule: its promise, when to use it, when "
            "not to use it, every input with its type and whether it is required, and "
            "its read order. Read-only. Call this before planning a run so the "
            "parameters match what the recipe actually expects."
        ),
    )
    def show_capsule(name: str) -> dict[str, Any]:
        return tools.show_capsule(name)

    @server.tool(
        name="doctor_capsule",
        title="Diagnose a recipe",
        description=(
            "Diagnose one capsule package: check that its files are present and "
            "well-formed, that its runner and inputs resolve, and whether it is "
            "runnable on this machine. Read-only. Use this when a run failed or when "
            "the user asks whether a recipe works here."
        ),
    )
    def doctor_capsule(name: str) -> dict[str, Any]:
        return tools.doctor_capsule(name)

    @server.tool(
        name="list_providers",
        title="List providers",
        description=(
            "List the registered image, video, TTS, music, and utility providers with "
            "the capabilities each one unlocks and whether it is configured. "
            "Read-only. Use this to explain what the machine can actually produce."
        ),
    )
    async def list_providers() -> dict[str, Any]:
        return await tools.list_providers()

    @server.tool(
        name="plan_capsule",
        title="Preview a production plan",
        description=(
            "Validate a capsule request and preview the production plan without "
            "generating any media or calling any provider. Returns the plan digest "
            "and the output directory. Use this before `produce_capsule` so a bad "
            "request is caught before any paid call."
        ),
    )
    async def plan_capsule(
        name: str,
        topic: str,
        params: dict[str, Any] | None = None,
        output_dir: str | None = None,
    ) -> dict[str, Any]:
        return await tools.plan_capsule(name, topic, params, output_dir)

    @server.tool(
        name="produce_capsule",
        title="Produce a video with a recipe",
        description=(
            "Run the real production pipeline for one capsule and return the artifact "
            "paths. This may call PAID image, video, and TTS providers and can take "
            "many minutes. Confirm the spend with the user first, and run "
            "`plan_capsule` beforehand. Set dry_run=true to validate the request "
            "without generating media."
        ),
    )
    async def produce_capsule(
        name: str,
        topic: str,
        params: dict[str, Any] | None = None,
        output_dir: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        return await tools.produce_capsule(name, topic, params, output_dir, dry_run)

    @server.tool(
        name="produce_video",
        title="Produce a video from a requirement",
        description=(
            "Produce a short video from a free-text requirement using the general "
            "route, optionally bound to a capsule for its contract and defaults. May "
            "call PAID providers and can take many minutes. Set storyboard_only=true "
            "to get a shot list and storyboard without generating any media, which is "
            "the cheapest way to confirm direction first. Pass storyboard_path "
            "to lock a rea-video storyboard: the studio uses that shot list "
            "verbatim instead of re-planning it."
        ),
    )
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
        return await tools.produce_video(
            requirements,
            capsule,
            capsule_params,
            target_duration,
            aspect_ratio,
            storyboard_only,
            output_dir,
            storyboard_path,
        )

    @server.tool(
        name="repair_scene",
        title="Regenerate one scene",
        description=(
            "Regenerate a single failing scene inside an existing run workspace, "
            "optionally with new image and video prompts. Use this for a targeted "
            "repair instead of rerunning the whole video. May call PAID providers "
            "for the regenerated scene."
        ),
    )
    async def repair_scene(
        workspace_dir: str,
        scene_id: str,
        image_prompt: str | None = None,
        video_prompt: str | None = None,
        skip_image: bool = False,
    ) -> dict[str, Any]:
        return await tools.repair_scene(
            workspace_dir, scene_id, image_prompt, video_prompt, skip_image
        )

    @server.tool(
        name="reassemble_workspace",
        title="Reassemble a workspace",
        description=(
            "Reassemble an existing run workspace into a final video: voice, "
            "subtitles, music, and final assembly. Use it after `repair_scene` "
            "fixed a shot and the repaired clip needs to be joined back into the "
            "timeline. Reads the storyboard order when video_files is omitted."
        ),
    )
    async def reassemble_workspace(
        workspace_dir: str,
        video_files: list[str] | None = None,
    ) -> dict[str, Any]:
        return await tools.reassemble_workspace(workspace_dir, video_files)

    @server.tool(
        name="inspect_workspace",
        title="Inspect a run workspace",
        description=(
            "Inspect an existing run directory and report the artifacts it contains: "
            "videos, images, storyboard, QA reports, release checkpoint, and any "
            "blockers. Read-only. Use it to find the output of a previous run."
        ),
    )
    async def inspect_workspace(workspace_dir: str) -> dict[str, Any]:
        return await tools.inspect_workspace(workspace_dir)

    @server.tool(
        name="read_editable_project",
        title="Read an editable project",
        description=(
            "Read the revision, timeline, relative asset paths, and available voices of an existing "
            "output workspace. Use before submitting any edit. Read-only and never calls a paid API."
        ),
    )
    async def read_editable_project(workspace_dir: str) -> dict[str, Any]:
        return await tools.read_editable_project(workspace_dir)

    @server.tool(
        name="preview_edit",
        title="Generate an edit preview",
        description=(
            "Generate a candidate shot image, video, voice, or voice-with-captions edit for a project "
            "revision. Use after reading the project and poll get_edit_job if a job ID is returned. "
            "AI image/video and some voice providers may charge per preview; local_composite (paste a "
            "transparent PNG) and video mode=local_kenburns (local push-in) are free and never call a "
            "paid provider. Both accept shot_id='*' with overlay_pool for a batch, quota-free swap."
        ),
    )
    async def preview_edit(
        workspace_dir: str, revision: str, request_id: str, edit: dict[str, Any],
    ) -> dict[str, Any]:
        return await tools.preview_edit(workspace_dir, revision, request_id, edit)

    @server.tool(
        name="get_edit_job",
        title="Check an edit preview job",
        description=(
            "Poll a preview job until it is ready or failed. Use the job ID returned by preview_edit "
            "to retrieve the candidate's preview ID and assets. Never calls a paid API."
        ),
    )
    async def get_edit_job(workspace_dir: str, job_id: str) -> dict[str, Any]:
        return await tools.get_edit_job(workspace_dir, job_id)

    @server.tool(
        name="render_edit_version",
        title="Render selected edit previews",
        description=(
            "Assemble selected ready previews and the remaining original shots into a new final video. "
            "Use after the user selects their candidates for the current revision. Runs locally with "
            "FFmpeg and never calls a paid API."
        ),
    )
    async def render_edit_version(
        workspace_dir: str, revision: str, request_id: str, preview_ids: list[str],
    ) -> dict[str, Any]:
        return await tools.render_edit_version(workspace_dir, revision, request_id, preview_ids)

    return server


def main(argv: list[str] | None = None) -> int:
    """Entry point for the stdio MCP server."""
    parser = argparse.ArgumentParser(
        description="Capsule Cinema MCP server (stdio transport)."
    )
    parser.add_argument(
        "--project-root",
        default=str(PROJECT_ROOT),
        help="Project root that holds capsules/, scripts/, and output/.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify the runtime can start the server, then exit.",
    )
    args = parser.parse_args(argv)

    root = Path(args.project_root).expanduser().resolve()
    if not (root / "scripts" / "capsule.py").is_file():
        print(
            f"error: no Capsule Cinema runtime at {root}",
            file=sys.stderr,
        )
        return 2

    load_env()

    try:
        server = build_server()
    except ModuleNotFoundError as exc:
        print(
            f"error: the MCP SDK is not installed ({exc}). "
            "Install it with: pip install mcp",
            file=sys.stderr,
        )
        return 3

    if args.check:
        print(f"Capsule Cinema MCP server ready at {root}", file=sys.stderr)
        return 0

    # The stdio transport owns stdout. Keep stdout clean and log to stderr.
    print(
        f"Capsule Cinema MCP server {SERVER_VERSION} starting on stdio "
        f"(root={root})",
        file=sys.stderr,
        flush=True,
    )
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
