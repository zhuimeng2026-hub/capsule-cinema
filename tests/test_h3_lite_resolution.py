"""Per-model resolution tiers for the H3 family and the gateway default fix."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from local_channels import minimax_h3_gateway_video as h3gw  # noqa: E402
from src.video_engines import get_engine_spec  # noqa: E402


class H3PerModelResolutionTest(unittest.TestCase):
    def test_catalog_exposes_per_model_tiers(self):
        spec = get_engine_spec("gateway-minimax-h3")
        self.assertEqual(spec.resolutions_for_model("MiniMax-H3-Lite"), ("480P", "768P"))
        self.assertEqual(spec.resolutions_for_model("MiniMax-H3-Max"), ("480P", "768P"))
        self.assertEqual(spec.resolutions_for_model("MiniMax-H3"), ("768P", "2K"))

    def test_default_resolution_follows_the_model_not_the_engine_union(self):
        spec = get_engine_spec("gateway-minimax-h3")
        self.assertEqual(spec.default_resolution_for_model("MiniMax-H3-Lite"), "480P")
        self.assertEqual(spec.default_resolution_for_model("MiniMax-H3-Max"), "480P")
        self.assertEqual(spec.default_resolution_for_model("MiniMax-H3"), "2K")

    def test_h3_lite_defaults_to_480p_instead_of_2k(self):
        calls = []

        def fake_generate(**kwargs):
            calls.append(kwargs)
            return {
                "task_id": "task_lite",
                "task": {"model": kwargs["model"], "usage": {}},
                "output_path": str(kwargs["destination"]),
            }

        with tempfile.TemporaryDirectory(prefix="_test-h3-lite-", dir=ROOT / "output") as tmp:
            env = {"NEW_API_H3_ALLOWED_MODELS": "MiniMax-H3-Lite"}
            with patch.dict(os.environ, env, clear=False), patch.object(
                h3gw, "generate_h3_video", fake_generate
            ):
                tool = h3gw.NewApiMinimaxH3GatewayVideoGeneratorTool()
                result = tool._run(
                    prompt="a city commute",
                    output_dir=tmp,
                    model="MiniMax-H3-Lite",
                    generation_type="text_to_video",
                    aspect_ratio="9:16",
                    duration=6,
                )
        self.assertTrue(result.get("success"), result)
        self.assertEqual(calls[0]["resolution"], "480P")
        self.assertEqual(calls[0]["model"], "MiniMax-H3-Lite")

    def test_explicit_resolution_is_kept(self):
        calls = []

        def fake_generate(**kwargs):
            calls.append(kwargs)
            return {
                "task_id": "task_explicit",
                "task": {"model": kwargs["model"], "usage": {}},
                "output_path": str(kwargs["destination"]),
            }

        with tempfile.TemporaryDirectory(prefix="_test-h3-explicit-", dir=ROOT / "output") as tmp:
            env = {"NEW_API_H3_ALLOWED_MODELS": "MiniMax-H3-Lite"}
            with patch.dict(os.environ, env, clear=False), patch.object(
                h3gw, "generate_h3_video", fake_generate
            ):
                tool = h3gw.NewApiMinimaxH3GatewayVideoGeneratorTool()
                result = tool._run(
                    prompt="a city commute",
                    output_dir=tmp,
                    model="MiniMax-H3-Lite",
                    generation_type="text_to_video",
                    aspect_ratio="9:16",
                    resolution="768P",
                    duration=6,
                )
        self.assertTrue(result.get("success"), result)
        self.assertEqual(calls[0]["resolution"], "768P")

    def test_resolution_owned_by_another_model_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="_test-h3-reject-", dir=ROOT / "output") as tmp:
            env = {"NEW_API_H3_ALLOWED_MODELS": "MiniMax-H3-Lite"}
            with patch.dict(os.environ, env, clear=False):
                tool = h3gw.NewApiMinimaxH3GatewayVideoGeneratorTool()
                result = tool._run(
                    prompt="a city commute",
                    output_dir=tmp,
                    model="MiniMax-H3-Lite",
                    generation_type="text_to_video",
                    aspect_ratio="9:16",
                    resolution="2K",
                    duration=6,
                )
        self.assertFalse(result.get("success"))
        self.assertIn("480P, 768P", str(result.get("error")))

    def test_supported_model_list_comes_from_the_catalog(self):
        models = h3gw.h3_models()
        self.assertIn("MiniMax-H3-Lite", models)
        self.assertIn("MiniMax-H3", models)

    def test_model_outside_the_catalog_is_refused(self):
        with self.assertRaises(h3gw.H3GatewayUnavailableError):
            h3gw.require_h3_gateway_model("MiniMax-H3-Unknown")


if __name__ == "__main__":
    unittest.main()
