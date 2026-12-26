"""Gateway-routed video tools for MiniMax Hailuo 2.3 and Seedance 2.0.

Both official adapters speak a private async task protocol (``/v2/video_generation``
for MiniMax, ``/contents/generations/tasks`` for Ark). A gateway that exposes the
OpenAI-style ``/v1/videos`` contract replaces both: the private payload is mapped
to ``{model, prompt, seconds, size, metadata}``, polled, and downloaded by
:mod:`local_channels.new_api_videos`.

Each class below is bound to one engine in ``lib/config/video_engines.yaml``
(``runtime_engine``) and named exactly as its ``lib/config/tool_registry.yaml``
key, because the runtime does ``getattr(module, class_name)()``.
"""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Any, Optional, Type

from pydantic import BaseModel, Field

from custom_tools.audio_generation.base_tool_compat import BaseTool
from custom_tools.video_generation.output_dir_utils import default_video_output_dir, resolve_video_output_dir
from src.video_engines import get_engine_spec, require_engine_spec

from . import new_api_videos as gw

DEFAULT_MODEL_ENV = "NEW_API_VIDEO_MODEL"
DEFAULT_OUTPUT_DIR = default_video_output_dir("gateway_video")


class GatewayVideoSchema(BaseModel):
    prompt: str = Field(..., description="Video prompt")
    output_dir: str = Field(DEFAULT_OUTPUT_DIR, description="Local output directory (must be under output/)")
    output_path: Optional[str] = Field(None, description="Exact local output path")
    generation_type: str = Field("text_to_video", description="text_to_video or image_to_video")
    image_path: Optional[str] = Field(None, description="First-frame image: URL, or a local file (inlined as data URI)")
    first_frame_path: Optional[str] = Field(None, description="Alias for image_path")
    aspect_ratio: str = Field("9:16", description="Requested aspect ratio")
    resolution: Optional[str] = Field(None, description="Resolution hint, e.g. 768p / 1080p")
    duration: Optional[int] = Field(8, description="Seconds; per-engine range comes from video_engines.yaml")
    prompt_optimizer: Optional[bool] = Field(None, description="Pass through to the provider when supported")
    poll_interval: int = Field(5, description="Task polling interval in seconds")
    max_wait: int = Field(900, description="Maximum task wait in seconds")
    resume_task_id: Optional[str] = Field(None, description="Resume polling an already-paid task instead of submitting")


def _resolution_hint(size_hint: Optional[str], fallback: Any) -> str:
    """The gateway matches ``size`` by substring (768 / 1080 …)."""
    text = str(size_hint or "").strip().lower()
    if not text:
        resolutions = list(fallback or [])
        text = str(resolutions[0]).lower() if resolutions else ""
    return text


def _seconds(value: Any, engine: str, default: Optional[int]) -> int:
    """Validate the duration against the engine catalog when the caller passes one."""
    if value in (None, ""):
        if default is None:
            raise ValueError(f"{engine}: duration is required")
        return int(default)
    spec = get_engine_spec(engine)
    return spec.validate_duration(value) if spec is not None else int(value)


class _GatewayVideoTool(BaseTool):
    """Shared submit/poll/download flow; subclasses bind a model and an engine."""

    engine_key: str = ""
    default_model: str = ""
    model_env: str = ""

    def _model(self) -> str:
        return (os.getenv(self.model_env or DEFAULT_MODEL_ENV) or "").strip() or self.default_model

    def _default_seconds(self) -> Optional[int]:
        spec = get_engine_spec(self.engine_key)
        value = spec.cap("default_duration") if spec is not None else None
        return int(value) if value is not None else None

    def _run(
        self,
        prompt: str,
        output_dir: str = DEFAULT_OUTPUT_DIR,
        output_path: Optional[str] = None,
        generation_type: str = "text_to_video",
        image_path: Optional[str] = None,
        first_frame_path: Optional[str] = None,
        aspect_ratio: str = "9:16",
        resolution: Optional[str] = None,
        duration: Optional[int] = None,
        prompt_optimizer: Optional[bool] = None,
        poll_interval: int = 5,
        max_wait: int = 900,
        resume_task_id: Optional[str] = None,
        **extra: Any,
    ) -> dict[str, Any]:
        engine = self.engine_key
        try:
            spec = require_engine_spec(engine)
        except ValueError as exc:
            return {"success": False, "engine": engine, "error": str(exc)}

        generation_type = str(generation_type or "text_to_video").strip().lower()
        supported = [name for name, enabled in (spec.features or {}).items() if enabled]
        if generation_type not in {"text_to_video", "image_to_video"}:
            return {
                "success": False,
                "engine": engine,
                "error": f"{engine} gateway route supports text_to_video and image_to_video only, not {generation_type}",
            }
        unsupported = sorted(name for name, value in extra.items() if value is not None)
        if unsupported:
            return {"success": False, "engine": engine, "error": f"{engine} gateway route ignores: {', '.join(unsupported)}"}

        frame = image_path or first_frame_path
        if generation_type == "text_to_video" and frame:
            return {"success": False, "engine": engine, "error": "text_to_video does not accept an input image"}
        if generation_type == "image_to_video" and not frame:
            return {"success": False, "engine": engine, "error": "image_to_video requires image_path or first_frame_path"}
        if generation_type == "image_to_video" and "image_to_video" not in supported:
            return {"success": False, "engine": engine, "error": f"{engine} does not support image_to_video"}

        model = self._model()
        try:
            seconds = _seconds(duration, engine, self._default_seconds())
        except (TypeError, ValueError) as exc:
            return {"success": False, "engine": engine, "error": f"{engine} duration error: {exc}"}

        metadata: dict[str, Any] = {}
        if prompt_optimizer is not None:
            metadata["prompt_optimizer"] = bool(prompt_optimizer)

        task_id = str(resume_task_id or "")
        destination = Path(output_path).expanduser() if output_path else None
        if destination is None:
            try:
                resolved_dir = resolve_video_output_dir(output_dir, None, DEFAULT_OUTPUT_DIR, ())
            except ValueError as exc:
                return {"success": False, "engine": engine, "error": str(exc)}
            destination = (
                Path(resolved_dir)
                / f"{engine.replace('.', '_')}_{int(time.time())}_{uuid.uuid4().hex[:8]}.mp4"
            )

        try:
            result = gw.generate_video(
                model=model,
                prompt=prompt,
                destination=destination,
                seconds=seconds,
                size=_resolution_hint(resolution, spec.cap("resolutions")),
                first_frame=frame,
                metadata=metadata or None,
                poll_interval=poll_interval,
                max_wait=max_wait,
                resume_task_id=task_id or None,
            )
        except gw.GatewayConfigError as exc:
            return {"success": False, "engine": engine, "model": model, "error": str(exc)}
        except gw.GatewayRequestError as exc:
            failure = {
                "success": False,
                "engine": engine,
                "model": model,
                "error": str(exc),
                "provider_error_code": exc.code or None,
                "task_id": exc.task_id or None,
                "resumable": bool(exc.resumable),
            }
            return failure
        except (ValueError, FileNotFoundError) as exc:
            return {"success": False, "engine": engine, "model": model, "error": f"{engine} validation error: {exc}"}
        except OSError as exc:
            return {"success": False, "engine": engine, "model": model, "error": f"{engine} download error: {exc.__class__.__name__}"}

        return {
            "success": True,
            "engine": engine,
            "provider": result.get("provider"),
            "model": result.get("model") or model,
            "task_id": result.get("task_id"),
            "output_path": result.get("output_path"),
            "generation_type": generation_type,
            "resolution": resolution or (spec.cap("resolutions") or [None])[0],
            "ratio": aspect_ratio,
            "duration": seconds,
            "usage": result.get("usage") or {},
        }


class NewApiMinimaxHailuo23VideoGeneratorTool(_GatewayVideoTool):
    """MiniMax Hailuo 2.3 through an OpenAI-compatible video gateway."""

    name: str = "MiniMax Hailuo 2.3 video generator (gateway)"
    description: str = "Generate Hailuo 2.3 videos through an OpenAI-compatible /v1/videos gateway and download them locally."
    args_schema: Type[BaseModel] = GatewayVideoSchema
    engine_key: str = "gateway-minimax-hailuo-2.3"
    default_model: str = "MiniMax-Hailuo-2.3"
    model_env: str = "NEW_API_MINIMAX_VIDEO_MODEL"


class NewApiSeedance20VideoGeneratorTool(_GatewayVideoTool):
    """Doubao Seedance 2.0 through an OpenAI-compatible video gateway."""

    name: str = "Seedance 2.0 video generator (gateway)"
    description: str = "Generate Seedance 2.0 videos through an OpenAI-compatible /v1/videos gateway and download them locally."
    args_schema: Type[BaseModel] = GatewayVideoSchema
    engine_key: str = "gateway-seedance2.0"
    default_model: str = "doubao-seedance-2-0-260128"
    model_env: str = "NEW_API_SEEDANCE_VIDEO_MODEL"


__all__ = [
    "GatewayVideoSchema",
    "NewApiMinimaxHailuo23VideoGeneratorTool",
    "NewApiSeedance20VideoGeneratorTool",
]
