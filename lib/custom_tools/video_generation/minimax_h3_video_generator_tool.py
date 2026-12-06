"""Official MiniMax H3 (Hailuo-03) V2 video-generation adapter."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Callable, Any, Optional, Sequence, Type

import requests
from pydantic import BaseModel, Field

from custom_tools.audio_generation.base_tool_compat import BaseTool
from .transient_http import retry_transient
from .output_dir_utils import default_video_output_dir, resolve_video_output_dir


DEFAULT_MINIMAX_VIDEO_BASE_URL = "https://api.minimaxi.com"
DEFAULT_MINIMAX_H3_MODEL = "MiniMax-H3"
# Hailuo 2.3 and the older T2V/I2V models are served by the V1 task API;
# MiniMax-H3 is served by the V2 task API.
MINIMAX_V1_VIDEO_MODELS = {
    "MiniMax-Hailuo-2.3",
    "MiniMax-Hailuo-02",
    "T2V-01",
    "T2V-01-Director",
    "I2V-01",
    "I2V-01-Director",
}
MINIMAX_V1_RESOLUTIONS = {"768P", "1080P"}
MINIMAX_V1_DURATIONS = {6, 10}

# Each H3-family model has its own resolution tiers and duration window.
# MiniMax-H3 keeps its original 2K/4-15s behaviour; the newer members are
# cheaper, lower-resolution routes and H3-Max starts at 5 seconds.
MINIMAX_H3_MODEL_SPECS: dict[str, dict[str, Any]] = {
    "MiniMax-H3": {"resolutions": ("768P", "2K"), "duration_range": (4, 15)},
    "MiniMax-H3-Highspeed": {"resolutions": ("480P", "768P"), "duration_range": (4, 15)},
    "MiniMax-H3-Lite": {"resolutions": ("480P", "768P"), "duration_range": (4, 15)},
    "MiniMax-H3-Max": {"resolutions": ("480P", "768P"), "duration_range": (5, 15)},
}


def minimax_api_version(model: str) -> str:
    """Return the MiniMax task API that serves this model."""
    return "v1" if str(model or "").strip() in MINIMAX_V1_VIDEO_MODELS else "v2"


def build_minimax_v1_payload(
    *,
    prompt: str,
    model: str = "MiniMax-Hailuo-2.3",
    duration: int | str = 6,
    resolution: str = "768P",
    prompt_optimizer: bool = False,
) -> dict[str, Any]:
    """Build a MiniMax V1 video_generation request (Hailuo 2.3 and friends)."""

    if not prompt.strip():
        raise ValueError("prompt must not be empty")
    if model not in MINIMAX_V1_VIDEO_MODELS:
        raise ValueError(f"Unsupported MiniMax V1 model: {model}")
    normalized_resolution = str(resolution).strip().upper()
    if normalized_resolution not in MINIMAX_V1_RESOLUTIONS:
        raise ValueError(f"Unsupported MiniMax V1 resolution: {resolution}")
    try:
        normalized_duration = int(duration)
    except (TypeError, ValueError) as exc:
        raise ValueError("MiniMax V1 duration must be a whole number of seconds") from exc
    if normalized_duration not in MINIMAX_V1_DURATIONS:
        raise ValueError(f"MiniMax V1 duration must be one of {sorted(MINIMAX_V1_DURATIONS)}")
    return {
        "model": model,
        "prompt": prompt,
        "duration": normalized_duration,
        "resolution": normalized_resolution,
        "prompt_optimizer": prompt_optimizer,
    }


def _base_resp_error(payload: Any) -> str:
    """MiniMax reports business failures in base_resp even on HTTP 200."""
    if not isinstance(payload, dict):
        return ""
    base_resp = payload.get("base_resp")
    if not isinstance(base_resp, dict):
        return ""
    code = base_resp.get("status_code")
    message = base_resp.get("status_msg")
    if code in (None, 0, "0"):
        return ""
    return f"{message or 'unknown error'} (status {code})"
DEFAULT_OUTPUT_DIR = default_video_output_dir("minimax_h3")
MINIMAX_H3_RATIOS = {"adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"}
# Kept as the default resolution of MiniMax-H3; other members use the table.
MINIMAX_H3_RESOLUTION = "2K"
_MEDIA_LIMITS = {"image": 30 * 1024 * 1024, "video": 50 * 1024 * 1024, "audio": 15 * 1024 * 1024}
_MEDIA_SUFFIXES = {
    "image": {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"},
    "video": {".mp4", ".mov"},
    "audio": {".wav", ".mp3"},
}
_TERMINAL_FAILURE_STATES = {"failed", "cancelled", "canceled", "expired"}


class MiniMaxH3VideoSchema(BaseModel):
    prompt: str = Field(..., description="Required non-empty video prompt, maximum 7000 characters")
    generation_type: str = Field(
        "text_to_video",
        description="text_to_video, image_to_video, first_last_frame, or multimodal",
    )
    output_dir: str = Field(DEFAULT_OUTPUT_DIR, description="Local output directory")
    output_path: Optional[str] = Field(None, description="Exact local output path")
    image_path: Optional[str] = Field(None, description="First-frame image for image_to_video")
    image_paths: Optional[list[str]] = Field(None, description="Reference images for multimodal generation; maximum 9")
    first_frame_path: Optional[str] = Field(None, description="First-frame image")
    last_frame_path: Optional[str] = Field(None, description="Last-frame image")
    start_image_path: Optional[str] = Field(None, description="Compatibility alias for first_frame_path")
    end_image_path: Optional[str] = Field(None, description="Compatibility alias for last_frame_path")
    images: Optional[list[str]] = Field(None, description="Compatibility image list")
    video_paths: Optional[list[str]] = Field(None, description="Reference videos; maximum 3")
    audio_paths: Optional[list[str]] = Field(None, description="Reference audio clips; maximum 3")
    aspect_ratio: str = Field("9:16", description="Concrete ratio for text video; adaptive is supported elsewhere")
    ratio: Optional[str] = Field(None, description="Official ratio alias; overrides aspect_ratio")
    resolution: Optional[str] = Field(None, description="Resolution; defaults to the highest tier of the selected model")
    duration: int = Field(5, description="Whole seconds; H3-Max requires 5 to 15")
    callback_url: Optional[str] = Field(None, description="Optional task-status callback URL")
    aigc_watermark: bool = Field(False, description="Add the provider AIGC watermark")
    poll_interval: int = Field(8, description="Task polling interval in seconds")
    max_wait: int = Field(1200, description="Maximum task wait in seconds")


def _unique(values: Optional[Sequence[str]]) -> list[str]:
    result: list[str] = []
    for value in values or []:
        if value and value not in result:
            result.append(value)
    return result


def _media_url(value: str, kind: str) -> str:
    if value.startswith(("https://", "http://", "mm_file://", "data:")):
        return value

    source = Path(value).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"Reference media does not exist: {source}")
    suffix = source.suffix.lower()
    if suffix not in _MEDIA_SUFFIXES[kind]:
        supported = ", ".join(sorted(_MEDIA_SUFFIXES[kind]))
        raise ValueError(f"Unsupported MiniMax H3 {kind} format {suffix or '<none>'}; supported: {supported}")
    size = source.stat().st_size
    if size > _MEDIA_LIMITS[kind]:
        raise ValueError(f"MiniMax H3 {kind} input exceeds the provider file-size limit")
    if kind == "video" and suffix != ".mp4":
        raise ValueError("Local MOV input must use a public URL or mm_file:// reference; video data URIs support MP4 only")

    mime = mimetypes.guess_type(source.name)[0]
    if not mime:
        mime = {
            ".heic": "image/heic",
            ".heif": "image/heif",
            ".wav": "audio/wav",
            ".mp3": "audio/mp3",
            ".mp4": "video/mp4",
        }.get(suffix, "application/octet-stream")
    encoded = base64.b64encode(source.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def minimax_h3_spec(model: str) -> dict[str, Any]:
    """Return the resolution tiers and duration window of an H3-family model."""

    key = str(model or "").strip()
    spec = MINIMAX_H3_MODEL_SPECS.get(key)
    if spec is None:
        raise ValueError(
            f"Unsupported MiniMax H3 V2 model: {model}; "
            f"expected one of {', '.join(sorted(MINIMAX_H3_MODEL_SPECS))}"
        )
    return spec


def default_minimax_h3_resolution(model: str) -> str:
    """Highest resolution tier of the model; MiniMax-H3 stays at 2K."""

    return str(minimax_h3_spec(model)["resolutions"][-1])


def _duration_seconds(value: int | float | str, duration_range: tuple[int, int] = (4, 15)) -> int:
    text = str(value).strip().lower()
    if text.endswith("s"):
        text = text[:-1]
    numeric = float(text)
    if not numeric.is_integer():
        raise ValueError("MiniMax H3 duration must use whole seconds")
    result = int(numeric)
    low, high = duration_range
    if not low <= result <= high:
        raise ValueError(f"MiniMax H3 duration must be an integer from {low} to {high}")
    return result


def build_minimax_h3_content(
    *,
    prompt: str,
    generation_type: str = "text_to_video",
    image_path: Optional[str] = None,
    image_paths: Optional[Sequence[str]] = None,
    first_frame_path: Optional[str] = None,
    last_frame_path: Optional[str] = None,
    video_paths: Optional[Sequence[str]] = None,
    audio_paths: Optional[Sequence[str]] = None,
) -> list[dict[str, Any]]:
    """Build the documented H3 content array and enforce mode exclusivity."""

    prompt = str(prompt or "").strip()
    if not prompt:
        raise ValueError("MiniMax H3 prompt must not be empty")
    if len(prompt) > 7000:
        raise ValueError("MiniMax H3 prompt must not exceed 7000 characters")

    supported_types = {"text_to_video", "image_to_video", "first_last_frame", "multimodal"}
    if generation_type not in supported_types:
        raise ValueError(f"Unsupported generation_type: {generation_type}")

    reference_images = _unique(image_paths)
    reference_videos = _unique(video_paths)
    reference_audios = _unique(audio_paths)
    first_frame = first_frame_path or image_path

    if len(reference_images) > 9:
        raise ValueError("MiniMax H3 supports at most 9 reference images")
    if len(reference_videos) > 3:
        raise ValueError("MiniMax H3 supports at most 3 reference videos")
    if len(reference_audios) > 3:
        raise ValueError("MiniMax H3 supports at most 3 reference audio clips")

    frame_inputs = bool(first_frame or last_frame_path)
    reference_inputs = bool(reference_images or reference_videos or reference_audios)
    if frame_inputs and reference_inputs:
        raise ValueError("MiniMax H3 frame inputs and multimodal reference inputs cannot be mixed")
    if generation_type == "text_to_video" and (frame_inputs or reference_inputs):
        raise ValueError("text_to_video does not accept media inputs")
    if generation_type == "image_to_video" and not first_frame:
        raise ValueError("image_to_video requires image_path or first_frame_path")
    if generation_type == "image_to_video" and last_frame_path:
        raise ValueError("Use first_last_frame when a last frame is supplied")
    if generation_type == "first_last_frame" and not (first_frame and last_frame_path):
        raise ValueError("first_last_frame requires both first and last frame images")
    if generation_type == "multimodal" and not (reference_images or reference_videos):
        raise ValueError("multimodal requires at least one reference image or video")
    if generation_type != "multimodal" and reference_inputs:
        raise ValueError("Reference media requires generation_type=multimodal")

    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    if first_frame:
        content.append(
            {"type": "image_url", "image_url": {"url": _media_url(first_frame, "image")}, "role": "first_frame"}
        )
    if last_frame_path:
        content.append(
            {"type": "image_url", "image_url": {"url": _media_url(last_frame_path, "image")}, "role": "last_frame"}
        )
    content.extend(
        {"type": "image_url", "image_url": {"url": _media_url(value, "image")}, "role": "reference_image"}
        for value in reference_images
    )
    content.extend(
        {"type": "video_url", "video_url": {"url": _media_url(value, "video")}, "role": "reference_video"}
        for value in reference_videos
    )
    content.extend(
        {"type": "audio_url", "audio_url": {"url": _media_url(value, "audio")}, "role": "reference_audio"}
        for value in reference_audios
    )
    return content


def build_minimax_h3_payload(
    *,
    prompt: str,
    model: str = DEFAULT_MINIMAX_H3_MODEL,
    generation_type: str = "text_to_video",
    image_path: Optional[str] = None,
    image_paths: Optional[Sequence[str]] = None,
    first_frame_path: Optional[str] = None,
    last_frame_path: Optional[str] = None,
    video_paths: Optional[Sequence[str]] = None,
    audio_paths: Optional[Sequence[str]] = None,
    ratio: str = "9:16",
    resolution: Optional[str] = None,
    duration: int | str = 5,
    callback_url: Optional[str] = None,
    aigc_watermark: bool = False,
) -> dict[str, Any]:
    spec = minimax_h3_spec(model)
    if model == DEFAULT_MINIMAX_H3_MODEL:
        # Regression: shipped MiniMax-H3 behaviour stays 2K-only.
        allowed_resolutions = ("2K",)
    else:
        allowed_resolutions = tuple(str(item).upper() for item in spec["resolutions"])
    normalized_resolution = str(resolution or default_minimax_h3_resolution(model)).strip().upper()
    if normalized_resolution not in allowed_resolutions:
        raise ValueError(
            f"Unsupported {model} resolution: {resolution}; allowed: {', '.join(allowed_resolutions)}"
        )

    normalized_ratio = str(ratio or "").strip().lower()
    if normalized_ratio not in MINIMAX_H3_RATIOS:
        raise ValueError(f"Unsupported MiniMax H3 ratio: {ratio}")
    if generation_type == "text_to_video" and normalized_ratio == "adaptive":
        raise ValueError("MiniMax H3 text_to_video requires a concrete ratio, not adaptive")
    if generation_type in {"image_to_video", "first_last_frame"}:
        normalized_ratio = "adaptive"
    if callback_url and not callback_url.startswith(("https://", "http://")):
        raise ValueError("callback_url must be an HTTP(S) URL")

    payload: dict[str, Any] = {
        "model": model,
        "content": build_minimax_h3_content(
            prompt=prompt,
            generation_type=generation_type,
            image_path=image_path,
            image_paths=image_paths,
            first_frame_path=first_frame_path,
            last_frame_path=last_frame_path,
            video_paths=video_paths,
            audio_paths=audio_paths,
        ),
        "resolution": normalized_resolution,
        "duration": _duration_seconds(duration, spec["duration_range"]),
        "ratio": normalized_ratio,
        "aigc_watermark": bool(aigc_watermark),
    }
    if callback_url:
        payload["callback_url"] = callback_url
    if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 64 * 1024 * 1024:
        raise ValueError("MiniMax H3 request body exceeds the 64 MB provider limit; use public URLs or mm_file://")
    return payload


def _task_from_response(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    task = payload.get("task")
    return task if isinstance(task, dict) else payload


def _task_video_url(task: dict[str, Any]) -> str:
    content = task.get("content")
    value = content.get("url") if isinstance(content, dict) else ""
    return value if isinstance(value, str) and value.startswith(("https://", "http://")) else ""


def _v1_file_download_url(
    task: dict[str, Any], base_url: str, api_key: str, timeout: int
) -> str:
    """Resolve a V1 task's file_id into a download URL."""
    file_id = str(task.get("file_id") or "").strip()
    if not file_id:
        return ""
    response = requests.get(
        f"{base_url}/v1/files/retrieve",
        headers={"Authorization": f"Bearer {api_key}"},
        params={"file_id": file_id},
        timeout=timeout,
    )
    if response.status_code >= 400:
        return ""
    payload = response.json()
    file_record = payload.get("file") if isinstance(payload, dict) else None
    url = file_record.get("download_url") if isinstance(file_record, dict) else ""
    return url if isinstance(url, str) and url.startswith(("https://", "http://")) else ""


def _error_detail(response: requests.Response) -> tuple[str, str]:
    try:
        payload = response.json()
    except ValueError:
        return "", ""
    if not isinstance(payload, dict):
        return "", ""
    error = payload.get("error")
    if not isinstance(error, dict):
        return "", ""
    message = str(error.get("message") or "")
    # Provider messages should not leak signed/public input URLs into local logs.
    message = re.sub(r"https?://\S+", "[redacted-url]", message)[:300]
    code_match = re.search(r"\((\d+)\)\s*$", message)
    code = code_match.group(1) if code_match else str(error.get("code") or "")
    return code, message


def _task_error(task: dict[str, Any]) -> tuple[str, str]:
    error = task.get("error")
    if not isinstance(error, dict):
        return "", ""
    return str(error.get("code") or ""), str(error.get("message") or "")[:300]


def _download(url: str, destination: Path, *, timeout: int) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    response = requests.get(url, stream=True, timeout=timeout)
    response.raise_for_status()
    with destination.open("wb") as handle:
        for chunk in response.iter_content(chunk_size=1024 * 1024):
            if chunk:
                handle.write(chunk)


class MiniMaxH3VideoGeneratorTool(BaseTool):
    name: str = "MiniMax H3 2K video generator"
    description: str = "Generate official MiniMax H3 V2 2K videos and download expiring results locally."
    args_schema: Type[BaseModel] = MiniMaxH3VideoSchema
    default_model: str = DEFAULT_MINIMAX_H3_MODEL

    def _model(self) -> str:
        """The model this tool submits; the env var overrides the class default."""
        return os.getenv("MINIMAX_VIDEO_MODEL") or self.default_model

    def preflight(self, params: dict[str, Any]) -> dict[str, Any]:
        """What this tool would send for a job, without sending it."""
        model = self._model()
        if minimax_api_version(model) == "v1":
            payload = build_minimax_v1_payload(
                prompt=params.get("prompt") or "",
                model=model,
                duration=params.get("duration") or 6,
                resolution=params.get("resolution") or "768P",
            )
            return {"resolution": payload.get("resolution"), "duration": payload.get("duration")}
        payload = build_minimax_h3_payload(
            prompt=params.get("prompt") or "",
            model=model,
            generation_type=params.get("generation_type") or "text_to_video",
            image_path=params.get("image_path"),
            image_paths=params.get("image_paths"),
            first_frame_path=params.get("first_frame_path") or params.get("start_image_path"),
            last_frame_path=params.get("last_frame_path") or params.get("end_image_path"),
            video_paths=params.get("video_paths"),
            audio_paths=params.get("audio_paths"),
            ratio=params.get("aspect_ratio") or "9:16",
            resolution=params.get("resolution") or default_minimax_h3_resolution(model),
            duration=params.get("duration") or 5,
        )
        return {"resolution": payload.get("resolution")}

    def _run(
        self,
        prompt: str,
        generation_type: str = "text_to_video",
        output_dir: str = DEFAULT_OUTPUT_DIR,
        output_path: Optional[str] = None,
        image_path: Optional[str] = None,
        image_paths: Optional[list[str]] = None,
        first_frame_path: Optional[str] = None,
        last_frame_path: Optional[str] = None,
        start_image_path: Optional[str] = None,
        end_image_path: Optional[str] = None,
        images: Optional[list[str]] = None,
        video_paths: Optional[list[str]] = None,
        audio_paths: Optional[list[str]] = None,
        aspect_ratio: str = "9:16",
        ratio: Optional[str] = None,
        resolution: Optional[str] = None,
        duration: int | str = 5,
        callback_url: Optional[str] = None,
        aigc_watermark: bool = False,
        poll_interval: int = 8,
        max_wait: int = 1200,
        resume_task_id: Optional[str] = None,
        on_task_id: Optional[Callable[[str], None]] = None,
        **extra: Any,
    ) -> dict[str, Any]:
        api_key = os.getenv("MINIMAX_API_KEY")
        if not api_key:
            return {"success": False, "error": "Missing required env var: MINIMAX_API_KEY"}
        if extra:
            unsupported = sorted(name for name, value in extra.items() if value is not None)
            if unsupported:
                return {"success": False, "error": "MiniMax video does not support: " + ", ".join(unsupported)}

        model = self._model()
        base_url = (os.getenv("MINIMAX_VIDEO_BASE_URL") or DEFAULT_MINIMAX_VIDEO_BASE_URL).rstrip("/")
        task_id = str(resume_task_id or "")
        stage = "query" if task_id else "submit"
        try:
            legacy_images = _unique(images)
            resolved_image_paths = _unique(image_paths)
            if generation_type == "first_last_frame":
                first_frame_path = first_frame_path or start_image_path or (legacy_images[0] if legacy_images else None)
                last_frame_path = last_frame_path or end_image_path or (legacy_images[1] if len(legacy_images) > 1 else None)
                resolved_image_paths = _unique(resolved_image_paths + legacy_images[2:])
            elif generation_type == "image_to_video":
                image_path = image_path or first_frame_path or start_image_path or (legacy_images[0] if legacy_images else None)
                resolved_image_paths = _unique(resolved_image_paths + legacy_images[1:])
            else:
                resolved_image_paths = _unique(resolved_image_paths + legacy_images)

            api_version = minimax_api_version(model)
            if api_version == "v1":
                payload = build_minimax_v1_payload(
                    prompt=prompt,
                    model=model,
                    duration=duration if str(duration).strip() in {str(value) for value in MINIMAX_V1_DURATIONS} else 6,
                    resolution=resolution if str(resolution).upper() in MINIMAX_V1_RESOLUTIONS else "768P",
                )
            else:
                payload = build_minimax_h3_payload(
                    prompt=prompt,
                    model=model,
                    generation_type=generation_type,
                    image_path=image_path,
                    image_paths=resolved_image_paths,
                    first_frame_path=first_frame_path,
                    last_frame_path=last_frame_path,
                    video_paths=video_paths,
                    audio_paths=audio_paths,
                    ratio=ratio or aspect_ratio,
                    resolution=resolution or default_minimax_h3_resolution(model),
                    duration=duration,
                    callback_url=callback_url,
                    aigc_watermark=aigc_watermark,
                )
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            timeout = max(1, int(os.getenv("MINIMAX_VIDEO_TIMEOUT_SECONDS", "300")))
            if not task_id:
                created = requests.post(
                    f"{base_url}/{api_version}/video_generation",
                    headers=headers,
                    json=payload,
                    timeout=timeout,
                )
                if created.status_code >= 400:
                    error_code, message = _error_detail(created)
                    suffix = f" ({error_code})" if error_code else ""
                    return {
                        "success": False,
                        "error": f"MiniMax video request failed: HTTP {created.status_code}{suffix}",
                        "provider_error_code": error_code or None,
                        "provider_error_message": message or None,
                    }
                created_payload = created.json()
                provider_error = _base_resp_error(created_payload)
                if provider_error:
                    return {
                        "success": False,
                        "error": f"MiniMax video request failed: {provider_error}",
                        "provider_error_message": provider_error,
                    }
                task_id = str(created_payload.get("task_id") or "") if isinstance(created_payload, dict) else ""
                if not task_id:
                    return {"success": False, "error": "MiniMax response did not contain task_id"}
                if on_task_id:
                    on_task_id(task_id)
                stage = "query"

            started = time.monotonic()
            task: dict[str, Any] = {}
            status = "queued"
            video_url = ""
            while time.monotonic() - started <= max(1, int(max_wait)):
                if api_version == "v1":
                    queried = retry_transient(lambda: requests.get(
                        f"{base_url}/v1/query/video_generation",
                        headers={"Authorization": f"Bearer {api_key}"},
                        params={"task_id": task_id},
                        timeout=timeout,
                    ))
                else:
                    queried = retry_transient(lambda: requests.get(
                        f"{base_url}/v2/query/video_generation/{task_id}",
                        headers={"Authorization": f"Bearer {api_key}"},
                        timeout=timeout,
                    ))
                if queried.status_code >= 400:
                    error_code, message = _error_detail(queried)
                    suffix = f" ({error_code})" if error_code else ""
                    return {
                        "success": False,
                        "error": f"MiniMax task query failed: HTTP {queried.status_code}{suffix}",
                        "provider_error_code": error_code or None,
                        "provider_error_message": message or None,
                        "task_id": task_id,
                    }
                task = _task_from_response(queried.json())
                status = str(task.get("status") or "").lower()
                if api_version == "v1":
                    # V1 reports "Success"/"Fail"; the file lives behind file_id.
                    video_url = _v1_file_download_url(task, base_url, api_key, timeout)
                    succeeded = status in {"success", "succeeded"}
                    failed = status in {"fail", "failed"}
                else:
                    video_url = _task_video_url(task)
                    succeeded = status == "succeeded"
                    failed = status in _TERMINAL_FAILURE_STATES
                if failed:
                    error_code, message = _task_error(task)
                    suffix = f" ({error_code})" if error_code else ""
                    return {
                        "success": False,
                        "error": f"MiniMax task ended with status {status}{suffix}",
                        "provider_error_code": error_code or None,
                        "provider_error_message": message or None,
                        "task_id": task_id,
                    }
                if succeeded:
                    break
                time.sleep(max(1, int(poll_interval)))
            if status not in {"success", "succeeded"} or not video_url:
                return {
                    "success": False,
                    "error": f"MiniMax task timed out or returned no video (status={status or 'unknown'})",
                    "task_id": task_id,
                    "resumable": status not in {"success", "succeeded"},
                }

            resolved_dir = resolve_video_output_dir(output_dir, output_path, DEFAULT_OUTPUT_DIR, ())
            destination = (
                Path(output_path).expanduser()
                if output_path
                else Path(resolved_dir) / f"minimax_h3_{task_id}.mp4"
            )
            stage = "download"
            retry_transient(lambda: _download(video_url, destination, timeout=timeout))
            usage = task.get("usage") if isinstance(task.get("usage"), dict) else {}
            return {
                "success": True,
                "provider": "minimax_official",
                "model": task.get("model") or model,
                "task_id": task_id,
                "output_path": str(destination),
                "generation_type": generation_type,
                "resolution": task.get("resolution") or payload.get("resolution"),
                "ratio": task.get("ratio") or payload.get("ratio"),
                "duration": task.get("duration") if task.get("duration") is not None else payload.get("duration"),
                "usage": usage,
            }
        except ValueError as exc:
            return {
                "success": False,
                "error": f"MiniMax H3 video validation error: {exc}",
                **({"stage": stage, "task_id": task_id, "resumable": True} if task_id else {}),
            }
        except (requests.RequestException, OSError) as exc:
            return {
                "success": False,
                "error": f"MiniMax H3 video error at {stage}: {exc.__class__.__name__}",
                "stage": stage,
                "task_id": task_id or None,
                "resumable": bool(task_id),
            }


class MiniMaxH3MaxVideoGeneratorTool(MiniMaxH3VideoGeneratorTool):
    """MiniMax H3-Max: fastest and cheapest H3 route (480P/768P, 5-15s)."""

    name: str = "MiniMax H3-Max video generator"
    description: str = "Generate MiniMax H3-Max V2 videos for low-cost previews and batch trials."
    default_model: str = "MiniMax-H3-Max"


class MiniMaxH3LiteVideoGeneratorTool(MiniMaxH3VideoGeneratorTool):
    """MiniMax H3-Lite: lowest-cost H3 route for creative exploration."""

    name: str = "MiniMax H3-Lite video generator"
    description: str = "Generate MiniMax H3-Lite V2 videos for low-cost creative exploration."
    default_model: str = "MiniMax-H3-Lite"


class MiniMaxH3HighspeedVideoGeneratorTool(MiniMaxH3VideoGeneratorTool):
    """MiniMax H3-Highspeed: balances quality and generation speed."""

    name: str = "MiniMax H3-Highspeed video generator"
    description: str = "Generate MiniMax H3-Highspeed V2 videos balancing quality and speed."
    default_model: str = "MiniMax-H3-Highspeed"


class MiniMaxHailuo23VideoGeneratorTool(MiniMaxH3VideoGeneratorTool):
    """Hailuo 2.3 on the official MiniMax V1 task API.

    V1 differs from H3's V2 in more than the URL: it only generates from text,
    only accepts 6 or 10 second durations, caps resolution at 1080P, and
    returns the finished file behind a file_id instead of a direct URL.
    """

    name: str = "MiniMax Hailuo 2.3 video generator"
    description: str = (
        "Generate official MiniMax Hailuo 2.3 (V1) videos and download expiring results locally."
    )
    default_model: str = "MiniMax-Hailuo-2.3"

    def _run(
        self,
        prompt: str,
        generation_type: str = "text_to_video",
        **kwargs: Any,
    ) -> dict[str, Any]:
        if generation_type != "text_to_video":
            return {
                "success": False,
                "error": "MiniMax Hailuo 2.3 supports text_to_video only",
            }
        for field_name in ("image_path", "first_frame_path", "last_frame_path", "video_paths", "audio_paths"):
            value = kwargs.get(field_name)
            if value:
                return {
                    "success": False,
                    "error": f"MiniMax Hailuo 2.3 does not support references: {field_name}",
                }
        kwargs.pop("image_path", None)
        kwargs.pop("first_frame_path", None)
        kwargs.pop("last_frame_path", None)
        kwargs.pop("start_image_path", None)
        kwargs.pop("end_image_path", None)
        kwargs.pop("images", None)
        kwargs.pop("image_paths", None)
        kwargs.pop("video_paths", None)
        kwargs.pop("audio_paths", None)
        kwargs.pop("callback_url", None)
        return super()._run(prompt=prompt, generation_type="text_to_video", **kwargs)


__all__ = [
    "MINIMAX_H3_MODEL_SPECS",
    "MiniMaxH3VideoGeneratorTool",
    "MiniMaxH3VideoSchema",
    "MiniMaxH3MaxVideoGeneratorTool",
    "MiniMaxH3LiteVideoGeneratorTool",
    "MiniMaxH3HighspeedVideoGeneratorTool",
    "MiniMaxHailuo23VideoGeneratorTool",
    "build_minimax_h3_content",
    "build_minimax_h3_payload",
    "build_minimax_v1_payload",
    "default_minimax_h3_resolution",
    "minimax_api_version",
    "minimax_h3_spec",
]
