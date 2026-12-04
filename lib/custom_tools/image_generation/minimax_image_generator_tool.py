"""Official MiniMax image-generation adapter (image-01).

MiniMax exposes text-to-image on its native endpoint, which returns the
generated files under ``data.image_urls``. The same adapter also accepts an
OpenAI-shaped ``data[]`` response so it can sit behind an OpenAI-compatible
gateway without a second tool.
"""

from __future__ import annotations

import base64
import binascii
import io
import os
from pathlib import Path
from typing import Any, Optional, Type, Union

import requests
from PIL import Image
from pydantic import BaseModel, Field

from custom_tools.audio_generation.base_tool_compat import BaseTool


DEFAULT_MINIMAX_IMAGE_BASE_URL = "https://api.minimaxi.com"
DEFAULT_MINIMAX_IMAGE_MODEL = "image-01"
MINIMAX_IMAGE_RATIOS = {
    "1:1",
    "16:9",
    "4:3",
    "3:2",
    "2:3",
    "3:4",
    "4:1",
    "9:16",
    "21:9",
}
MINIMAX_IMAGE_REFERENCE_TYPES = {"character", "object"}


class MiniMaxImageSchema(BaseModel):
    prompt: str = Field(..., description="Image prompt")
    output_path: str = Field(..., description="Local output image path")
    aspect_ratio: str = Field("9:16", description="1:1, 16:9, 4:3, 3:2, 2:3, 3:4, 4:1, 9:16, or 21:9")
    ratio: Optional[str] = Field(None, description="MiniMax ratio alias; overrides aspect_ratio")
    response_format: str = Field("url", description="url or b64_json")
    n: int = Field(1, description="Number of images to generate")
    prompt_optimizer: bool = Field(True, description="Let MiniMax rewrite the prompt")
    reference_image_path: Optional[Union[str, list[str]]] = Field(
        None,
        description="Optional local reference image; sent as a character subject reference",
    )
    reference_image_paths: Optional[list[str]] = Field(
        None,
        description="Optional local reference images; only the first is used as the subject reference",
    )
    reference_type: str = Field("character", description="character or object")


def _reference_candidates(
    reference_image_path: Optional[Union[str, list[str]]],
    reference_image_paths: Optional[list[str]],
) -> list[str]:
    """Normalize the reference fields into a list of local paths.

    The scene generator hands over a single path for one reference image but a
    list when a scene carries several, so both shapes have to be accepted.
    """
    candidates: list[str] = []
    for value in (reference_image_path, reference_image_paths):
        if isinstance(value, str) and value.strip():
            candidates.append(value)
        elif isinstance(value, list):
            candidates.extend(item for item in value if isinstance(item, str) and item.strip())
    return candidates


def build_minimax_image_payload(
    *,
    prompt: str,
    model: str = DEFAULT_MINIMAX_IMAGE_MODEL,
    aspect_ratio: str = "9:16",
    response_format: str = "url",
    n: int = 1,
    prompt_optimizer: bool = True,
    subject_reference: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Build a MiniMax image_generation request."""

    if not prompt.strip():
        raise ValueError("prompt must not be empty")
    normalized_ratio = aspect_ratio.strip()
    if normalized_ratio not in MINIMAX_IMAGE_RATIOS:
        raise ValueError(f"Unsupported MiniMax image ratio: {aspect_ratio}")
    normalized_response = response_format.strip().lower()
    if normalized_response not in {"url", "b64_json"}:
        raise ValueError("response_format must be url or b64_json")
    if n < 1:
        raise ValueError("n must be at least 1")
    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "aspect_ratio": normalized_ratio,
        "response_format": normalized_response,
        "n": n,
        "prompt_optimizer": prompt_optimizer,
    }
    if subject_reference:
        payload["subject_reference"] = subject_reference
    return payload


def _encode_reference_image(path: str) -> str:
    data = Path(path).expanduser().read_bytes()
    return base64.b64encode(data).decode("ascii")


def _extract_image(payload: dict[str, Any]) -> tuple[bytes | None, str | None]:
    """Return image bytes or a download URL from either response shape."""

    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, dict):
        # Native MiniMax shape: {"image_urls": [...]} / {"image_base64": [...]}
        encoded = data.get("image_base64")
        if isinstance(encoded, list):
            for item in encoded:
                if isinstance(item, str) and item:
                    try:
                        return base64.b64decode(item, validate=True), None
                    except (binascii.Error, ValueError):
                        continue
        urls = data.get("image_urls")
        if isinstance(urls, list):
            for item in urls:
                if isinstance(item, str) and item.startswith(("https://", "http://")):
                    return None, item
        return None, None

    if isinstance(data, list):
        # OpenAI-compatible shape: {"data": [{"url": ..., "b64_json": ...}]}
        for record in data:
            if not isinstance(record, dict):
                continue
            encoded = record.get("b64_json") or record.get("base64")
            if isinstance(encoded, str) and encoded:
                try:
                    return base64.b64decode(encoded, validate=True), None
                except (binascii.Error, ValueError):
                    continue
            url = record.get("url") or record.get("image_url")
            if isinstance(url, str) and url.startswith(("https://", "http://")):
                return None, url
    return None, None


def _gateway_enabled() -> bool:
    """Whether image traffic should use an OpenAI-compatible gateway route."""
    return os.getenv("MINIMAX_IMAGE_USE_GATEWAY", "").strip().lower() in {"1", "true", "yes", "on"}


def _gateway_image_url(base_url: str) -> str:
    """Build the gateway image endpoint without doubling a trailing /v1."""
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[: -len("/v1")]
    return f"{root}/v1/images/generations"


def _gateway_error(payload: Any) -> str:
    """new-api answers HTTP 200 with an upstream refusal in ``error``.

    Upstream rejects n>9 this way while still billing the requested n, so a
    status-code-only check would report a phantom success.
    """
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    if not error:
        return ""
    if isinstance(error, str):
        return error
    if isinstance(error, dict):
        message = error.get("message") or "unknown error"
        code = error.get("code")
        return f"{message} (code {code})" if code else str(message)
    return str(error)


def _gateway_success_count(payload: Any) -> Optional[int]:
    if not isinstance(payload, dict):
        return None
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict):
        return None
    raw = metadata.get("success_count")
    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _base_resp_error(payload: Any) -> str:
    """MiniMax reports failures inside base_resp even on HTTP 200."""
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


def _image_dimensions(content: bytes) -> tuple[int | None, int | None]:
    try:
        with Image.open(io.BytesIO(content)) as image:
            return image.size
    except (OSError, ValueError):
        return None, None


class MiniMaxImageGeneratorTool(BaseTool):
    name: str = "MiniMax image-01 generator"
    description: str = "Generate one image with the official MiniMax API and save it locally."
    args_schema: Type[BaseModel] = MiniMaxImageSchema

    def _run(
        self,
        prompt: str,
        output_path: str,
        aspect_ratio: str = "9:16",
        ratio: Optional[str] = None,
        response_format: str = "url",
        n: int = 1,
        prompt_optimizer: bool = True,
        reference_image_path: Optional[Union[str, list[str]]] = None,
        reference_image_paths: Optional[list[str]] = None,
        reference_type: str = "character",
        **_: Any,
    ) -> dict[str, Any]:
        api_key = os.getenv("MINIMAX_API_KEY")
        if not api_key:
            return {"success": False, "error": "Missing required env var: MINIMAX_API_KEY"}

        normalized_reference_type = reference_type.strip().lower()
        if normalized_reference_type not in MINIMAX_IMAGE_REFERENCE_TYPES:
            return {
                "success": False,
                "error": f"Unsupported MiniMax reference type: {reference_type}",
            }

        model = os.getenv("MINIMAX_IMAGE_MODEL") or DEFAULT_MINIMAX_IMAGE_MODEL
        # Deliberately no MINIMAX_BASE_URL fallback: that variable is the TTS tool's
        # gateway switch (see minimax_tts_tool._synthesize). Reading it here sent
        # image requests to /v1/image_generation on a new-api gateway that only
        # serves /v1/images/generations, so setting it for TTS silently broke images.
        base_url = (os.getenv("MINIMAX_IMAGE_BASE_URL") or DEFAULT_MINIMAX_IMAGE_BASE_URL).rstrip("/")
        timeout = max(1, int(os.getenv("MINIMAX_IMAGE_TIMEOUT_SECONDS", "300")))
        resolved_ratio = ratio or aspect_ratio

        references = _reference_candidates(reference_image_path, reference_image_paths)
        subject_reference: Optional[list[dict[str, Any]]] = None
        ignored_references = max(0, len(references) - 1)
        if references:
            try:
                encoded = _encode_reference_image(references[0])
            except OSError as exc:
                return {
                    "success": False,
                    "error": f"MiniMax reference image could not be read: {exc.__class__.__name__}",
                }
            subject_reference = [{"type": normalized_reference_type, "image": [encoded]}]

        try:
            payload = build_minimax_image_payload(
                prompt=prompt,
                model=model,
                aspect_ratio=resolved_ratio,
                response_format=response_format,
                n=n,
                prompt_optimizer=prompt_optimizer,
                subject_reference=subject_reference,
            )
            use_gateway = _gateway_enabled()
            endpoint = _gateway_image_url(base_url) if use_gateway else f"{base_url}/v1/image_generation"
            response = requests.post(
                endpoint,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=payload,
                timeout=timeout,
            )
            if response.status_code >= 400:
                return {
                    "success": False,
                    "error": f"MiniMax image request failed: HTTP {response.status_code}",
                }

            result = response.json()
            if use_gateway:
                # A gateway reports upstream refusals inside an HTTP 200 body.
                provider_error = _gateway_error(result)
            else:
                provider_error = _base_resp_error(result)
            if provider_error:
                return {"success": False, "error": f"MiniMax image request failed: {provider_error}"}

            image_bytes, image_url = _extract_image(result)
            if image_bytes is None and image_url:
                download = requests.get(image_url, timeout=timeout)
                download.raise_for_status()
                image_bytes = download.content
            if not image_bytes:
                return {"success": False, "error": "MiniMax response did not contain an image"}

            destination = Path(output_path).expanduser()
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(image_bytes)
            width, height = _image_dimensions(image_bytes)
            generated = _gateway_success_count(result) if use_gateway else None
            if use_gateway and generated is not None and generated < n:
                # The gateway bills the requested n; only success_count really exists.
                return {
                    "success": False,
                    "error": (
                        "MiniMax gateway returned fewer images than requested: "
                        f"{generated}/{n} generated (billed for {n})"
                    ),
                }
            return {
                "success": True,
                "provider": "minimax_gateway" if use_gateway else "minimax_official",
                "model": result.get("model") or model,
                "output_path": str(destination),
                "requested_ratio": resolved_ratio,
                "actual_width": width,
                "actual_height": height,
                "ignored_reference_images": ignored_references,
            }
        except ValueError as exc:
            return {"success": False, "error": f"MiniMax image validation error: {exc}"}
        except (requests.RequestException, OSError) as exc:
            return {"success": False, "error": f"MiniMax image error: {exc.__class__.__name__}"}


__all__ = [
    "MiniMaxImageGeneratorTool",
    "MiniMaxImageSchema",
    "build_minimax_image_payload",
]
