"""MCP server package for Capsule Cinema.

Exposes the local Capsule Cinema studio to external agents over the Model
Context Protocol. The server is a thin adapter: business logic stays in
``src.capsules`` and the existing ``scripts/`` wrappers, so MCP, the JSON
CLI, and the OpenClaw skill all share one implementation.
"""

from __future__ import annotations

__all__ = ["main"]


def main() -> int:
    """Run the MCP server on stdio."""
    from .server import main as _main

    return _main()
