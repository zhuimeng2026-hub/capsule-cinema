"""Explicit still_image scene regression tests (no paid video engine calls)."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.contracts.storyboard_contract import (
    SceneContract,
    is_still_scene,
    normalize_storyboard_document,
)
from src.runtime.general_video_crew.video_generator import VideoGenerator
from video_workflows.general_video.flow import AgnoGeneralVideoFlow


def _make_png(path: Path) -> Path:
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=blue:s=320x180",
            "-frames:v", "1", str(path),
        ],
        check=True,
    )
    return path


def _probe(path: Path) -> dict:
    raw = subprocess.check_output(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=width,height",
            "-of", "json", str(path),
        ],
        text=True,
    )
    return json.loads(raw)


class StillSceneTests(unittest.TestCase):
    def test_still_scene_only_never_calls_video_engine_and_matches_aspect_ratio(self):
        generator = VideoGenerator()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            png = _make_png(root / "scene.png")
            video_dir = root / "videos"
            for aspect_ratio, expected_size in (("16:9", (1920, 1080)), ("9:16", (1080, 1920))):
                out_dir = video_dir / aspect_ratio.replace(":", "x")
                storyboard = [
                    {"video_generation_type": "still_image", "duration": 1.0, "image_prompt_chinese": "静帧一"},
                    {"video_generation_type": "still_image", "duration": 1.5, "image_prompt_chinese": "静帧二"},
                ]
                with (
                    patch.object(
                        generator, "_generate_video_batch",
                        side_effect=AssertionError("paid video engine must not be called"),
                    ),
                    patch.object(
                        generator.video_batch_tool, "_run",
                        side_effect=AssertionError("paid video tool must not be called"),
                    ),
                ):
                    result = generator.generate_videos(
                        storyboard=storyboard,
                        image_result={"outputs": {0: str(png), 1: str(png)}},
                        output_dir=str(out_dir),
                        aspect_ratio=aspect_ratio,
                        enable_quality_check=False,
                    )
                summary = result["summary"]
                self.assertEqual(summary["video_route"], "still_image_only")
                self.assertEqual(summary["still_scene_count"], 2)
                self.assertEqual(summary["video_scene_count"], 0)
                self.assertEqual(summary["generated"], 2)
                self.assertEqual(summary["failed"], 0)
                for index, expected_duration in ((0, 1.0), (1, 1.5)):
                    clip = Path(result["outputs"][index])
                    self.assertTrue(clip.is_file())
                    info = _probe(clip)
                    self.assertEqual((info["streams"][0]["width"], info["streams"][0]["height"]), expected_size)
                    self.assertAlmostEqual(float(info["format"]["duration"]), expected_duration, delta=0.15)

    def test_mixed_storyboard_sends_only_video_scenes_to_engine(self):
        generator = VideoGenerator()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            png = _make_png(root / "scene.png")
            storyboard = [
                {"video_generation_type": "image_to_video", "duration": 6.0, "image_prompt_chinese": "视频一"},
                {"video_generation_type": "still_image", "duration": 3.0, "image_prompt_chinese": "静帧"},
                {"video_generation_type": "image_to_video", "duration": 6.0, "image_prompt_chinese": "视频二"},
            ]
            fake_videos = {0: str(root / "video_0.mp4"), 2: str(root / "video_2.mp4")}
            with (
                patch.object(generator, "_fallback_engines", return_value=["mock-engine"]),
                patch.object(generator, "_generate_video_batch", return_value=fake_videos) as batch_mock,
            ):
                result = generator.generate_videos(
                    storyboard=storyboard,
                    image_result={"outputs": {0: str(png), 1: str(png), 2: str(png)}},
                    output_dir=str(root / "videos"),
                    aspect_ratio="16:9",
                    enable_quality_check=False,
                    allow_static_fallback=False,
                )
            batch_mock.assert_called_once()
            scene_list = batch_mock.call_args.kwargs["scene_list"]
            self.assertEqual([index for index, _ in scene_list], [0, 2])
            summary = result["summary"]
            self.assertEqual(summary["still_scene_count"], 1)
            self.assertEqual(summary["video_scene_count"], 2)
            self.assertEqual(summary["generated"], 3)
            self.assertEqual(summary["failed"], 0)
            self.assertEqual(summary["video_route"], "external_video_engine")
            self.assertFalse(summary["fallback_blocked"])
            self.assertTrue(Path(result["outputs"][1]).is_file())

    def test_audio_generated_requires_real_output_files(self):
        flow = AgnoGeneralVideoFlow.__new__(AgnoGeneralVideoFlow)
        flow.state = {}
        self.assertFalse(flow._has_audio_outputs())
        flow.state = {"audio_generation_result": {"outputs": []}}
        self.assertFalse(flow._has_audio_outputs())
        flow.state = {"audio_generation_result": {"outputs": {}}}
        self.assertFalse(flow._has_audio_outputs())
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.wav"
            flow.state = {"audio_generation_result": {"outputs": [str(missing)]}}
            self.assertFalse(flow._has_audio_outputs())
            real = Path(tmp) / "voice.wav"
            real.write_bytes(b"RIFFfake")
            flow.state = {"audio_generation_result": {"outputs": [str(real)]}}
            self.assertTrue(flow._has_audio_outputs())

    def test_scene_contract_accepts_still_image_and_positive_duration(self):
        doc = normalize_storyboard_document({
            "storyboard": [
                {"video_generation_type": "still_image", "duration": 3.0, "image_prompt_chinese": "静帧"},
                {"video_generation_type": "image_to_video", "duration": 6.0, "image_prompt_chinese": "视频"},
            ]
        })
        self.assertTrue(is_still_scene(doc.storyboard[0]))
        self.assertFalse(is_still_scene(doc.storyboard[1]))
        self.assertEqual(doc.storyboard[0].duration, 3.0)
        with self.assertRaises(ValueError):
            SceneContract(video_generation_type="still_image", duration=0)


if __name__ == "__main__":
    unittest.main()
