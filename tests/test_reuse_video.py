"""Controlled reuse of existing local video/image assets (no paid engine calls)."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.contracts.storyboard_contract import (
    EXISTING_VIDEO_GENERATION_TYPE,
    is_existing_video_scene,
    normalize_storyboard_document,
    resolve_reuse_media_path,
    REUSE_VIDEO_SUFFIXES,
)
from src.runtime.general_video_crew.image_generator import ImageGenerator
from src.runtime.general_video_crew.video_generator import VideoGenerator


def _make_asset(path: Path, *, duration: float, size: str = "320x180", color: str = "orange") -> Path:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=24:d={duration}",
    ]
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
        cmd += ["-frames:v", "1"]
    else:
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    subprocess.run(cmd + [str(path)], check=True)
    return path


def _probe(path: Path) -> dict:
    return json.loads(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=width,height", "-of", "json", str(path)],
        text=True,
    ))


class ReuseVideoTests(unittest.TestCase):
    def test_reuse_and_still_never_calls_paid_engines_and_audits_sources(self):
        generator = VideoGenerator()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trusted = root / "trusted"
            trusted.mkdir()
            clip = _make_asset(trusted / "existing.mp4", duration=1.25)
            png = _make_asset(trusted / "still.png", duration=0.1)

            storyboard = [
                {
                    "video_generation_type": EXISTING_VIDEO_GENERATION_TYPE,
                    "duration": 2.0,
                    "existing_video_path": str(clip),
                    "image_prompt_chinese": "复用真实镜头",
                },
                {
                    "video_generation_type": "still_image",
                    "duration": 1.0,
                    "image_prompt_chinese": "显式静帧",
                },
            ]
            with (
                patch.object(generator, "_generate_video_batch", side_effect=AssertionError("paid video engine must not be called")),
                patch.object(generator.video_batch_tool, "_run", side_effect=AssertionError("paid video tool must not be called")),
            ):
                result = generator.generate_videos(
                    storyboard=storyboard,
                    image_result={"outputs": {0: str(png), 1: str(png)}},
                    output_dir=str(root / "videos"),
                    aspect_ratio="16:9",
                    enable_quality_check=False,
                    reuse_video_roots=[str(trusted)],
                )

            summary = result["summary"]
            self.assertEqual(summary["video_route"], "reuse_and_still")
            self.assertEqual(summary["reused_scene_count"], 1)
            self.assertEqual(summary["still_scene_count"], 1)
            self.assertEqual(summary["generated"], 2)
            self.assertEqual(summary["failed"], 0)

            reused_clip = Path(result["outputs"][0])
            info = _probe(reused_clip)
            self.assertEqual((info["streams"][0]["width"], info["streams"][0]["height"]), (1920, 1080))
            self.assertAlmostEqual(float(info["format"]["duration"]), 2.0, delta=0.15)
            audit = result["reuse_sources"][0]
            self.assertEqual(audit["source_path"], str(clip))
            self.assertEqual(audit["target_duration"], 2.0)
            self.assertAlmostEqual(audit["source_duration"], 1.25, delta=0.1)
            self.assertEqual(len(audit["sha256"]), 64)
            self.assertTrue(Path(result["outputs"][1]).is_file())

    def test_untrusted_reuse_path_is_rejected_without_engine_call(self):
        generator = VideoGenerator()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trusted = root / "trusted"
            outside = root / "outside"
            trusted.mkdir()
            outside.mkdir()
            clip = _make_asset(outside / "outside.mp4", duration=1.0)
            png = _make_asset(trusted / "still.png", duration=0.1)
            storyboard = [
                {
                    "video_generation_type": EXISTING_VIDEO_GENERATION_TYPE,
                    "duration": 1.0,
                    "existing_video_path": str(clip),
                    "image_prompt_chinese": "越界路径",
                }
            ]
            with patch.object(generator, "_generate_video_batch", side_effect=AssertionError("must not call engine")):
                result = generator.generate_videos(
                    storyboard=storyboard,
                    image_result={"outputs": {0: str(png)}},
                    output_dir=str(root / "videos"),
                    aspect_ratio="16:9",
                    enable_quality_check=False,
                    reuse_video_roots=[str(trusted)],
                )
            self.assertEqual(result["summary"]["failed"], 1)
            self.assertTrue(str(result["outputs"][0]).startswith("错误:"))
            self.assertEqual(result["reuse_sources"], {})

    def test_reuse_path_requires_trusted_root_and_video_suffix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = _make_asset(root / "clip.mp4", duration=1.0)
            self.assertIsNone(resolve_reuse_media_path(
                {"existing_video_path": str(clip)}, field="existing_video_path", roots=[], allowed_suffixes=REUSE_VIDEO_SUFFIXES
            ))
            self.assertEqual(resolve_reuse_media_path(
                {"existing_video_path": str(clip)}, field="existing_video_path",
                roots=[str(root)], allowed_suffixes=REUSE_VIDEO_SUFFIXES,
            ), clip.resolve())
            self.assertIsNone(resolve_reuse_media_path(
                {"existing_video_path": "clip.txt"}, field="existing_video_path",
                roots=[str(root)], allowed_suffixes=REUSE_VIDEO_SUFFIXES,
            ))

    def test_image_generator_reuses_local_still_without_engine_call(self):
        generator = ImageGenerator()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trusted = root / "trusted"
            trusted.mkdir()
            png = _make_asset(trusted / "scene.png", duration=0.1)
            storyboard = [
                {"scene_id": 1, "existing_image_path": str(png), "image_prompt_chinese": "复用静帧"},
            ]
            with patch.object(generator, "_generate_single_scene", side_effect=AssertionError("image engine must not be called")):
                result = generator.generate_scene_images(
                    storyboard=storyboard,
                    references_result={},
                    output_dir=str(root / "images"),
                    enable_quality_check=False,
                    reuse_image_roots=[str(trusted)],
                )
            self.assertEqual(result["summary"]["reused"], 1)
            self.assertEqual(result["summary"]["failed"], 0)
            self.assertEqual(result["outputs"][0], str(png))
            self.assertEqual(result["details"][0]["generation_mode"], "reused_local")

    def test_scene_contract_accepts_existing_video_fields(self):
        doc = normalize_storyboard_document({
            "storyboard": [
                {
                    "video_generation_type": EXISTING_VIDEO_GENERATION_TYPE,
                    "duration": 6.0,
                    "existing_video_path": "work/videos/a.mp4",
                    "existing_image_path": "work/images/a.png",
                    "image_prompt_chinese": "复用镜头",
                }
            ]
        })
        scene = doc.storyboard[0]
        self.assertTrue(is_existing_video_scene(scene))
        self.assertEqual(scene.existing_video_path, "work/videos/a.mp4")
        self.assertEqual(scene.existing_image_path, "work/images/a.png")
        self.assertEqual(scene.duration, 6.0)


if __name__ == "__main__":
    unittest.main()
