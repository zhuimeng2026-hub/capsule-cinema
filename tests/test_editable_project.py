import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from src.mcp_server import tools
from src import editable_media as media
from src import editable_project as projects


class EditableProjectTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = ROOT / "output"
        root.mkdir(exist_ok=True)
        temp = self.enterContext(tempfile.TemporaryDirectory(prefix="test-editable-", dir=root))
        self.enterContext(patch.object(tools, "load_env"))
        # Some custom-tool modules call dotenv.load_dotenv() at import time, which
        # can pull a developer's gateway switches into os.environ. Keep the
        # default (official ARK) path under test regardless of local .env.
        self.enterContext(patch.dict(os.environ, {
            "ARK_API_KEY": "",
            "CAPSULE_IMAGE_PROVIDER": "",
            "CAPSULE_VIDEO_PROVIDER": "",
            "MINIMAX_API_KEY": "",
            "MINIMAX_IMAGE_BASE_URL": "",
            "MINIMAX_IMAGE_USE_GATEWAY": "",
            "NEW_API_BASE": "",
            "NEW_API_TOKEN": "",
        }))
        self.enterContext(patch.object(
            media, "run_provider",
            side_effect=lambda workspace, operation, **kwargs: getattr(media, operation)(**kwargs),
        ))
        self.workspace = Path(temp).resolve()
        self.directory = str(self.workspace)
        self.image = self.workspace / "image.png"
        Image.new("RGB", (96, 64), "blue").save(self.image)
        self.storyboard = self.workspace / "storyboard.json"
        self.scenes = [
            {"index": 2, "duration": 1, "image_path": "image.png", "narration": "Second"},
            {"index": 1, "duration": 1, "image_path": str(self.image), "narration": "First"},
        ]
        self.write_storyboard()

    def write_storyboard(self):
        self.storyboard.write_text(json.dumps({"storyboard": self.scenes}), encoding="utf-8")

    async def snapshot(self):
        result = await tools.read_editable_project(self.directory)
        self.assertTrue(result["ok"], result)
        return result["data"]

    async def wait_for_job(self, submission):
        import asyncio

        self.assertTrue(submission["ok"], submission)
        job_id = submission["data"]["job_id"]
        for _ in range(400):
            result = await tools.get_edit_job(self.directory, job_id)
            if result["data"].get("state") not in {"queued", "running"}:
                return result
            await asyncio.sleep(0.03)
        self.fail("Edit job did not finish")

    async def test_snapshot_revision_and_workspace_boundaries(self):
        with tempfile.NamedTemporaryFile(dir=self.workspace.parent, suffix=".png", delete=False) as stream:
            stream.write(self.image.read_bytes())
            outside = Path(stream.name)
        self.addCleanup(outside.unlink)
        self.scenes[0]["image_path"] = str(outside)
        self.write_storyboard()

        project = await self.snapshot()
        self.assertEqual(project["duration_ms"], 2000)
        self.assertEqual([row["id"] for row in project["shots"]], ["scene_01", "scene_02"])
        self.assertEqual([row["text"] for row in project["dialogue"]], ["First", "Second"])
        self.assertEqual(project["assets"], [{"id": "scene_01_image", "kind": "image", "path": "image.png"}])
        self.assertEqual(project["revision"], (await self.snapshot())["revision"])
        self.assertFalse(project["capabilities"]["image_region"]["enabled"])

        self.scenes[1]["narration"] = "Changed"
        self.write_storyboard()
        response = await tools.render_edit_version(self.directory, project["revision"], "stale", [])
        self.assertEqual(response["error"]["code"], "revision_conflict")
        response = await tools.read_editable_project(str(self.workspace.parent.parent))
        self.assertEqual(response["error"]["code"], "invalid_request")

    async def test_reject_invalid_rect_reference_and_unavailable_provider(self):
        project = await self.snapshot()
        edit = {"kind": "image_region", "shot_id": "scene_01", "prompt": "Replace the center"}
        for value in (float("nan"), 2, 0):
            bad = {**edit, "rect": {"x": 0, "y": 0, "width": value, "height": 1}}
            response = await tools.preview_edit(self.directory, project["revision"], "invalid-rect", bad)
            self.assertEqual(response["error"]["code"], "invalid_request")
        edit["rect"] = {"x": 0.25, "y": 0.25, "width": 0.5, "height": 0.5}
        for reference in ("../external.png", str(self.image)):
            response = await tools.preview_edit(
                self.directory, project["revision"], "invalid-path", {**edit, "reference_path": reference}
            )
            self.assertEqual(response["error"]["code"], "invalid_request")
        response = await tools.preview_edit(self.directory, project["revision"], "unavailable", edit)
        self.assertEqual(response["error"]["code"], "provider_unavailable")
        self.assertIn("ARK_API_KEY", response["error"]["message"])

    async def test_repaint_and_video_preview_dependency(self):
        from custom_tools.image_generation.volcengine_image_generator_tool import VolcengineImageGeneratorTool

        project = await self.snapshot()
        edit = {
            "kind": "image_region", "shot_id": "scene_01", "prompt": "Paint red",
            "rect": {"x": 0.25, "y": 0.25, "width": 0.5, "height": 0.5},
        }

        def fake_repaint(**kwargs):
            Image.new("RGB", (48, 32), "red").save(kwargs["output_path"])
            return {"success": True}

        with patch.dict(os.environ, {"ARK_API_KEY": "test-key"}), patch.object(
            VolcengineImageGeneratorTool, "_run", side_effect=fake_repaint,
        ) as provider:
            response = await tools.preview_edit(self.directory, project["revision"], "repaint", edit)
            result = await self.wait_for_job(response)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["data"]["state"], "ready")
            preview_id = result["data"]["preview_id"]
            asset = result["data"]["assets"][0]
            with Image.open(self.workspace / asset["path"]) as output:
                self.assertEqual(output.getpixel((0, 0)), (0, 0, 255))
                self.assertGreater(output.getpixel((48, 32))[0], 240)
            repeat = await tools.preview_edit(self.directory, project["revision"], "repaint", edit)
            self.assertEqual(repeat["data"]["preview_id"], preview_id)
            provider.assert_called_once()

            conflicting = await tools.preview_edit(
                self.directory, project["revision"], "repaint", {**edit, "prompt": "Change"}
            )
            self.assertEqual(conflicting["error"]["code"], "request_id_conflict")
            video_edit = {
                "kind": "video", "shot_id": "scene_01", "mode": "image",
                "prompt": "Animate", "image_preview_id": preview_id,
            }
            with patch.object(projects, "_ffmpeg_available"), patch.object(
                media, "replace_video", side_effect=media.ProviderUnavailable("Provider rejected the request")
            ) as video_provider:
                submission = await tools.preview_edit(self.directory, project["revision"], "video", video_edit)
                failed = await self.wait_for_job(submission)
                self.assertEqual(failed["data"]["state"], "failed")
                self.assertEqual(failed["error"]["code"], "provider_unavailable")
                self.assertEqual(video_provider.call_args.kwargs["image"], self.workspace / asset["path"])

    async def test_local_composite_single_and_batch_no_provider(self):
        # A transparent overlay PNG inside the workspace.
        overlay = self.workspace / "angel.png"
        rgba = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        for x in range(8, 24):
            for y in range(8, 24):
                rgba.putpixel((x, y), (255, 200, 0, 255))
        rgba.save(overlay)
        project = await self.snapshot()
        self.assertTrue(project["capabilities"]["local_composite"]["enabled"])

        single = {
            "kind": "local_composite", "shot_id": "scene_01", "overlay": "angel.png",
            "placement": {"x": 0.5, "y": 0.9, "height": 0.4},
        }
        poll = await self.wait_for_job(
            await tools.preview_edit(self.directory, project["revision"], "local-single", single)
        )
        self.assertEqual(poll["data"]["state"], "ready")
        with Image.open(self.workspace / poll["data"]["assets"][0]["path"]) as out:
            self.assertGreater(out.getpixel((48, 50))[0], 200)  # overlay landed

        batch = {
            "kind": "local_composite", "shot_id": "*",
            "overlay_pool": ["angel.png"],
            "placement": {"x": 0.5, "y": 0.9, "height": 0.4},
        }
        poll = await self.wait_for_job(
            await tools.preview_edit(self.directory, project["revision"], "local-batch", batch)
        )
        self.assertEqual(poll["data"]["state"], "ready")
        self.assertEqual(len(poll["data"]["assets"]), 2)
        self.assertEqual(
            sorted(a["shot_id"] for a in poll["data"]["assets"]), ["scene_01", "scene_02"]
        )

        # Provider must never be called for local edits.
        from src import editable_media as check_media
        with patch.object(check_media, "run_provider", side_effect=AssertionError("paid provider called")):
            rendered = await tools.render_edit_version(
                self.directory, project["revision"], "local-render", [poll["data"]["preview_id"]]
            )
        self.assertTrue(rendered["ok"], rendered)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
    async def test_local_kenburns_single_shot_empty_prompt_no_provider(self):
        project = await self.snapshot()
        self.assertTrue(project["capabilities"]["local_kenburns"]["enabled"])
        edit = {
            "kind": "video", "shot_id": "scene_01",
            "mode": "local_kenburns", "prompt": "",
        }
        with patch.object(media, "run_provider", side_effect=AssertionError("paid provider called")):
            poll = await self.wait_for_job(
                await tools.preview_edit(self.directory, project["revision"], "local-push-in", edit)
            )
            self.assertEqual(poll["data"]["state"], "ready")
            self.assertEqual(poll["data"]["assets"][0]["kind"], "video")
            rendered = await tools.render_edit_version(
                self.directory, project["revision"], "local-push-in-render",
                [poll["data"]["preview_id"]],
            )
        self.assertTrue(rendered["ok"], rendered)
        self.assertTrue(media.video_info(self.workspace / rendered["data"]["assets"][0]["path"]))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
    async def test_voice_captions_preview_and_final_video(self):
        import subprocess
        import wave

        video = self.workspace / "source.mp4"
        media.ffmpeg(
            self.workspace, "-f", "lavfi", "-i", "color=blue:s=96x64:r=30", "-t", "1",
            "-c:v", "libx264", str(video),
        )
        self.scenes[1]["video_path"] = "source.mp4"
        self.write_storyboard()
        original = video.read_bytes()

        def local_test_voice(text, voice_id, output):
            with wave.open(str(output), "wb") as audio:
                audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                audio.writeframes(b"\x00\x10" * 4000)

        voice = {"id": "windows/Test Voice", "label": "Test Voice", "language": "en"}
        with patch.object(media, "voices", return_value=[voice]), patch.object(media, "synthesize", side_effect=local_test_voice):
            project = await self.snapshot()
            edit = {
                "kind": "voice_captions", "language": "en", "voice_id": voice["id"],
                "dialogue": [{"id": "scene_02", "text": "Edited dialogue"}],
            }
            submission = await tools.preview_edit(self.directory, project["revision"], "voice", edit)
            poll = await self.wait_for_job(submission)
            self.assertTrue(poll["ok"], poll)
            audio = self.workspace / poll["data"]["assets"][0]["path"]
            self.assertEqual(poll["data"]["assets"][0]["kind"], "audio")
            self.assertGreaterEqual(projects.probe_duration(audio), 1.99)
            args = (self.directory, project["revision"], "render", [poll["data"]["preview_id"]])
            result = await tools.render_edit_version(*args)
            self.assertTrue(result["ok"], result)
            final = self.workspace / result["data"]["assets"][0]["path"]
            self.assertTrue(media.video_info(final))
            self.assertTrue(media.has_audio(final))
            subtitles = subprocess.check_output(
                ["ffmpeg", "-v", "error", "-i", str(final), "-map", "0:s:0", "-f", "srt", "-"]
            )
            self.assertIn(b"Edited dialogue", subtitles)
            self.assertIn(b"00:00:01,000", subtitles)
            self.assertEqual(result["data"], (await tools.render_edit_version(*args))["data"])
            self.assertEqual(video.read_bytes(), original)
            self.assertEqual(project["revision"], (await self.snapshot())["revision"])


if __name__ == "__main__":
    unittest.main()
