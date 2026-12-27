"""The resolution tier travels from the flow to the engine call."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from src.runtime.general_video_crew.video_generator import VideoGenerator  # noqa: E402
from src.video_generation_config import resolve_video_resolution  # noqa: E402


class _Batch:
    def __init__(self):
        self.calls = []

    def _run(self, **kwargs):
        self.calls.append(kwargs)
        outputs = {}
        for scene in kwargs.get("scenes") or []:
            index = scene.get("index")
            path = Path(kwargs["output_dir"]) / f"scene_{index}.mp4"
            path.write_bytes(b"ftyp")
            outputs[index] = str(path)
        return {"outputs": outputs}


class VideoResolutionPassthroughTest(unittest.TestCase):
    def test_capsule_params_resolution_is_resolved(self):
        self.assertEqual(
            resolve_video_resolution(None, {"video_resolution": "480P"}, {}), "480P"
        )
        self.assertEqual(resolve_video_resolution(None, {}, {}), "")

    def test_resolution_reaches_the_batch_tool(self):
        with tempfile.TemporaryDirectory(prefix="test-vg-res-") as tmp:
            root = Path(tmp)
            image = root / "scene_00.png"
            image.write_bytes(b"png")
            videos = root / "videos"
            videos.mkdir()
            generator = VideoGenerator()
            batch = _Batch()
            generator.video_batch_tool = batch
            generator._generate_video_batch(
                scene_list=[(0, {"duration": 6, "description": "a city commute"})],
                image_outputs={0: str(image)},
                output_dir=str(videos),
                engine="gateway-minimax-h3",
                resolution="480P",
            )
        self.assertTrue(batch.calls)
        self.assertEqual(batch.calls[0]["resolution"], "480P")

    def test_absent_resolution_is_not_forwarded(self):
        with tempfile.TemporaryDirectory(prefix="test-vg-nores-") as tmp:
            root = Path(tmp)
            image = root / "scene_00.png"
            image.write_bytes(b"png")
            videos = root / "videos"
            videos.mkdir()
            generator = VideoGenerator()
            batch = _Batch()
            generator.video_batch_tool = batch
            generator._generate_video_batch(
                scene_list=[(0, {"duration": 6, "description": "a city commute"})],
                image_outputs={0: str(image)},
                output_dir=str(videos),
                engine="gateway-minimax-h3",
            )
        self.assertTrue(batch.calls)
        self.assertNotIn("resolution", batch.calls[0])

    def test_flow_reads_the_tier_from_its_state(self):
        # The flow hands the tier to the generator; the studio catalog decides
        # the tier when the server does not pin one.
        from video_workflows.general_video import flow as flow_module

        source = (ROOT / "lib" / "video_workflows" / "general_video" / "flow.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("resolution=self.state.get('video_resolution') or None", source)
        self.assertIn("'video_resolution': kwargs.get('video_resolution') or None", source)
        self.assertTrue(hasattr(flow_module, "AgnoGeneralVideoCrew"))


if __name__ == "__main__":
    unittest.main()
