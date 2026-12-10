"""Media operations for editable workspace previews and exports."""

from __future__ import annotations

import json
import math
from importlib.util import find_spec
import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

from build_edit_plan import LOCAL_MEDIA_FORMATS, probe_duration

from src.config_registry import load_registry


class ProviderUnavailable(RuntimeError):
    pass


@lru_cache(maxsize=1)
def _windows_voices() -> tuple[dict, ...]:
    from custom_tools.audio_generation.windows_system_tts import installed_voices

    try:
        return tuple(installed_voices())
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return ()


def voices() -> list[dict]:
    available = {}
    if os.name == "nt":
        for voice in _windows_voices():
            if voice["language"] in {"zh", "en"}:
                key = f"windows/{voice['name']}"
                available[key] = {"id": key, "label": voice["name"], "language": voice["language"]}
    if shutil.which("say") or find_spec("edge_tts"):
        available["local_system/zh_female_default"] = {
            "id": "local_system/zh_female_default", "label": "System Mandarin", "language": "zh",
        }
    for key, record in load_registry("voice_catalog.yaml", "voices").items():
        language = record.get("provides", {}).get("enums", {}).get("lang", "").split("-")[0]
        if (
            record.get("provider") in {"minimax", "doubao"}
            and language in {"en", "zh"}
            and all(os.getenv(name, "").strip() for name in record.get("requires_env", []))
        ):
            available[key] = {"id": key, "label": record.get("display_name") or key.split("/", 1)[1], "language": language}
    return list(available.values())


def synthesize(text: str, voice_id: str, output: Path) -> None:
    provider, voice = voice_id.split("/", 1)
    if provider == "windows":
        from custom_tools.audio_generation.windows_system_tts import synthesize as windows_synthesize

        try:
            windows_synthesize(text, voice, output)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            raise ProviderUnavailable(str(exc)) from exc
    else:
        from custom_tools.audio_generation.tts_tool import UniversalTTSTool

        result = UniversalTTSTool()._run(
            text, output_path=str(output), provider=provider, voice_type=voice,
            allow_provider_fallback=False, allow_local_fallback=False,
        )
        _check_provider_result(result, output)
    if not (probe_duration(output, local_only=True) > 0):
        raise ProviderUnavailable("The speech provider did not produce playable audio")


def _check_provider_result(result: dict, output: Path) -> None:
    if not result.get("success") or not output.is_file() or not output.stat().st_size:
        raise ProviderUnavailable(str(result.get("error") or "The provider did not produce media"))


def region_box(rect: dict, width: int, height: int) -> tuple[int, int, int, int]:
    left = min(width - 1, round(rect["x"] * width))
    top = min(height - 1, round(rect["y"] * height))
    right = max(left + 1, round((rect["x"] + rect["width"]) * width))
    bottom = max(top + 1, round((rect["y"] + rect["height"]) * height))
    return left, top, min(width, right), min(height, bottom)


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _truthy(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def image_provider() -> str:
    """Resolve the image backend for editable previews.

    Default stays backward compatible: an ARK key selects Seedream; the new-api
    route is selected explicitly or when only gateway credentials are present.
    """
    configured = _env("CAPSULE_IMAGE_PROVIDER")
    if configured:
        if configured not in {"newapi", "ark"}:
            raise ValueError("CAPSULE_IMAGE_PROVIDER must be newapi or ark")
        return configured
    if _env("ARK_API_KEY"):
        return "ark"
    if _env("MINIMAX_API_KEY") and _env("MINIMAX_IMAGE_BASE_URL") and _truthy(_env("MINIMAX_IMAGE_USE_GATEWAY")):
        return "newapi"
    return "ark"


def require_image_provider() -> None:
    if image_provider() == "newapi":
        missing = [name for name in ("MINIMAX_API_KEY", "MINIMAX_IMAGE_BASE_URL") if not _env(name)]
        if missing:
            raise ProviderUnavailable("new-api image editing requires " + ", ".join(missing))
        if not _truthy(_env("MINIMAX_IMAGE_USE_GATEWAY")):
            raise ProviderUnavailable("new-api image editing requires MINIMAX_IMAGE_USE_GATEWAY=1")
    elif not _env("ARK_API_KEY"):
        raise ProviderUnavailable("Seedream image editing requires ARK_API_KEY.")


def video_provider() -> str:
    """Resolve the video backend for editable previews."""
    configured = _env("CAPSULE_VIDEO_PROVIDER")
    if configured:
        if configured not in {"gateway", "ark"}:
            raise ValueError("CAPSULE_VIDEO_PROVIDER must be gateway or ark")
        return configured
    if _env("ARK_API_KEY"):
        return "ark"
    if _env("NEW_API_BASE") and _env("NEW_API_TOKEN"):
        return "gateway"
    return "ark"


def require_video_provider() -> None:
    if video_provider() == "gateway":
        missing = [name for name in ("NEW_API_BASE", "NEW_API_TOKEN") if not _env(name)]
        if missing:
            raise ProviderUnavailable("new-api video editing requires " + ", ".join(missing))
    elif not _env("ARK_API_KEY"):
        raise ProviderUnavailable("Seedance video editing requires ARK_API_KEY.")


def repaint(source: Path, reference: Path | None, edit: dict, output: Path, request_id: str) -> None:
    from PIL import Image, ImageOps

    with Image.open(source) as image:
        original = ImageOps.exif_transpose(image).convert("RGB")
    box = region_box(edit["rect"], *original.size)
    width, height = box[2] - box[0], box[3] - box[1]
    crop = output.with_name("region.png")
    original.crop(box).save(crop)
    generated = output.with_name("generated-region.jpg")
    ratios = {"1:1": 1, "16:9": 16 / 9, "9:16": 9 / 16, "4:3": 4 / 3, "3:4": 3 / 4, "21:9": 21 / 9}
    ratio = min(ratios, key=lambda key: abs(math.log((width / height) / ratios[key])))
    if reference:
        with Image.open(reference) as reference_image:
            reference_image.verify()

    if image_provider() == "newapi":
        from custom_tools.image_generation.minimax_image_generator_tool import MiniMaxImageGeneratorTool

        result = MiniMaxImageGeneratorTool()._run(
            prompt=(
                "Generate only the replacement region described below. "
                "Use the reference image as the subject to place in this region. "
                f"{edit['prompt']}"
            ),
            output_path=str(generated),
            aspect_ratio=ratio,
            reference_image_path=str(reference or crop),
            reference_type=_env("CAPSULE_IMAGE_REFERENCE_TYPE", "object"),
        )
    else:
        from custom_tools.image_generation.volcengine_image_generator_tool import VolcengineImageGeneratorTool

        result = VolcengineImageGeneratorTool()._run(
            prompt=f"Edit the first reference image as requested. Return only the edited crop. {edit['prompt']}",
            output_path=str(generated), aspect_ratio=ratio, output_format="jpeg",
            reference_image_path=str(crop),
            reference_image_paths=[str(reference)] if reference else None,
            request_id=request_id,
        )
    _check_provider_result(result, generated)
    with Image.open(generated) as image:
        original.paste(ImageOps.fit(image.convert("RGB"), (width, height)), box[:2])
    original.save(output)


def local_composite(source: Path, overlay: Path, edit: dict, output: Path) -> None:
    """Alpha-composite a transparent PNG onto a shot frame. Local only, no provider.

    ``edit["placement"]`` uses normalized coordinates: ``height`` is the fraction
    of the frame height the subject occupies, ``x`` is the horizontal center, and
    ``y`` is the bottom edge of the subject. ``erase_rect`` optionally removes the
    original subject first with FFmpeg delogo (best on simple/flat backgrounds).
    """
    from PIL import Image, ImageOps

    with Image.open(source) as image:
        base = ImageOps.exif_transpose(image).convert("RGB")
    if rect := edit.get("erase_rect"):
        left, top, right, bottom = region_box(rect, base.width, base.height)
        left, top = max(2, left - left % 2), max(2, top - top % 2)
        right = min(base.width - 2, right + right % 2)
        bottom = min(base.height - 2, bottom + bottom % 2)
        if right - left < 2 or bottom - top < 2:
            raise ValueError("erase_rect is too small or too close to the frame edge for FFmpeg")
        masked = output.with_name("erase-source.png")
        erased = output.with_name("erased.png")
        base.save(masked)
        ffmpeg(
            output.parent, "-i", masked.name,
            "-vf", f"delogo=x={left}:y={top}:w={right-left}:h={bottom-top}",
            "-frames:v", "1", erased.name,
        )
        with Image.open(erased) as image:
            base = ImageOps.exif_transpose(image).convert("RGB")

    with Image.open(overlay) as image:
        foreground = ImageOps.exif_transpose(image).convert("RGBA")
    bbox = foreground.getchannel("A").getbbox()
    if not bbox:
        raise ValueError("The overlay image has no visible pixels; a transparent PNG is required")
    placement = edit.get("placement") or {}
    try:
        height_ratio = float(placement.get("height", 0.55))
        center_x = float(placement.get("x", 0.5))
        bottom_ratio = float(placement.get("y", 0.92))
    except (TypeError, ValueError) as exc:
        raise ValueError("placement values must be numbers") from exc
    if not 0.05 <= height_ratio <= 2 or not 0 <= center_x <= 1 or not 0 < bottom_ratio <= 1.2:
        raise ValueError("placement must have height in [0.05,2], x in [0,1], y in (0,1.2]")

    foreground = foreground.crop(bbox)
    target_h = max(1, int(base.height * height_ratio))
    width = max(1, int(foreground.width * target_h / foreground.height))
    foreground = foreground.resize((width, target_h), Image.LANCZOS)
    left = max(0, min(base.width - width, int(base.width * center_x) - width // 2))
    top = max(0, min(base.height - target_h, int(base.height * bottom_ratio) - target_h))
    base = base.convert("RGBA")
    base.alpha_composite(foreground, (left, top))
    base.convert("RGB").save(output)


def local_kenburns(image: Path, output: Path, duration: float, zoom: float = 0.06) -> None:
    """Turn a still image into a slow push-in clip locally. No provider or quota."""
    from PIL import Image

    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("duration must be positive for a local push-in clip")
    with Image.open(image) as source:
        width, height = source.size
    width, height = max(2, width // 2 * 2), max(2, height // 2 * 2)
    frames = max(1, int(duration * 25))
    step = zoom / frames
    vf = (
        f"zoompan=z='min(zoom+{step:.8f},1+{zoom:.4f})':d=1:"
        "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"s={width}x{height}:fps=25"
    )
    ffmpeg(
        output.parent, "-loop", "1", "-framerate", "25", "-i", str(image),
        "-t", f"{duration:.3f}", "-vf", vf, "-c:v", "libx264",
        "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-an", str(output),
    )


def replace_video(image: Path | None, edit: dict, output: Path, duration: float, ratio: str) -> None:
    from src.video_engines import require_engine_spec

    if video_provider() == "gateway":
        from local_channels.minimax_gateway_video import NewApiMinimaxHailuo23VideoGeneratorTool

        tool = NewApiMinimaxHailuo23VideoGeneratorTool()
        spec = require_engine_spec(tool.engine_key)
        supported = set(spec.cap("aspect_ratios") or [])
        seconds = 6 if duration <= 8 else 10
        result = tool._run(
            prompt=edit["prompt"],
            generation_type="image_to_video" if image else "text_to_video",
            image_path=str(image) if image else None,
            output_path=str(output),
            duration=seconds,
            aspect_ratio=ratio if ratio in supported else "9:16",
            resolution=(spec.cap("resolutions") or ["768P"])[0],
        )
    else:
        from custom_tools.video_generation.volcengine_seedance_video_generator_tool import (
            VolcengineSeedanceVideoGeneratorTool,
        )

        tool = VolcengineSeedanceVideoGeneratorTool()
        spec = require_engine_spec(tool.engine_key)
        minimum, maximum = spec.duration_range
        result = tool._run(
            prompt=edit["prompt"], generation_type="image_to_video" if image else "text_to_video",
            image_path=str(image) if image else None, output_dir=str(output.parent), output_path=str(output),
            duration=min(maximum, max(minimum, round(duration))),
            aspect_ratio=ratio if ratio in spec.cap("aspect_ratios") else "adaptive",
            generate_audio=False,
        )
    _check_provider_result(result, output)
    if not video_info(output):
        raise ProviderUnavailable("The video provider did not produce a playable video stream")


def local_input(path: Path) -> list[str]:
    return ["-protocol_whitelist", "file", "-format_whitelist", LOCAL_MEDIA_FORMATS, "-i", str(path)]


def video_info(path: Path) -> dict:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", LOCAL_MEDIA_FORMATS, "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "json", str(path),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    streams = json.loads(result.stdout).get("streams", []) if result.returncode == 0 else []
    return streams[0] if streams else {}


def has_audio(path: Path) -> bool:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", LOCAL_MEDIA_FORMATS, "-select_streams", "a:0",
            "-show_entries", "stream=index", "-of", "csv=p=0", str(path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def ffmpeg(directory: Path, *args: str) -> None:
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", *args],
        cwd=directory, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
    )
    if result.returncode:
        raise RuntimeError(f"FFmpeg failed: {result.stderr.strip()[-1500:]}")


def fit_voice(source: Path, destination: Path, duration: float) -> None:
    speed = probe_duration(source, local_only=True) / duration
    filters = []
    while speed > 2:
        filters.append("atempo=2")
        speed /= 2
    if speed > 1:
        filters.append(f"atempo={speed:.8f}")
    filters.append("apad")
    ffmpeg(
        destination.parent, *local_input(source), "-af", ",".join(filters),
        "-t", str(duration), "-ac", "2", "-ar", "48000", str(destination),
    )


def srt_time(ms: int) -> str:
    seconds, ms = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{ms:03d}"


def write_captions(path: Path, cues: list[dict]) -> None:
    entries = []
    for index, cue in enumerate(cues, 1):
        text = " ".join(cue["text"].splitlines())
        entries.append(f"{index}\n{srt_time(cue['start_ms'])} --> {srt_time(cue['end_ms'])}\n{text}\n")
    path.write_text("\n".join(entries), encoding="utf-8")


def run_provider(workspace: Path, operation: str, **parameters) -> None:
    """Keep provider SDK imports and logs out of the MCP stdio process."""
    from src.mcp_server.bridge import SCRIPTS_DIR, run_command

    result = run_command(
        [str(SCRIPTS_DIR / "editable_media_worker.py")],
        stdin_text=json.dumps({"workspace": str(workspace), "operation": operation, "parameters": parameters}, default=str),
        timeout=1500, env_overrides={"CAPSULE_CINEMA_DIRECT_MEDIA": "1"},
    )
    if not result.ok or not result.data.get("success"):
        message = result.data.get("error") or _worker_error(result.stderr, result.error)
        if result.data.get("provider_unavailable"):
            raise ProviderUnavailable(message)
        raise RuntimeError(message)


def concatenate(workspace: Path, clips: list[str], output: Path) -> None:
    from src.mcp_server.bridge import SCRIPTS_DIR, run_command

    result = run_command(
        [
            str(SCRIPTS_DIR / "run_concat.py"), "--workspace_dir", str(workspace),
            "--video_files", "-", "--prepared_output", str(output),
        ],
        timeout=600, stdin_text=json.dumps(clips),
    )
    if not result.ok or result.data.get("status") != "success" or result.data.get("total_segments") != len(clips):
        reason = result.data.get("error") or result.data.get("message") or _worker_error(result.stderr, result.error)
        raise RuntimeError(f"Video assembly failed: {reason}")


def _worker_error(stderr: str, fallback: str | None) -> str:
    lines = stderr.strip().splitlines()
    return lines[-1][:500] if lines else fallback or "The media worker returned no result."
