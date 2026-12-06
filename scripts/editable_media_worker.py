#!/usr/bin/env python3
"""Run one editable-project provider operation outside the MCP stdio process."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

from src import editable_media as media
from src.editable_project import _under_workspace, _workspace


def main() -> None:
    try:
        request = json.load(sys.stdin)
        workspace = _workspace(request["workspace"])
        parameters = request["parameters"]
        operations = {"repaint": media.repaint, "replace_video": media.replace_video, "synthesize": media.synthesize}
        operation = operations[request["operation"]]
        for name in ("source", "reference", "image", "output"):
            if parameters.get(name) is not None:
                parameters[name] = _under_workspace(workspace, parameters[name])
        operation(**parameters)
        result = {"success": True}
    except Exception as exc:
        result = {
            "success": False, "error": str(exc) or type(exc).__name__,
            "provider_unavailable": isinstance(exc, media.ProviderUnavailable),
        }
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
