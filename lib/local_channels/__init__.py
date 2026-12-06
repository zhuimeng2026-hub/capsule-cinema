"""OpenAI-compatible video gateway adapters (new-api style ``/v1/videos``).

The public catalog ships official providers only. Accounts that route video
through an OpenAI-compatible gateway (submit → poll → download) keep the adapter
here: a thin protocol layer plus one ``BaseTool`` subclass per gateway model.

Nothing in this package talks to a network host on import; the endpoint and
token are read from the environment when a tool actually runs.
"""

from __future__ import annotations

__all__ = ["new_api_videos", "minimax_gateway_video", "minimax_h3_gateway_video"]
