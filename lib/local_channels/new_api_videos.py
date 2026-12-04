"""Async video tasks over an OpenAI-compatible gateway (``/v1/videos``).

Submit → poll → download, exactly as the gateway documents it:

* ``POST {base_url}/v1/videos`` with ``{model, prompt, seconds, size, metadata}``
* ``GET  {base_url}/v1/videos/{id}`` until ``status=completed``
* ``GET  {base_url}/v1/videos/{id}/content`` for the bytes

Provider quirks this module already handles:

* the first-frame image only takes effect inside ``metadata.first_frame_image``;
  a top-level ``images`` / ``image`` field is silently ignored upstream;
* some channels answer HTTP 200 while the body carries ``code`` / ``error``
  (quota exhausted, model price missing) — that is a failure, not a task id;
* the result URL expires quickly, so the bytes are downloaded immediately and
  only the local path is kept.

The endpoint and the token are read from the environment at call time:

* ``NEW_API_BASE``  — gateway root, e.g. ``https://gateway.example.com``
* ``NEW_API_TOKEN`` — gateway token (never logged, never stored here)
"""

from __future__ import annotations

import base64
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import requests

from custom_tools.video_generation.transient_http import retry_transient

BASE_URL_ENV = "NEW_API_BASE"
TOKEN_ENV = "NEW_API_TOKEN"

_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
_IMAGE_MAX_BYTES = 30 * 1024 * 1024
_TERMINAL_FAILURE_STATES = {"failed", "cancelled", "canceled", "expired", "rejected", "error"}
_SUCCESS_STATES = {"completed", "succeeded", "success"}
_URL_RE = re.compile(r"https?://\S+")


class GatewayConfigError(ValueError):
    """The gateway endpoint or token is missing."""


class GatewayRequestError(RuntimeError):
    """The gateway rejected or failed a task."""

    def __init__(self, message: str, *, code: str = "", task_id: str = "", resumable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.task_id = task_id
        self.resumable = resumable


def gateway_config() -> tuple[str, str]:
    """Return ``(base_url, token)`` from the environment, without trailing slash."""

    base_url = (os.getenv(BASE_URL_ENV) or "").strip().rstrip("/")
    token = (os.getenv(TOKEN_ENV) or "").strip()
    missing = [name for name, value in ((BASE_URL_ENV, base_url), (TOKEN_ENV, token)) if not value]
    if missing:
        raise GatewayConfigError("Missing required env var(s): " + ", ".join(missing))
    # Accept both "https://host" and "https://host/v1"; paths below always start with /v1/.
    if base_url.endswith("/v1"):
        base_url = base_url[: -len("/v1")]
    return base_url, token


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _redact(text: str) -> str:
    """Keep provider messages, drop signed/public URLs they may quote."""
    return _URL_RE.sub("[redacted-url]", str(text or ""))[:300]


def _json(response: requests.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _payload_error(payload: dict[str, Any]) -> tuple[str, str]:
    """Gateway business failures can ride on HTTP 200."""
    code = payload.get("code")
    error = payload.get("error")
    if isinstance(error, dict):
        message = str(error.get("message") or "")
        return str(error.get("code") or code or ""), _redact(message)
    if code not in (None, "", 0, "0"):
        return str(code), _redact(str(payload.get("message") or error or ""))
    return "", ""


def _response_error(response: requests.Response) -> tuple[str, str]:
    payload = _json(response)
    code, message = _payload_error(payload)
    if not message:
        message = _redact(response.text[:300])
    return code, message


def first_frame_url(value: str) -> str:
    """Pass through URLs; inline a local image as a data URI (the gateway uploads it)."""

    text = str(value or "").strip()
    if not text:
        return ""
    if text.startswith(("https://", "http://", "data:")):
        return text
    source = Path(text).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"first-frame image does not exist: {source}")
    if source.suffix.lower() not in _IMAGE_SUFFIXES:
        raise ValueError(f"unsupported first-frame format {source.suffix or '<none>'}")
    if source.stat().st_size > _IMAGE_MAX_BYTES:
        raise ValueError("first-frame image exceeds the provider 30 MB limit")
    mime = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
    encoded = base64.b64encode(source.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def build_payload(
    *,
    model: str,
    prompt: str,
    seconds: int | str = 6,
    size: str = "",
    first_frame: Optional[str] = None,
    last_frame: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Gateway request body. Frames go through ``metadata``, never top-level fields."""

    prompt = str(prompt or "").strip()
    if not prompt:
        raise ValueError("prompt must not be empty")
    model = str(model or "").strip()
    if not model:
        raise ValueError("model must not be empty")

    body: dict[str, Any] = {"model": model, "prompt": prompt}
    if str(seconds).strip():
        body["seconds"] = str(int(seconds))
    if str(size or "").strip():
        body["size"] = str(size).strip()

    extension = {key: value for key, value in (metadata or {}).items() if value is not None}
    if first_frame:
        extension["first_frame_image"] = first_frame_url(first_frame)
    if last_frame:
        extension["last_frame_image"] = first_frame_url(last_frame)
    if extension:
        body["metadata"] = extension
    return body


def submit_video(
    body: dict[str, Any],
    *,
    base_url: Optional[str] = None,
    token: Optional[str] = None,
    timeout: int = 60,
) -> str:
    """Submit one paid task and return its id. Never wrapped in a retry."""

    if base_url is None or token is None:
        base_url, token = gateway_config()
    response = requests.post(f"{base_url}/v1/videos", headers=_headers(token), json=body, timeout=timeout)
    payload = _json(response)
    if response.status_code >= 400:
        code, message = _response_error(response)
        raise GatewayRequestError(f"gateway submit failed: HTTP {response.status_code} {message}".strip(), code=code)
    code, message = _payload_error(payload)
    if code or message:
        raise GatewayRequestError(f"gateway submit failed: {message or 'unknown error'}", code=code)
    task_id = str(payload.get("id") or payload.get("task_id") or "")
    if not task_id:
        raise GatewayRequestError("gateway response did not contain a task id")
    return task_id


def query_video(
    task_id: str,
    *,
    base_url: Optional[str] = None,
    token: Optional[str] = None,
    timeout: int = 30,
) -> dict[str, Any]:
    """Read one task's state (retried through transient 5xx/429s)."""

    if base_url is None or token is None:
        base_url, token = gateway_config()
    response = retry_transient(
        lambda: requests.get(f"{base_url}/v1/videos/{task_id}", headers=_headers(token), timeout=timeout)
    )
    if response.status_code >= 400:
        code, message = _response_error(response)
        raise GatewayRequestError(
            f"gateway task query failed: HTTP {response.status_code} {message}".strip(),
            code=code,
            task_id=task_id,
            resumable=True,
        )
    return _json(response)


def download_content(
    task_id: str,
    destination: Path,
    *,
    base_url: Optional[str] = None,
    token: Optional[str] = None,
    timeout: int = 300,
) -> Path:
    """Download the finished video to ``destination`` (retried; never a paid step)."""

    if base_url is None or token is None:
        base_url, token = gateway_config()
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)

    def fetch() -> requests.Response:
        response = requests.get(
            f"{base_url}/v1/videos/{task_id}/content", headers=_headers(token), stream=True, timeout=timeout
        )
        response.raise_for_status()
        return response

    response = retry_transient(fetch)
    written = 0
    with destination.open("wb") as handle:
        for chunk in response.iter_content(chunk_size=1024 * 1024):
            if chunk:
                handle.write(chunk)
                written += len(chunk)
    if not written:
        raise GatewayRequestError("gateway returned empty video content", task_id=task_id)
    return destination


def task_error(task: dict[str, Any]) -> tuple[str, str]:
    error = task.get("error")
    if isinstance(error, dict):
        return str(error.get("code") or ""), _redact(str(error.get("message") or ""))
    return "", _redact(str(error or "")) if error else ""


def wait_for_video(
    task_id: str,
    *,
    base_url: Optional[str] = None,
    token: Optional[str] = None,
    poll_interval: int = 5,
    max_wait: int = 900,
    on_progress: Optional[Callable[[str, dict[str, Any]], None]] = None,
) -> dict[str, Any]:
    """Poll until the task finishes; return the final task body."""

    started = time.monotonic()
    while True:
        task = query_video(task_id, base_url=base_url, token=token)
        status = str(task.get("status") or "").strip().lower()
        if on_progress:
            on_progress(status, task)
        if status in _SUCCESS_STATES:
            return task
        if status in _TERMINAL_FAILURE_STATES:
            code, message = task_error(task)
            suffix = f" ({code})" if code else ""
            raise GatewayRequestError(
                f"gateway task ended with status {status}{suffix}: {message}".rstrip(": "),
                code=code,
                task_id=task_id,
            )
        if time.monotonic() - started >= max(1, int(max_wait)):
            raise GatewayRequestError(
                f"gateway task still {status or 'unknown'} after {max_wait}s",
                task_id=task_id,
                resumable=True,
            )
        time.sleep(max(1, int(poll_interval)))


def generate_video(
    *,
    model: str,
    prompt: str,
    destination: Path,
    seconds: int | str = 6,
    size: str = "",
    first_frame: Optional[str] = None,
    last_frame: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    poll_interval: int = 5,
    max_wait: int = 900,
    resume_task_id: Optional[str] = None,
    on_task_id: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """Run the whole submit → poll → download cycle and describe the result."""

    base_url, token = gateway_config()
    body = build_payload(
        model=model,
        prompt=prompt,
        seconds=seconds,
        size=size,
        first_frame=first_frame,
        last_frame=last_frame,
        metadata=metadata,
    )
    task_id = str(resume_task_id or "")
    if not task_id:
        task_id = submit_video(body, base_url=base_url, token=token)
        if on_task_id:
            on_task_id(task_id)
    task = wait_for_video(
        task_id, base_url=base_url, token=token, poll_interval=poll_interval, max_wait=max_wait
    )
    download_content(task_id, destination, base_url=base_url, token=token)
    metadata_response = task.get("metadata") if isinstance(task.get("metadata"), dict) else {}
    return {
        "success": True,
        "provider": "new_api_gateway",
        "model": task.get("model") or model,
        "task_id": task_id,
        "output_path": str(destination),
        "video_path": str(destination),
        "size": task.get("size") or metadata_response.get("size") or body.get("size"),
        "seconds": task.get("seconds") or task.get("duration") or body.get("seconds"),
        "usage": task.get("usage") if isinstance(task.get("usage"), dict) else {},
    }


def _unique(values: Optional[Sequence[str]]) -> list[str]:
    result: list[str] = []
    for value in values or []:
        if value and value not in result:
            result.append(value)
    return result


__all__ = [
    "BASE_URL_ENV",
    "TOKEN_ENV",
    "GatewayConfigError",
    "GatewayRequestError",
    "build_payload",
    "download_content",
    "first_frame_url",
    "gateway_config",
    "generate_video",
    "query_video",
    "submit_video",
    "task_error",
    "wait_for_video",
]
