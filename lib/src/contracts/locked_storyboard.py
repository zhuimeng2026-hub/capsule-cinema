"""Shared preflight rules for a server-locked storyboard JSON file.

Both the general video flow (which loads the locked storyboard) and the MCP
tools (which reject a bad path before a paid run starts) use this one set of
rules, so the two can never drift apart.
"""
from __future__ import annotations

from pathlib import Path

MAX_LOCKED_STORYBOARD_BYTES = 5 * 1024 * 1024


def validate_locked_storyboard_path(storyboard_path: str | Path) -> Path:
    """Resolve and validate a locked-storyboard path, or raise ValueError.

    The checks match what the flow needs to read the file: it must exist, be a
    JSON file, and stay within the size limit. Returns the resolved path so
    callers can pass an absolute path downstream.
    """
    path = Path(storyboard_path).expanduser()
    try:
        path = path.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ValueError(f"locked storyboard does not exist: {path}") from exc
    if not path.is_file() or path.suffix.lower() != ".json":
        raise ValueError("locked storyboard_path must point to a JSON file")
    if path.stat().st_size > MAX_LOCKED_STORYBOARD_BYTES:
        raise ValueError("locked storyboard exceeds the 5 MiB limit")
    return path
