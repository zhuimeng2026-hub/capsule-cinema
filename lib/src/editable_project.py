"""Revisioned, non-destructive editing of existing Capsule Cinema workspaces."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory, mkdtemp
from uuid import uuid4

from filelock import FileLock, Timeout
from build_edit_plan import build_edit_plan, probe_duration, read_json
from output_guard import OUTPUT_ROOT, require_workspace_under_output
from release_checkpoint import artifact_path

from src import editable_media as media
from src.contracts import get_storyboard_scenes, scene_order


class EditError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _digest(value) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _under_workspace(workspace: Path, value: str | Path) -> Path:
    path = require_workspace_under_output(workspace / value)
    if not path.is_relative_to(workspace) or path == workspace:
        raise ValueError(f"Path must be inside the workspace: {value}")
    return path


def _local_file(workspace: Path, value: str | Path, *, required: bool = False) -> Path | None:
    try:
        path = _under_workspace(workspace, value)
        if path.is_file():
            return path
    except ValueError:
        if required:
            raise
    if required:
        raise ValueError(f"Workspace file does not exist: {value}")
    return None


def _workspace(value: str) -> Path:
    path = require_workspace_under_output(value)
    if path == OUTPUT_ROOT.resolve() or not path.is_dir():
        raise ValueError("workspace_dir must name an existing run under output/")
    return path


def _asset(workspace: Path, path: Path, kind: str, asset_id: str) -> dict:
    return {"id": asset_id, "kind": kind, "path": path.relative_to(workspace).as_posix()}


@dataclass
class Shot:
    id: str
    start_ms: int
    end_ms: int
    label: str
    paths: dict[str, Path] = field(default_factory=dict)

    @property
    def duration(self) -> float:
        return (self.end_ms - self.start_ms) / 1000


@dataclass
class Project:
    workspace: Path
    shots: dict[str, Shot]
    snapshot: dict
    aspect_ratio: str
    final: Path | None

    @property
    def revision(self) -> str:
        return self.snapshot["revision"]


def _legacy_shots(workspace: Path, final: Path | None) -> list[dict]:
    """Local recipe runs can have scene clips and keyframes without a storyboard."""
    folder = _under_workspace(workspace, "work/tmp")
    indexed = []
    for candidate in folder.glob("scene_*.mp4"):
        match = re.fullmatch(r"scene_(\d+)\.mp4", candidate.name)
        path = _local_file(workspace, candidate)
        if match and path:
            indexed.append((int(match[1]), path))
    if not indexed and final:
        indexed.append((1, final))

    cursor = 0.0
    entries = []
    for index, path in sorted(indexed):
        duration = probe_duration(path, local_only=True)
        if not math.isfinite(duration) or duration <= 0:
            continue
        image = _local_file(workspace, f"work/frames/frame_{index:02d}.png")
        entries.append({
            "clip_id": f"scene_{index:02d}", "start": cursor, "duration": duration,
            "video_path": str(path), "image_path": str(image) if image else "",
        })
        cursor += duration
    return entries


def _release_video(workspace: Path, manifest: dict) -> Path | None:
    declared = artifact_path(manifest, "final_video")
    if declared and (video := _local_file(workspace, declared)):
        return video
    for folder_name in ("release", "final"):
        folder = _under_workspace(workspace, folder_name)
        for candidate in sorted(folder.glob("*.mp4")):
            if video := _local_file(workspace, candidate):
                return video
    return None


def load_project(workspace_dir: str) -> Project:
    workspace = _workspace(workspace_dir)
    manifest_path = _local_file(workspace, "artifact_manifest.json")
    manifest = read_json(manifest_path, {}) if manifest_path else {}
    if not isinstance(manifest, dict):
        manifest = {}
    storyboard = _local_file(workspace, "storyboard.json")
    if not storyboard and (declared := artifact_path(manifest, "storyboard")):
        storyboard = _local_file(workspace, declared)
    final = _release_video(workspace, manifest)
    scenes = []
    source_hash = ""
    aspect_ratio = ""
    captions = []
    if storyboard:
        raw = storyboard.read_bytes()
        source_hash = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("storyboard.json must contain an object")
        scenes = get_storyboard_scenes(data)
        if any(not isinstance(scene, dict) for scene in scenes):
            raise ValueError("Storyboard scenes must be objects")
        plan = build_edit_plan(workspace, storyboard_path=storyboard, workspace_only=True)
        entries = plan["scene_map"]
        aspect_ratio = plan["export_preset"]["aspect_ratio"]
        scenes = [scene for _, scene in sorted(
            enumerate(scenes, 1), key=lambda pair: scene_order(pair[1], pair[0])
        )]
        caption_clips = next(track["clips"] for track in plan["timeline"]["tracks"] if track["type"] == "caption")
        captions = [
            {
                "id": clip["id"], "start_ms": round(clip["start"] * 1000),
                "end_ms": round((clip["start"] + clip["duration"]) * 1000), "text": clip["text"],
            }
            for clip in caption_clips
        ]
    if not scenes:
        entries = _legacy_shots(workspace, final)

    shots = {}
    assets = []
    asset_versions = []
    shot_rows = []
    dialogue = []
    for index, entry in enumerate(entries):
        shot_id = entry["clip_id"]
        if shot_id in shots:
            raise ValueError(f"Duplicate storyboard shot ID: {shot_id}")
        start = round(entry["start"] * 1000)
        end = round((entry["start"] + entry["duration"]) * 1000)
        if end <= start:
            raise ValueError(f"Shot {shot_id} must have a positive duration")
        label = str(entry.get("description") or f"Scene {index + 1}")
        shot = Shot(shot_id, start, end, label)
        shots[shot_id] = shot
        row = {"id": shot_id, "start_ms": start, "end_ms": end, "label": label}
        for kind in ("image", "video", "audio"):
            if entry.get(f"{kind}_path") and (path := _local_file(workspace, entry[f"{kind}_path"])):
                shot.paths[kind] = path
                item = _asset(workspace, path, kind, f"{shot_id}_{kind}")
                assets.append(item)
                info = path.stat()
                asset_versions.append((item["path"], info.st_size, info.st_mtime_ns))
                if kind == "image":
                    row["image_asset"] = item["id"]
        shot_rows.append(row)
        scene = scenes[index] if scenes else {}
        text = scene.get("narration") or scene.get("dialogue") or ""
        dialogue.append({
            "id": shot_id, "start_ms": start, "end_ms": end,
            "text": text if isinstance(text, str) else "",
        })

    if final:
        item = _asset(workspace, final, "video", "source_final")
        assets.append(item)
        info = final.stat()
        asset_versions.append((item["path"], info.st_size, info.st_mtime_ns))

    image_reason = ""
    try:
        media.require_image_provider()
    except media.ProviderUnavailable as exc:
        image_reason = str(exc)
    else:
        if not any("image" in shot.paths for shot in shots.values()):
            image_reason = "This workspace has no shot images."
    local_reason = "" if any("image" in shot.paths for shot in shots.values()) else "This workspace has no shot images."
    snapshot = {
        "revision": _digest([source_hash, shot_rows, asset_versions]),
        "duration_ms": max((shot.end_ms for shot in shots.values()), default=0),
        "shots": shot_rows, "dialogue": dialogue, "captions": captions, "assets": assets,
        "capabilities": {
            "image_region": {"enabled": not image_reason, "reason": image_reason},
            "local_composite": {"enabled": not local_reason, "reason": local_reason},
            "local_kenburns": {"enabled": True, "reason": ""},
        },
        "voices": media.voices(),
    }
    return Project(workspace, shots, snapshot, aspect_ratio, final)


def _current_project(workspace_dir: str, revision: str) -> Project:
    project = load_project(workspace_dir)
    if revision != project.revision:
        raise EditError("revision_conflict", "The workspace changed. Read its editable project again.")
    if not project.shots:
        raise ValueError("The workspace has no editable shots")
    return project


def _request_id(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError("request_id must be a non-empty string of at most 256 characters")
    return _digest(value)


def _job_dir(workspace: Path, category: str, job_id: str) -> Path:
    if not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{64}", job_id):
        raise ValueError(f"Invalid {category} ID")
    path = workspace / "work" / "editable" / category / job_id
    if _under_workspace(workspace, path) != path:
        raise ValueError("Edit storage must not use redirected paths")
    return path


def _record_path(workspace: Path, directory: Path, name: str) -> Path:
    path = directory / name
    if _under_workspace(workspace, path) != path:
        raise ValueError("Edit storage must not use redirected paths")
    return path


def _write_record(path: Path, payload: dict) -> None:
    temporary = path.with_name(f"{uuid4().hex}.json")
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False)
    try:
        for delay in (0.01, 0.02, 0.04, 0.08, 0.16):
            try:
                temporary.replace(path)
                return
            except PermissionError:
                # Windows readers and file scanners can briefly hold the target open.
                time.sleep(delay)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_record(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _lock(workspace: Path, directory: Path) -> FileLock:
    return FileLock(str(_record_path(workspace, directory, "job.lock")), timeout=0, thread_local=False)


def _preview_record(workspace: Path, directory: Path) -> dict:
    initial = _read_record(_record_path(workspace, directory, "job.json"))
    terminal = _read_record(_record_path(workspace, directory, "result.json"))
    if terminal:
        return terminal
    if initial.get("state") == "queued" and _record_path(workspace, directory, "running.json").is_file():
        initial["state"] = "running"
    return initial


def _job(workspace: Path, job_id: str) -> dict:
    directory = _job_dir(workspace, "previews", job_id)
    record = _preview_record(workspace, directory)
    if not record:
        raise EditError("job_not_found", f"Unknown edit job: {job_id}")
    if record["state"] in {"queued", "running"}:
        try:
            with _lock(workspace, directory):
                record = _preview_record(workspace, directory)
                if record["state"] in {"queued", "running"}:
                    record.update(state="failed", code="edit_interrupted", message="The edit worker stopped before completing.")
        except Timeout:
            pass
    return record


def get_job(workspace_dir: str, job_id: str) -> dict:
    workspace = _workspace(workspace_dir)
    record = _job(workspace, job_id)
    if record["state"] == "ready":
        if any(not _local_file(workspace, asset["path"]) for asset in record["assets"]):
            return {"state": "failed", "code": "edit_asset_missing", "message": "A preview asset is missing."}
    return {key: record[key] for key in ("state", "preview_id", "assets", "code", "message") if key in record}


def _ready_preview(project: Project, preview_id: str) -> dict:
    record = _job(project.workspace, preview_id)
    if record["state"] == "failed":
        raise EditError(record["code"], record["message"])
    if record["state"] != "ready":
        raise ValueError(f"Preview {preview_id} is {record['state']}. Select a ready preview.")
    if record["revision"] != project.revision:
        raise EditError("revision_conflict", f"Preview {preview_id} belongs to another project revision.")
    return record


def _text(value, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _rect(value) -> dict:
    keys = ("x", "y", "width", "height")
    if not isinstance(value, dict) or any(
        type(value.get(key)) not in {float, int} or not 0 <= value[key] <= 1 for key in keys
    ):
        raise ValueError("Rectangle coordinates must be numbers between 0 and 1")
    if (
        not value["width"] or not value["height"]
        or value["x"] + value["width"] > 1 + 1e-9
        or value["y"] + value["height"] > 1 + 1e-9
    ):
        raise ValueError("Rectangle must have a positive area inside the frame")
    return {key: value[key] for key in keys}


def _ffmpeg_available() -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise EditError("ffmpeg_unavailable", "This edit requires FFmpeg and ffprobe on PATH.")


def _validate_edit(project: Project, edit: dict) -> tuple[dict, Path | None, Path | None, dict]:
    kind = edit.get("kind")
    if kind == "local_composite":
        raw_shot = edit.get("shot_id")
        if not isinstance(raw_shot, str) or not raw_shot.strip():
            raise ValueError("shot_id must be a non-empty string or '*'")
        shot_id = raw_shot.strip()
        all_shots = shot_id == "*"
        if not all_shots and shot_id not in project.shots:
            raise ValueError(f"Unknown shot ID: {shot_id}")
        normalized = {"kind": kind, "shot_id": shot_id}
        if edit.get("placement") is not None:
            placement = edit["placement"]
            if not isinstance(placement, dict) or any(
                type(placement.get(key)) not in {float, int} for key in ("x", "y", "height")
            ):
                raise ValueError("placement needs numeric x, y, and height")
            normalized["placement"] = {key: placement[key] for key in ("x", "y", "height")}
        if edit.get("erase_rect") is not None:
            normalized["erase_rect"] = _rect(edit["erase_rect"])

        def overlay_path(value) -> Path:
            raw = Path(_text(value, "overlay"))
            windows_path = PureWindowsPath(str(raw))
            if raw.anchor or windows_path.anchor or ".." in windows_path.parts or ":" in str(raw):
                raise ValueError("overlay paths must be relative to the workspace")
            path = _local_file(project.workspace, raw, required=True)
            if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                raise ValueError("overlay must name a PNG, JPEG, or WebP image")
            return path

        extras: dict = {"overlays": []}
        if all_shots:
            pool = edit.get("overlay_pool")
            if not isinstance(pool, list) or not pool:
                raise ValueError("overlay_pool must be a non-empty list when shot_id is '*'")
            overlays = [overlay_path(value) for value in pool]
            for index, shot in enumerate(project.shots.values()):
                if "image" not in shot.paths:
                    continue
                extras["overlays"].append((shot.id, shot.paths["image"], overlays[index % len(overlays)]))
            if not extras["overlays"]:
                raise ValueError("This workspace has no shot images to compose onto")
        else:
            source = project.shots[shot_id].paths.get("image")
            if not source:
                raise ValueError(f"Shot {shot_id} has no source image")
            extras["overlays"].append((shot_id, source, overlay_path(edit.get("overlay"))))
        return normalized, None, None, extras

    if kind in ("image_region", "video"):
        shot_id = _text(edit.get("shot_id"), "shot_id")
        local_kenburns_all = kind == "video" and shot_id == "*" and edit.get("mode") == "local_kenburns"
        if shot_id != "*" and shot_id not in project.shots:
            raise ValueError(f"Unknown shot ID: {shot_id}")
        shot_image = None if shot_id == "*" else project.shots[shot_id].paths.get("image")
        # A local push-in ignores the prompt entirely, whether it targets one
        # shot or all shots. Keep both paths consistent with the zero-provider
        # contract documented for local_kenburns.
        local_prompt_free = kind == "video" and edit.get("mode") == "local_kenburns"
        prompt = "" if local_prompt_free else _text(edit.get("prompt"), "prompt")
        normalized = {"kind": kind, "shot_id": shot_id, "prompt": prompt}
        if kind == "image_region":
            normalized["rect"] = _rect(edit.get("rect"))
            reference = None
            if edit.get("reference_path") is not None:
                raw_path = Path(_text(edit["reference_path"], "reference_path"))
                windows_path = PureWindowsPath(str(raw_path))
                if raw_path.anchor or windows_path.anchor or ".." in windows_path.parts or ":" in str(raw_path):
                    raise ValueError("reference_path must be relative to the workspace")
                reference = _local_file(project.workspace, raw_path, required=True)
                if reference.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
                    raise ValueError("reference_path must name a PNG, JPEG, or WebP image")
                normalized["reference_path"] = raw_path.as_posix()
            media.require_image_provider()
            if not shot_image:
                raise ValueError(f"Shot {shot_id} has no source image")
            return normalized, shot_image, reference, {}

        mode = edit.get("mode")
        if mode not in ("image", "text", "local_kenburns"):
            raise ValueError("video mode must be image, text, or local_kenburns")
        normalized["mode"] = mode
        if mode == "local_kenburns":
            # Local push-in: no paid provider; source is either a prior image
            # preview or the shot's own keyframe. Supports shot_id='*' for all.
            all_shots = shot_id == "*"
            if all_shots:
                normalized["shot_id"] = "*"
                return normalized, None, None, {"kenburns_all": True}
            if edit.get("image_preview_id") is not None:
                preview_id = _text(edit["image_preview_id"], "image_preview_id")
                prior = _ready_preview(project, preview_id)
                if prior["edit"]["kind"] not in {"image_region", "local_composite"}:
                    raise ValueError("image_preview_id must identify an image preview")
                shot_image = _local_file(project.workspace, prior["assets"][0]["path"], required=True)
                normalized["image_preview_id"] = preview_id
            if not shot_image:
                raise ValueError(f"Shot {shot_id} has no image for a local push-in")
            _ffmpeg_available()
            return normalized, shot_image, None, {}

        if edit.get("image_preview_id") is not None:
            if mode != "image":
                raise ValueError("image_preview_id requires video mode=image")
            preview_id = _text(edit["image_preview_id"], "image_preview_id")
            prior = _ready_preview(project, preview_id)
            if prior["edit"]["kind"] != "image_region" or prior["edit"]["shot_id"] != shot_id:
                raise ValueError("image_preview_id must identify an image preview for the same shot")
            shot_image = _local_file(project.workspace, prior["assets"][0]["path"], required=True)
            normalized["image_preview_id"] = preview_id
        media.require_video_provider()
        if mode == "image" and not shot_image:
            raise ValueError(f"Shot {shot_id} has no image for image-to-video")
        _ffmpeg_available()
        return normalized, shot_image if mode == "image" else None, None, {}

    if kind not in ("voice", "voice_captions"):
        raise ValueError("edit.kind must be image_region, video, voice, or voice_captions")
    language = edit.get("language")
    voice_id = _text(edit.get("voice_id"), "voice_id")
    if language not in ("en", "zh"):
        raise ValueError("language must be en or zh")
    lines = edit.get("dialogue")
    if not isinstance(lines, list) or not lines:
        raise ValueError("dialogue must be a non-empty list")
    dialogue = {}
    for line in lines:
        if not isinstance(line, dict):
            raise ValueError("Each dialogue line must be an object")
        line_id = _text(line.get("id"), "dialogue id")
        if line_id not in project.shots or line_id in dialogue:
            raise ValueError(f"Unknown or repeated dialogue ID: {line_id}")
        spoken = line.get("text")
        if not isinstance(spoken, str) or "\x00" in spoken:
            raise ValueError("dialogue text must be a string")
        dialogue[line_id] = spoken.strip()
    burned_in = edit.get("burned_in", False)
    if type(burned_in) is not bool:
        raise ValueError("burned_in must be boolean")
    normalized = {"kind": kind, "language": language, "voice_id": voice_id, "dialogue": dialogue, "burned_in": burned_in}
    if edit.get("erase_rect") is not None:
        normalized["erase_rect"] = _rect(edit["erase_rect"])
    if any(dialogue.values()) and not any(
        v["id"] == voice_id and v["language"] == language for v in project.snapshot["voices"]
    ):
        raise media.ProviderUnavailable(f"Voice {voice_id} is unavailable for language {language}.")
    _ffmpeg_available()
    return normalized, None, None, {}


def _preview_assets(project: Project, directory: Path, job_id: str, edit: dict, source: Path | None, reference: Path | None, extras: dict | None = None) -> tuple[list[dict], dict]:
    kind = edit["kind"]
    if kind == "image_region":
        output = directory / "image.png"
        media.run_provider(
            project.workspace, "repaint", source=source, reference=reference, edit=edit, output=output, request_id=job_id,
        )
        return [_asset(project.workspace, output, "image", job_id)], {}
    if kind == "local_composite":
        assets = []
        overlays = (extras or {}).get("overlays", [])
        for index, (shot_id, frame, overlay) in enumerate(overlays):
            output = directory / f"composite-{index:03d}.png"
            media.local_composite(frame, overlay, edit, output)
            asset = _asset(project.workspace, output, "image", f"{job_id}-{index}")
            asset["shot_id"] = shot_id
            assets.append(asset)
        return assets, {}
    if kind == "video":
        mode = edit.get("mode")
        if mode == "local_kenburns":
            assets = []
            if (extras or {}).get("kenburns_all"):
                for shot in project.shots.values():
                    frame = shot.paths.get("image")
                    if not frame:
                        continue
                    output = directory / f"kenburns-{shot.id}.mp4"
                    media.local_kenburns(frame, output, shot.duration)
                    asset = _asset(project.workspace, output, "video", f"{job_id}-{shot.id}")
                    asset["shot_id"] = shot.id
                    assets.append(asset)
                if not assets:
                    raise ValueError("This workspace has no shot images for a local push-in")
                return assets, {}
            output = directory / "video.mp4"
            media.local_kenburns(source, output, project.shots[edit["shot_id"]].duration)
            return [_asset(project.workspace, output, "video", job_id)], {}
        output = directory / "video.mp4"
        media.run_provider(
            project.workspace, "replace_video", image=source, edit=edit, output=output,
            duration=project.shots[edit["shot_id"]].duration, ratio=project.aspect_ratio,
        )
        return [_asset(project.workspace, output, "video", job_id)], {}

    audio_paths = {}
    inputs = []
    filters = []
    for index, (line_id, spoken) in enumerate(edit["dialogue"].items()):
        raw = directory / f"raw-{index}{'.wav' if edit['voice_id'].startswith('windows/') else '.mp3'}"
        audio = directory / f"line-{index}.wav"
        shot = project.shots[line_id]
        if spoken:
            media.run_provider(project.workspace, "synthesize", text=spoken, voice_id=edit["voice_id"], output=raw)
            media.fit_voice(raw, audio, shot.duration)
        else:
            media.ffmpeg(
                directory, "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                "-t", str(shot.duration), str(audio),
            )
        audio_paths[line_id] = audio.relative_to(project.workspace).as_posix()
        inputs.extend(("-i", str(audio)))
        filters.append(f"[{index}:a]adelay={shot.start_ms}:all=1[line{index}]")
    labels = "".join(f"[line{index}]" for index in range(len(filters)))
    filters.append(f"{labels}amix=inputs={len(filters)}:normalize=0,apad[voice]")
    output = directory / "voice.m4a"
    media.ffmpeg(
        directory, *inputs, "-filter_complex", ";".join(filters), "-map", "[voice]",
        "-t", str(project.snapshot["duration_ms"] / 1000), str(output),
    )
    return [_asset(project.workspace, output, "audio", job_id)], audio_paths


def _run_preview(project: Project, directory: Path, lock: FileLock, record: dict, source: Path | None, reference: Path | None, extras: dict | None = None) -> None:
    try:
        _write_record(_record_path(project.workspace, directory, "running.json"), {"state": "running"})
        media_dir = Path(mkdtemp(prefix="media-", dir=directory))
        assets, audio = _preview_assets(project, media_dir, directory.name, record["edit"], source, reference, extras)
        record.update(state="ready", preview_id=directory.name, assets=assets, audio=audio)
    except Exception as exc:
        code = "provider_unavailable" if isinstance(exc, media.ProviderUnavailable) else "edit_failed"
        record.update(state="failed", code=code, message=str(exc) or type(exc).__name__)
    finally:
        try:
            _write_record(_record_path(project.workspace, directory, "result.json"), record)
        finally:
            lock.release()


def start_preview(workspace_dir: str, revision: str, request_id: str, edit: dict) -> dict:
    project = _current_project(workspace_dir, revision)
    job_id = _request_id(request_id)
    fingerprint = _digest([revision, edit])
    directory = _job_dir(project.workspace, "previews", job_id)
    path = _record_path(project.workspace, directory, "job.json")

    existing = _preview_record(project.workspace, directory)
    if existing:
        if existing["fingerprint"] != fingerprint:
            raise EditError("request_id_conflict", "request_id was already used for a different edit.")
        return _repeat_preview(project.workspace, job_id, existing)

    normalized, source, reference, extras = _validate_edit(project, edit)
    directory.mkdir(parents=True, exist_ok=True)
    lock = _lock(project.workspace, directory)
    try:
        lock.acquire()
    except Timeout:
        existing = _preview_record(project.workspace, directory)
        if existing and existing["fingerprint"] == fingerprint:
            return {"job_id": job_id}
        raise EditError("request_id_conflict", "Another request is starting with this request_id.") from None
    handed_off = False
    try:
        existing = _preview_record(project.workspace, directory)
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise EditError("request_id_conflict", "request_id was already used for a different edit.")
            return _repeat_preview(project.workspace, job_id, existing)
        record = {"state": "queued", "revision": revision, "fingerprint": fingerprint, "edit": normalized}
        _write_record(path, record)
        threading.Thread(
            target=_run_preview, args=(project, directory, lock, record, source, reference, extras),
            name=f"capsule-edit-{job_id[:8]}", daemon=True,
        ).start()
        handed_off = True
    finally:
        if not handed_off:
            lock.release()
    return {"job_id": job_id}


def _repeat_preview(workspace: Path, job_id: str, record: dict) -> dict:
    if record["state"] in {"queued", "running"}:
        return {"job_id": job_id}
    if record["state"] == "failed":
        raise EditError(record["code"], record["message"])
    for asset in record["assets"]:
        _local_file(workspace, asset["path"], required=True)
    return {"preview_id": job_id, "assets": record["assets"]}


def _selected_edits(project: Project, preview_ids: list[str]) -> tuple[dict, dict, dict]:
    images = {}
    videos = {}
    voices = {}
    for preview_id in dict.fromkeys(preview_ids):
        record = _ready_preview(project, preview_id)
        edit = record["edit"]
        kind = edit["kind"]
        if kind in {"image_region", "video", "local_composite"}:
            collection = videos if kind == "video" else images
            for asset in record["assets"]:
                shot_id = asset.get("shot_id") or edit["shot_id"]
                if shot_id in collection:
                    raise ValueError(f"Select only one {kind} preview for shot {shot_id}.")
                collection[shot_id] = _local_file(project.workspace, asset["path"], required=True)
        else:
            for shot_id, path in record["audio"].items():
                if shot_id in voices:
                    raise ValueError(f"Select only one voice preview for dialogue {shot_id}.")
                voices[shot_id] = (_local_file(project.workspace, path, required=True), edit)
    return images, videos, voices


def _source_video(project: Project, shot: Shot) -> tuple[Path | None, float]:
    video = shot.paths.get("video")
    if video:
        return video, 0
    if project.final:
        return project.final, shot.start_ms / 1000
    return None, 0


def _render_version(project: Project, preview_ids: list[str], directory: Path) -> Path:
    from PIL import Image

    images, videos, voices = _selected_edits(project, preview_ids)
    canvas = {}
    for shot in project.shots.values():
        video, _ = _source_video(project, shot)
        if candidate := video or videos.get(shot.id):
            canvas = media.video_info(candidate)
        elif candidate := shot.paths.get("image") or images.get(shot.id):
            with Image.open(candidate) as image:
                canvas = {"width": image.width, "height": image.height}
        if canvas:
            break
    if not canvas:
        raise ValueError("The workspace has no playable shot media to render")
    width = max(2, int(canvas["width"]) // 2 * 2)
    height = max(2, int(canvas["height"]) // 2 * 2)

    clips = []
    burn_cues = []
    soft_cues = []
    final_has_audio = project.final and media.has_audio(project.final)
    for index, shot in enumerate(project.shots.values()):
        original, original_offset = _source_video(project, shot)
        image = images.get(shot.id)
        visual = videos.get(shot.id) or image or original or shot.paths.get("image")
        if not visual:
            raise ValueError(f"Shot {shot.id} has no local image or video to render")
        still = visual == image or visual == shot.paths.get("image")
        offset = original_offset if visual == original else 0
        args = ["-loop", "1"] if still else []
        args.extend(("-ss", str(offset), *media.local_input(visual)))
        audio = shot.paths.get("audio")
        audio_offset = 0
        edit = {}
        if shot.id in voices:
            audio, edit = voices[shot.id]
        elif final_has_audio:
            audio, audio_offset = project.final, shot.start_ms / 1000
        elif not audio and original and media.has_audio(original):
            audio, audio_offset = original, original_offset

        if audio:
            args.extend(("-ss", str(audio_offset), *media.local_input(audio)))
        else:
            args.extend(("-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"))
        filters = [
            f"scale={width}:{height}:force_original_aspect_ratio=decrease",
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2",
            "setsar=1", "fps=30", f"tpad=stop_mode=clone:stop_duration={shot.duration}",
        ]
        if rect := edit.get("erase_rect"):
            left, top, right, bottom = media.region_box(rect, width, height)
            left, top = max(2, left), max(2, top)
            right, bottom = min(width - 2, right), min(height - 2, bottom)
            if right - left < 2 or bottom - top < 2:
                raise ValueError("erase_rect is too small or too close to the frame edge for FFmpeg")
            filters.append(f"delogo=x={left}:y={top}:w={right-left}:h={bottom-top}")
        if edit.get("kind") == "voice_captions" and (spoken := edit["dialogue"][shot.id]):
            cues = burn_cues if edit["burned_in"] else soft_cues
            cues.append({"start_ms": shot.start_ms, "end_ms": shot.end_ms, "text": spoken})

        output = directory / f"shot-{index:04d}.mp4"
        media.ffmpeg(
            directory, *args, "-map", "0:v:0", "-map", "1:a:0",
            "-vf", ",".join(filters), "-af", "apad", "-t", str(shot.duration),
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "fast",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", str(output),
        )
        clips.append(str(output))

    combined = directory / "combined.mp4"
    media.concatenate(project.workspace, clips, combined)
    if not (burn_cues or soft_cues):
        return combined

    args = ["-i", combined.name]
    if soft_cues:
        media.write_captions(directory / "captions-soft.srt", soft_cues)
        args.extend(("-i", "captions-soft.srt", "-map", "0:v:0", "-map", "0:a:0", "-map", "1:s:0", "-c:s", "mov_text"))
    if burn_cues:
        media.write_captions(directory / "captions-burn.srt", burn_cues)
        args.extend(("-vf", "subtitles=captions-burn.srt", "-c:v", "libx264", "-pix_fmt", "yuv420p"))
    else:
        args.extend(("-c:v", "copy"))
    output = directory / "captioned.mp4"
    media.ffmpeg(directory, *args, "-c:a", "copy", "-movflags", "+faststart", str(output))
    return output


def render_version(workspace_dir: str, revision: str, request_id: str, preview_ids: list[str]) -> dict:
    project = _current_project(workspace_dir, revision)
    job_id = _request_id(request_id)
    fingerprint = _digest([revision, preview_ids])
    directory = _job_dir(project.workspace, "versions", job_id)
    path = _record_path(project.workspace, directory, "job.json")
    output = _record_path(project.workspace, directory, "video.mp4")
    _ffmpeg_available()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        with _lock(project.workspace, directory):
            existing = _read_record(path)
            if existing and existing["fingerprint"] != fingerprint:
                raise EditError("request_id_conflict", "request_id was already used for a different render.")
            if existing.get("state") == "ready" and output.is_file():
                return {"assets": existing["assets"]}
            _write_record(path, {"fingerprint": fingerprint, "state": "running"})
            with TemporaryDirectory(prefix="assembly-", dir=directory) as temporary:
                rendered = _render_version(project, preview_ids, Path(temporary))
                if not media.video_info(rendered) or not probe_duration(rendered, local_only=True) > 0:
                    raise RuntimeError("FFmpeg did not produce a playable final video")
                _current_project(workspace_dir, revision)
                rendered.replace(output)
            assets = [_asset(project.workspace, output, "video", job_id)]
            _write_record(path, {"fingerprint": fingerprint, "state": "ready", "assets": assets})
    except Timeout:
        raise EditError("render_in_progress", "A render with this request_id is already in progress.") from None
    return {"assets": assets}


def read_snapshot(workspace_dir: str) -> dict:
    return load_project(workspace_dir).snapshot
