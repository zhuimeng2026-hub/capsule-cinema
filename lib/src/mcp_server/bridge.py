"""Shared helpers for the Capsule Cinema MCP server.

This module holds the plumbing that both the tool layer and the server
bootstrap need: locating the project root, loading the dotenv, invoking the
existing Python wrappers, and turning their mixed stdout into structured
data.

The rules it follows come from the runtime contracts:

* stdout carries the JSON payload; progress and logs go to stderr, so the
  MCP stdio channel never gets polluted by a log line.
* Long-running work must not block the event loop, so subprocess calls run
  in a worker thread.
* Every failure is reported as data, never as a raised exception with a
  traceback, because a raising tool is awkward for an agent to recover from.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[3]
LIB_DIR = PROJECT_ROOT / "lib"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
CAPSULES_DIR = PROJECT_ROOT / "capsules"

if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def load_env() -> None:
    """Load the repository dotenv so provider checks see the real config."""
    from env_loader import load_video_agent_env

    load_video_agent_env(PROJECT_ROOT)


def resolve_capsule_root() -> Path:
    """Return the directory that holds the active capsule packages."""
    override = os.environ.get("CAPSULE_CINEMA_CAPSULE_ROOT")
    if override:
        return Path(override).expanduser()
    return CAPSULES_DIR


def python_bin() -> str:
    """Return the interpreter used for child processes.

    ``PYTHON_BIN`` wins, then the project virtualenv, then whatever the
    server itself runs under.
    """
    override = os.environ.get("PYTHON_BIN")
    if override and Path(override).exists():
        return override
    venv_python = PROJECT_ROOT / ".venv" / (
        "Scripts" if os.name == "nt" else "bin"
    ) / ("python.exe" if os.name == "nt" else "python")
    if venv_python.exists():
        return str(venv_python)
    return sys.executable


@dataclass
class CommandResult:
    """Outcome of a wrapper invocation."""

    ok: bool
    returncode: int
    stdout: str
    stderr: str
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


def extract_json_objects(text: str) -> list[Any]:
    """Return every complete JSON value embedded in ``text``.

    The wrappers print progress lines before the final JSON document, so a
    plain ``json.loads`` on the whole stream fails. This scanner walks the
    text and decodes each balanced ``{...}`` or ``[...]`` block.
    """
    decoder = json.JSONDecoder()
    results: list[Any] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char not in "{[":
            index += 1
            continue
        try:
            value, end = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            index += 1
            continue
        results.append(value)
        index = end
    return results


def last_json_object(text: str) -> dict[str, Any] | None:
    """Return the last JSON object found in ``text``, if any."""
    for value in reversed(extract_json_objects(text)):
        if isinstance(value, dict):
            return value
    return None


def run_command(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    timeout: int = 3600,
    env_overrides: dict[str, str] | None = None,
    stdin_text: str | None = None,
) -> CommandResult:
    """Run a wrapper script synchronously and capture its output."""
    import subprocess

    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    if env_overrides:
        env.update(env_overrides)

    try:
        completed = subprocess.run(
            [python_bin(), *args],
            cwd=str(cwd or PROJECT_ROOT),
            env=env,
            **({"input": stdin_text} if stdin_text is not None else {"stdin": subprocess.DEVNULL}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return CommandResult(
            ok=False,
            returncode=-1,
            stdout="",
            stderr="",
            error=f"Command timed out after {timeout}s.",
        )
    except OSError as exc:
        return CommandResult(
            ok=False,
            returncode=-1,
            stdout="",
            stderr="",
            error=f"Command could not start: {exc}",
        )

    payload = last_json_object(completed.stdout)
    data = payload if isinstance(payload, dict) else {}
    return CommandResult(
        ok=completed.returncode == 0,
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
        data=data,
        error=None if completed.returncode == 0 else f"Command exited with code {completed.returncode}.",
    )


async def run_command_async(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    timeout: int = 3600,
    env_overrides: dict[str, str] | None = None,
) -> CommandResult:
    """Run a wrapper script without blocking the MCP event loop."""
    return await asyncio.to_thread(
        run_command,
        args,
        cwd=cwd,
        timeout=timeout,
        env_overrides=env_overrides,
    )


_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


def validate_name(name: str, label: str = "name") -> str:
    """Reject names that could escape the project directory.

    Capsule names become directory paths, so a traversal attempt must fail
    before it reaches the filesystem.
    """
    candidate = (name or "").strip()
    if not candidate:
        raise ValueError(f"{label} must not be empty.")
    if not _SAFE_NAME.match(candidate) or candidate in {".", ".."}:
        raise ValueError(
            f"{label} must only contain letters, digits, dot, dash, or underscore."
        )
    return candidate


def resolve_output_dir(output_dir: str | None, *, default_name: str) -> Path:
    """Resolve an output directory, keeping every run under ``output/``.

    Deliverables must stay inside the project's ``output/`` tree, so an
    absolute path elsewhere is rejected instead of silently honoured.
    """
    output_root = (PROJECT_ROOT / "output").resolve()
    if output_dir:
        candidate = Path(output_dir).expanduser()
        if not candidate.is_absolute():
            candidate = (PROJECT_ROOT / candidate).resolve()
        else:
            candidate = candidate.resolve()
    else:
        candidate = (output_root / default_name).resolve()

    try:
        candidate.relative_to(output_root)
    except ValueError as exc:
        raise ValueError(
            f"output_dir must stay under {output_root}."
        ) from exc
    return candidate
