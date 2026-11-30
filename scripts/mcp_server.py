#!/usr/bin/env python3
"""Launch the Capsule Cinema MCP server.

This is the command an MCP client should run. It keeps the import path setup
in one place so the client config only needs a single script path.

Usage:

    python scripts/mcp_server.py            # serve on stdio
    python scripts/mcp_server.py --check    # verify the runtime, then exit
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
for import_root in (PROJECT_ROOT / "lib", PROJECT_ROOT / "scripts"):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))

from src.mcp_server.server import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
