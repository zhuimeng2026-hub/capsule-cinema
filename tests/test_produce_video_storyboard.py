"""produce_video storyboard_path validation and passthrough (B3/B4/B5)."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from src.mcp_server import tools  # noqa: E402
from src.contracts.locked_storyboard import MAX_LOCKED_STORYBOARD_BYTES  # noqa: E402


class ProduceVideoStoryboardTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory(prefix="test-pv-storyboard-"))
        self.dir = Path(self.temp)
        self.enterContext(patch.object(tools, "load_env"))

    async def call(self, path, **overrides):
        kwargs = dict(requirements="a cat cooking", storyboard_path=path, **overrides)
        return await tools.produce_video(**kwargs)

    async def test_missing_file_is_invalid_argument(self):
        result = await self.call(str(self.dir / "missing.json"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["issues"][0]["code"], "invalid_request")
        self.assertIn("does not exist", result["error"])

    async def test_non_json_file_is_invalid_argument(self):
        txt = self.dir / "board.txt"
        txt.write_text("{}", encoding="utf-8")
        result = await self.call(str(txt))
        self.assertFalse(result["ok"])
        self.assertIn("JSON file", result["error"])

    async def test_oversized_file_is_invalid_argument(self):
        big = self.dir / "big.json"
        with big.open("wb") as f:
            f.truncate(MAX_LOCKED_STORYBOARD_BYTES + 1)
        result = await self.call(str(big))
        self.assertFalse(result["ok"])
        self.assertIn("5 MiB", result["error"])

    async def test_valid_path_is_passed_to_run_video(self):
        board = self.dir / "board.json"
        board.write_text("{}", encoding="utf-8")
        captured = {}

        async def fake_run(args, *, timeout):
            captured["args"] = args
            return tools.CommandResult(ok=True, returncode=0, stdout=json.dumps(
                {"ok": True, "status": "ok", "data": {"workspace_dir": ""}, "issues": []}), stderr="")

        with patch.object(tools, "run_command_async", side_effect=fake_run):
            result = await self.call(str(board))
        self.assertTrue(result["ok"], result)
        args = captured["args"]
        self.assertIn("--storyboard_path", args)
        self.assertEqual(args[args.index("--storyboard_path") + 1], str(board.resolve()))

    async def test_no_storyboard_path_adds_no_flag(self):
        captured = {}

        async def fake_run(args, *, timeout):
            captured["args"] = args
            return tools.CommandResult(ok=True, returncode=0, stdout=json.dumps(
                {"ok": True, "status": "ok", "data": {}, "issues": []}), stderr="")

        with patch.object(tools, "run_command_async", side_effect=fake_run):
            await tools.produce_video(requirements="a cat cooking")
        self.assertNotIn("--storyboard_path", captured["args"])




class ResolveVideoEngineTest(unittest.TestCase):
    def test_capsule_params_is_used_when_cli_omits_engine(self):
        from src.video_generation_config import resolve_video_engine

        self.assertEqual(
            resolve_video_engine(None, {"video_engine": "gateway-minimax-h3"}, {}),
            "gateway-minimax-h3",
        )

    def test_cli_engine_overrides_capsule_params(self):
        from src.video_generation_config import resolve_video_engine

        self.assertEqual(
            resolve_video_engine(
                "gateway-minimax-hailuo-2.3",
                {"video_engine": "gateway-minimax-h3"},
                {"video_engine": "gateway-seedance2.0"},
            ),
            "gateway-minimax-hailuo-2.3",
        )

    def test_capsule_params_overrides_capsule_defaults(self):
        from src.video_generation_config import resolve_video_engine

        self.assertEqual(
            resolve_video_engine(
                None,
                {"video_engine": "gateway-minimax-h3"},
                {"video_engine": "gateway-seedance2.0"},
            ),
            "gateway-minimax-h3",
        )

    def test_capsule_defaults_kept_when_capsule_params_omits_engine(self):
        from src.video_generation_config import resolve_video_engine

        self.assertEqual(
            resolve_video_engine(
                None,
                {"image_engine": "minimax-image-01"},
                {"video_engine": "gateway-minimax-hailuo-2.3"},
            ),
            "gateway-minimax-hailuo-2.3",
        )

    def test_blank_or_non_string_values_fall_back(self):
        from src.video_generation_config import resolve_video_engine

        self.assertEqual(
            resolve_video_engine(
                "  ",
                {"video_engine": "  "},
                {"video_engine": "gateway-minimax-h3"},
            ),
            "gateway-minimax-h3",
        )
        self.assertEqual(
            resolve_video_engine(None, {"video_engine": 123}, {"video_engine": ""}),
            "",
        )
        self.assertEqual(resolve_video_engine(None, None, None), "")


class RunVideoEngineKwargsTest(unittest.TestCase):
    """Run run_video.main() with the flow stubbed to inspect forwarded kwargs."""

    def invoke(self, extra_args):
        import contextlib
        import io
        import sys

        scripts = str(ROOT / "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import run_video

        captured = {}

        def fake_flow(**kwargs):
            captured.update(kwargs)
            return {"success": True, "workspace_dir": ""}

        argv = [
            "run_video.py",
            "--user_requirements",
            "a cat",
            "--storyboard_only",
            *extra_args,
        ]
        out = io.StringIO()
        with patch.object(sys, "argv", argv):
            with patch(
                "video_workflows.general_video.flow.run_general_video_flow",
                side_effect=fake_flow,
            ):
                with contextlib.redirect_stdout(out):
                    run_video.main()
        self.assertIn("run_status", json.loads(out.getvalue()))
        return captured

    def test_capsule_params_video_engine_reaches_kwargs(self):
        captured = self.invoke(
            [
                "--capsule_params_json",
                json.dumps({"video_engine": "gateway-minimax-h3"}),
            ]
        )
        self.assertEqual(captured.get("video_engine"), "gateway-minimax-h3")

    def test_cli_engine_still_wins_over_capsule_params(self):
        captured = self.invoke(
            [
                "--video_engine",
                "gateway-minimax-hailuo-2.3",
                "--capsule_params_json",
                json.dumps({"video_engine": "gateway-minimax-h3"}),
            ]
        )
        self.assertEqual(captured.get("video_engine"), "gateway-minimax-hailuo-2.3")


if __name__ == "__main__":
    unittest.main()
