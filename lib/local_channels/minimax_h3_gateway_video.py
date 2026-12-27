"""H3-family video through a new-api gateway (V2 task protocol).

The gateway's V2 adapter is ``relay/channel/task/hailuov2``; it is NOT the V1
``/v1/videos`` submit/poll/download path used by :mod:`local_channels.new_api_videos`.
The gateway source is not in this repository, so the exact V2 relay endpoints
are configurable and documented as "待网关侧确认" — no V1 endpoint is assumed.

Two gateway contracts are non-negotiable and are implemented here:

* the upstream request is overwritten by ``metadata``, so ``model`` and
  ``prompt`` are repeated inside ``metadata`` or the upstream sees them empty;
* a first frame only works as ``metadata.first_frame_image``; top-level
  ``image`` / ``images`` fields are silently ignored.

Failures can hide inside HTTP 200 (body ``error`` / ``code``). Code ``2056``
means the upstream quota is exhausted; it is reported as 额度不足 and never
retried. A model the gateway has no H3 channel for is rejected before any paid
submission — no silent fallback and no pretend success.

Configuration (all optional except the token):

* ``NEW_API_BASE`` / ``NEW_API_TOKEN`` — gateway root and token (shared with V1).
* ``NEW_API_H3_SUBMIT_PATH`` — V2 submit path (default: ``/v2/video_generation``).
* ``NEW_API_H3_QUERY_PATH`` — V2 query path template; ``{task_id}`` is replaced
  (default: ``/v2/query/video_generation/{task_id}``).
* ``NEW_API_H3_ALLOWED_MODELS`` — comma-separated gateway-available H3 models.
  Empty by default: the gateway has no H3 channel yet, so every H3 model is
  rejected with a clear error until the operator lists the configured channel.
"""

from __future__ import annotations

import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Optional, Type

import requests
from pydantic import BaseModel, Field

from custom_tools.audio_generation.base_tool_compat import BaseTool
from custom_tools.video_generation.output_dir_utils import default_video_output_dir, resolve_video_output_dir
from custom_tools.video_generation.transient_http import retry_transient
from src.video_engines import get_engine_spec, require_engine_spec

from . import new_api_videos as gw

DEFAULT_SUBMIT_PATH = "/v2/video_generation"
DEFAULT_QUERY_PATH = "/v2/query/video_generation/{task_id}"
DEFAULT_OUTPUT_DIR = default_video_output_dir("gateway_minimax_h3")
_URL_RE = re.compile(r"https?://\S+")
_SUCCESS_STATES = {"succeeded", "success", "completed"}
_TERMINAL_FAILURE_STATES = {"failed", "cancelled", "canceled", "expired", "rejected", "error"}
_QUOTA_EXHAUSTED_CODE = "2056"

def h3_models() -> tuple[str, ...]:
    """H3 V2 model ids the engine catalog knows about.

    The engine catalog is the single source of truth: a model is supported
    once it has its own resolution tier entry there, so supporting another H3
    member is a catalog change, not a code change.
    """
    spec = get_engine_spec("gateway-minimax-h3")
    if spec is None:
        return ()
    models = spec.cap("models") or []
    if not models:
        # A local overlay may replace the catalog entry; fall back to the
        # per-model tables so the model list never depends on one field.
        models = list(spec.cap("model_resolutions") or {}) or list(
            spec.cap("model_durations") or {}
        )
    return tuple(str(model) for model in models)


class H3GatewayUnavailableError(RuntimeError):
    """The gateway has no usable channel for the requested H3 model."""

    def __init__(self, message: str, *, code: str = "", model: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.model = model


class MiniMaxH3GatewaySchema(BaseModel):
    prompt: str = Field(..., description="Required non-empty video prompt")
    model: Optional[str] = Field(None, description="H3 model; defaults to the engine's model")
    generation_type: str = Field("text_to_video", description="text_to_video, image_to_video, first_last_frame, or multimodal")
    output_dir: str = Field(DEFAULT_OUTPUT_DIR, description="Local output directory")
    output_path: Optional[str] = Field(None, description="Exact local output path")
    image_path: Optional[str] = Field(None, description="First-frame image: URL or local file (inlined as data URI)")
    first_frame_path: Optional[str] = Field(None, description="Alias for image_path")
    aspect_ratio: str = Field("9:16", description="Concrete ratio for text-to-video")
    resolution: Optional[str] = Field(None, description="Resolution; defaults to the model's highest tier")
    duration: Optional[int] = Field(None, description="Whole seconds; defaults to the engine's duration")
    prompt_expansion_mode: Optional[str] = Field(None, description="H3-Max only: disabled / balanced / quality")
    poll_interval: int = Field(8, description="Task polling interval in seconds")
    max_wait: int = Field(900, description="Maximum task wait in seconds")
    resume_task_id: Optional[str] = Field(None, description="Resume polling an already-paid task")


def _redact(text: str) -> str:
    return _URL_RE.sub("[redacted-url]", str(text or ""))[:300]


def _json(response: requests.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def gateway_models() -> frozenset[str]:
    """Models the operator has declared available on the gateway channel.

    The desktop injects this from the server-issued allow list, so it names
    the models the upstream gateway actually serves. An empty list means no
    H3 channel is configured, and every H3 submission is refused.
    """
    raw = os.getenv("NEW_API_H3_ALLOWED_MODELS", "")
    return frozenset(item.strip() for item in raw.split(",") if item.strip())


def gateway_paths() -> tuple[str, str]:
    submit = (os.getenv("NEW_API_H3_SUBMIT_PATH") or DEFAULT_SUBMIT_PATH).strip()
    query = (os.getenv("NEW_API_H3_QUERY_PATH") or DEFAULT_QUERY_PATH).strip()
    if not submit.startswith("/") or not query.startswith("/"):
        raise H3GatewayUnavailableError("H3 gateway paths must start with '/' (待网关侧确认)")
    return submit, query


def require_h3_gateway_model(model: str) -> str:
    """Reject H3 models the gateway has not been configured to serve."""

    key = str(model or "").strip()
    supported = h3_models()
    if key not in supported:
        raise H3GatewayUnavailableError(
            f"Model {key or '<empty>'} is not a MiniMax H3 V2 model; expected one of {', '.join(supported)}",
            model=key,
        )
    available = gateway_models()
    if key not in available:
        raise H3GatewayUnavailableError(
            f"Gateway has no H3 channel for {key}: NEW_API_H3_ALLOWED_MODELS does not list it. "
            "Configure the gateway hailuov2 channel first; no fallback will be attempted. "
            "(待网关侧确认)",
            model=key,
        )
    return key


def _body_error(payload: dict[str, Any]) -> tuple[str, str]:
    """Return (code, message) for a business failure hidden in an HTTP 200 body."""

    code = payload.get("code")
    code = "" if code in (None, 0, "0", "200", 200) else str(code)
    error = payload.get("error")
    if isinstance(error, dict):
        code = str(error.get("code") or code or "")
        message = _redact(error.get("message") or error.get("type") or "unknown error")
    elif isinstance(error, str) and error:
        message = _redact(error)
    elif code:
        message = _redact(payload.get("message") or "gateway error")
    else:
        message = ""
    base_resp = payload.get("base_resp")
    if isinstance(base_resp, dict):
        status = base_resp.get("status_code")
        if status not in (None, 0, "0"):
            code = code or str(status)
            message = message or _redact(base_resp.get("status_msg") or "unknown error")
    return code, message


def build_h3_gateway_payload(
    *,
    prompt: str,
    model: str,
    ratio: str,
    resolution: str,
    duration: int,
    first_frame: Optional[str] = None,
    generation_type: str = "text_to_video",
    prompt_expansion_mode: Optional[str] = None,
) -> dict[str, Any]:
    """Build the gateway body, repeating model/prompt inside ``metadata``.

    The whole ``metadata`` object overwrites the upstream request body in
    new-api, so top-level fields alone would arrive empty upstream.
    """

    text = str(prompt or "").strip()
    if not text:
        raise ValueError("prompt must not be empty")
    resolved_model = require_h3_gateway_model(model)
    normalized_ratio = str(ratio or "").strip().lower()
    if not normalized_ratio:
        raise ValueError("H3 gateway requires an explicit ratio")
    if generation_type == "text_to_video" and normalized_ratio == "adaptive":
        raise ValueError("text_to_video requires a concrete ratio, not adaptive")
    if resolved_model == "MiniMax-H3-Lite" and normalized_ratio == "adaptive":
        # H3-Lite does not support adaptive in multimodal reference scenarios.
        raise ValueError("MiniMax-H3-Lite does not support ratio=adaptive; specify a concrete ratio")

    metadata: dict[str, Any] = {
        # new-api overwrites the upstream request with metadata; repeat both.
        "model": resolved_model,
        "prompt": text,
        "resolution": resolution,
        "duration": int(duration),
        "ratio": normalized_ratio,
    }
    if first_frame:
        # First frame ONLY rides here; top-level image/images are ignored.
        metadata["first_frame_image"] = gw.first_frame_url(first_frame)
    if prompt_expansion_mode is not None:
        if resolved_model != "MiniMax-H3-Max":
            raise ValueError("prompt_expansion_mode is only supported by MiniMax-H3-Max")
        mode = str(prompt_expansion_mode).strip().lower()
        if mode not in {"disabled", "balanced", "quality"}:
            raise ValueError("prompt_expansion_mode must be disabled, balanced or quality")
        metadata["extra"] = {"prompt_expansion_mode": mode}

    # Top-level fields are kept for gateway routing/billing; metadata carries
    # the authoritative values sent upstream.
    return {
        "model": resolved_model,
        "prompt": text,
        "metadata": metadata,
    }


def submit_task(body: dict[str, Any], *, base_url: str, token: str, timeout: int = 60) -> str:
    """POST the V2 task; a paid call is never wrapped in a retry."""

    submit_path, _ = gateway_paths()
    response = requests.post(
        f"{base_url}{submit_path}", headers=gw._headers(token), json=body, timeout=timeout
    )
    payload = _json(response)
    if response.status_code >= 400:
        code, message = _body_error(payload) or _response_detail(response)
        raise gw.GatewayRequestError(
            f"H3 gateway submit failed: HTTP {response.status_code} {message}".strip(), code=code
        )
    code, message = _body_error(payload)
    if code or message:
        raise gw.GatewayRequestError(f"H3 gateway submit failed: {message or 'unknown error'}", code=code)
    task_id = str(payload.get("task_id") or "")
    if not task_id:
        raise gw.GatewayRequestError("H3 gateway response did not contain task_id")
    return task_id


def _response_detail(response: requests.Response) -> str:
    return _redact(response.text[:300])


def query_task(task_id: str, *, base_url: str, token: str, timeout: int = 30) -> dict[str, Any]:
    """GET the V2 task state (retries only transient transport failures)."""

    _, query_path = gateway_paths()
    url = f"{base_url}{query_path.replace('{task_id}', task_id)}"
    response = retry_transient(lambda: requests.get(url, headers=gw._headers(token), timeout=timeout))
    if response.status_code >= 400:
        payload = _json(response)
        code, message = _body_error(payload) or _response_detail(response)
        raise gw.GatewayRequestError(
            f"H3 gateway task query failed: HTTP {response.status_code} {message}".strip(),
            code=code,
            task_id=task_id,
            resumable=True,
        )
    payload = _json(response)
    code, message = _body_error(payload)
    if code or message:
        raise gw.GatewayRequestError(f"H3 gateway task query failed: {message}", code=code, task_id=task_id)
    task = payload.get("task")
    if isinstance(task, dict):
        code, message = _body_error(task)
        if code or message:
            raise gw.GatewayRequestError(f"H3 gateway task failed: {message}", code=code, task_id=task_id)
    return task if isinstance(task, dict) else payload


def _task_video_url(task: dict[str, Any]) -> str:
    content = task.get("content")
    url = content.get("url") if isinstance(content, dict) else ""
    return url if isinstance(url, str) and url.startswith(("https://", "http://")) else ""


def _download(url: str, destination: Path, *, timeout: int) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    response = retry_transient(lambda: requests.get(url, stream=True, timeout=timeout))
    response.raise_for_status()
    with destination.open("wb") as handle:
        for chunk in response.iter_content(chunk_size=1024 * 1024):
            if chunk:
                handle.write(chunk)


def generate_h3_video(
    *,
    prompt: str,
    destination: Path,
    model: str,
    ratio: str,
    resolution: str,
    duration: int,
    first_frame: Optional[str] = None,
    generation_type: str = "text_to_video",
    prompt_expansion_mode: Optional[str] = None,
    poll_interval: int = 8,
    max_wait: int = 900,
    resume_task_id: Optional[str] = None,
    on_task_id: Optional[Any] = None,
) -> dict[str, Any]:
    """Submit → poll → download over the gateway's V2 H3 task path."""

    base_url, token = gw.gateway_config()
    body = build_h3_gateway_payload(
        prompt=prompt,
        model=model,
        ratio=ratio,
        resolution=resolution,
        duration=duration,
        first_frame=first_frame,
        generation_type=generation_type,
        prompt_expansion_mode=prompt_expansion_mode,
    )
    task_id = str(resume_task_id or "")
    if not task_id:
        task_id = submit_task(body, base_url=base_url, token=token)
        if on_task_id:
            on_task_id(task_id)

    started = time.monotonic()
    task: dict[str, Any] = {}
    status = "queued"
    while time.monotonic() - started <= max(1, int(max_wait)):
        task = query_task(task_id, base_url=base_url, token=token)
        status = str(task.get("status") or "").strip().lower()
        if status in _SUCCESS_STATES:
            break
        if status in _TERMINAL_FAILURE_STATES:
            code, message = _body_error(task)
            suffix = f" ({code})" if code else ""
            raise gw.GatewayRequestError(
                f"H3 gateway task ended with status {status}{suffix}: {message}".rstrip(": "),
                code=code,
                task_id=task_id,
            )
        time.sleep(max(1, int(poll_interval)))

    if status not in _SUCCESS_STATES:
        raise gw.GatewayRequestError(
            f"H3 gateway task still {status or 'unknown'} after {max_wait}s",
            task_id=task_id,
            resumable=True,
        )
    video_url = _task_video_url(task)
    if not video_url:
        raise gw.GatewayRequestError("H3 gateway task returned no video URL", task_id=task_id)
    _download(video_url, Path(destination), timeout=300)
    return {"task_id": task_id, "task": task, "output_path": str(destination)}


class _H3GatewayTool(BaseTool):
    """Shared tool flow for H3 models routed through the new-api gateway."""

    engine_key: str = ""
    default_model: str = ""
    model_env: str = "NEW_API_H3_VIDEO_MODEL"
    args_schema: Type[BaseModel] = MiniMaxH3GatewaySchema

    def _model(self) -> str:
        return (os.getenv(self.model_env) or "").strip() or self.default_model

    def _default_resolution(self, model: str = "") -> str:
        """The tier to use when the caller did not ask for one.

        The engine-level ``resolutions`` list is the union over every model the
        engine key can serve, so its last entry (2K) is not a valid default for
        models without a 2K tier. The per-model table in the engine catalog is
        the only place that knows which tier a model owns.
        """
        spec = get_engine_spec(self.engine_key)
        if spec is None:
            return "768P"
        chosen = spec.default_resolution_for_model(model)
        return chosen or "768P"

    def _default_duration(self) -> int:
        spec = get_engine_spec(self.engine_key)
        value = spec.cap("default_duration") if spec is not None else None
        return int(value) if value is not None else 5

    def _run(
        self,
        prompt: str,
        output_dir: str = DEFAULT_OUTPUT_DIR,
        output_path: Optional[str] = None,
        model: Optional[str] = None,
        generation_type: str = "text_to_video",
        image_path: Optional[str] = None,
        first_frame_path: Optional[str] = None,
        aspect_ratio: str = "9:16",
        resolution: Optional[str] = None,
        duration: Optional[int] = None,
        prompt_expansion_mode: Optional[str] = None,
        poll_interval: int = 8,
        max_wait: int = 900,
        resume_task_id: Optional[str] = None,
        **extra: Any,
    ) -> dict[str, Any]:
        engine = self.engine_key
        try:
            spec = require_engine_spec(engine)
        except ValueError as exc:
            return {"success": False, "engine": engine, "error": str(exc)}

        unsupported = sorted(name for name, value in extra.items() if value is not None)
        if unsupported:
            return {"success": False, "engine": engine, "error": f"{engine} H3 gateway route ignores: {', '.join(unsupported)}"}

        generation_type = str(generation_type or "text_to_video").strip().lower()
        supported = [name for name, enabled in (spec.features or {}).items() if enabled]
        if generation_type not in {"text_to_video", "image_to_video", "first_last_frame", "multimodal"}:
            return {"success": False, "engine": engine, "error": f"Unsupported H3 generation_type: {generation_type}"}
        if generation_type not in supported:
            return {"success": False, "engine": engine, "error": f"{engine} does not support {generation_type}"}

        frame = image_path or first_frame_path
        if generation_type == "text_to_video" and frame:
            return {"success": False, "engine": engine, "error": "text_to_video does not accept an input image"}
        if generation_type in {"image_to_video", "first_last_frame"} and not frame:
            return {"success": False, "engine": engine, "error": f"{generation_type} requires a first-frame image"}

        selected_model = str(model or self._model()).strip()
        chosen_resolution = str(resolution or self._default_resolution(selected_model)).strip().upper()
        # Validate against the tiers this model owns, not the engine-wide union:
        # 2K belongs to MiniMax-H3 and no other H3 member accepts it.
        model_resolutions = {
            str(item).upper() for item in spec.resolutions_for_model(selected_model)
        }
        allowed_resolutions = model_resolutions or {
            str(item).upper() for item in (spec.cap("resolutions") or [])
        }
        if allowed_resolutions and chosen_resolution not in allowed_resolutions:
            return {
                "success": False,
                "engine": engine,
                "error": f"Unsupported {selected_model} resolution {chosen_resolution}; allowed: {', '.join(sorted(allowed_resolutions))}",
            }
        seconds = self._default_duration() if duration in (None, "") else duration
        try:
            low, high = spec.duration_range_for_model(selected_model)
            requested = float(seconds)
            if not requested.is_integer():
                raise ValueError("duration must use whole seconds")
            clamped = int(min(max(requested, low), high))
            seconds = spec.validate_duration(clamped, model=selected_model)
        except (TypeError, ValueError) as exc:
            return {"success": False, "engine": engine, "error": f"{engine} duration error: {exc}"}

        destination = Path(output_path).expanduser() if output_path else None
        if destination is None:
            try:
                resolved_dir = resolve_video_output_dir(output_dir, None, DEFAULT_OUTPUT_DIR, ())
            except ValueError as exc:
                return {"success": False, "engine": engine, "error": str(exc)}
            destination = Path(resolved_dir) / f"{engine.replace('.', '_')}_{int(time.time())}_{uuid.uuid4().hex[:8]}.mp4"

        try:
            result = generate_h3_video(
                prompt=prompt,
                destination=destination,
                model=selected_model,
                ratio=aspect_ratio,
                resolution=chosen_resolution,
                duration=seconds,
                first_frame=frame,
                generation_type=generation_type,
                prompt_expansion_mode=prompt_expansion_mode,
                poll_interval=poll_interval,
                max_wait=max_wait,
                resume_task_id=resume_task_id,
            )
        except H3GatewayUnavailableError as exc:
            return {"success": False, "engine": engine, "model": selected_model, "error": str(exc)}
        except gw.GatewayConfigError as exc:
            return {"success": False, "engine": engine, "model": selected_model, "error": str(exc)}
        except gw.GatewayRequestError as exc:
            code = exc.code
            quota = code == _QUOTA_EXHAUSTED_CODE
            return {
                "success": False,
                "engine": engine,
                "model": selected_model,
                "error": ("额度不足：上游配额已耗尽（code 2056）。" if quota else "") + str(exc),
                "provider_error_code": code or None,
                "task_id": exc.task_id or None,
                "resumable": bool(exc.resumable) and not quota,
                "quota_exhausted": quota,
            }
        except (ValueError, FileNotFoundError) as exc:
            return {"success": False, "engine": engine, "model": selected_model, "error": f"{engine} validation error: {exc}"}
        except (requests.RequestException, OSError) as exc:
            return {"success": False, "engine": engine, "model": selected_model, "error": f"{engine} download error: {exc.__class__.__name__}"}

        return {
            "success": True,
            "engine": engine,
            "provider": "new_api_gateway_h3",
            "model": result["task"].get("model") or selected_model,
            "task_id": result["task_id"],
            "output_path": result["output_path"],
            "generation_type": generation_type,
            "resolution": chosen_resolution,
            "ratio": aspect_ratio,
            "duration": seconds,
            "usage": result["task"].get("usage") if isinstance(result["task"].get("usage"), dict) else {},
        }


class NewApiMinimaxH3GatewayVideoGeneratorTool(_H3GatewayTool):
    """MiniMax H3 family through the gateway's V2 hailuov2 task path."""

    name: str = "MiniMax H3 video generator (V2 gateway)"
    description: str = "Generate MiniMax H3-family videos through a new-api V2 gateway; requires a configured hailuov2 channel."
    engine_key: str = "gateway-minimax-h3"
    default_model: str = "MiniMax-H3"


__all__ = [
    "DEFAULT_QUERY_PATH",
    "DEFAULT_SUBMIT_PATH",
    "H3GatewayUnavailableError",
    "MiniMaxH3GatewaySchema",
    "NewApiMinimaxH3GatewayVideoGeneratorTool",
    "build_h3_gateway_payload",
    "gateway_models",
    "gateway_paths",
    "generate_h3_video",
    "query_task",
    "require_h3_gateway_model",
    "submit_task",
]
