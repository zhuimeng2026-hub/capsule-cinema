"""Finding the shots that show a product, by looking at them.

The detector asks a vision model about each shot's first frame. These tests
cover the parts that decide what comes back: reading the answer, choosing
which shots to look at, and refusing to guess when the model is unsure.

No paid call is made here: the gateway is stubbed.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

from src import product_shots as ps  # noqa: E402
from src import remake_reference as rr  # noqa: E402


class ParseAnswerTest(unittest.TestCase):
    """The answer is JSON, but a model may dress it up first."""

    def test_plain_json(self):
        self.assertEqual(ps._parse('{"has_product": true}'), {"has_product": True})

    def test_json_in_a_code_fence(self):
        answer = ps._parse('```json\n{"has_product": false}\n```')
        self.assertEqual(answer, {"has_product": False})

    def test_json_wrapped_in_prose(self):
        answer = ps._parse('Sure! Here you go: {"has_product": true} — hope that helps.')
        self.assertEqual(answer, {"has_product": True})

    def test_prose_without_json_is_an_error(self):
        with self.assertRaises(ps.ProductVisionError):
            ps._parse("I cannot tell what is in this picture.")

    def test_an_empty_answer_is_an_error(self):
        with self.assertRaises(ps.ProductVisionError):
            ps._parse("")


class GatewayTest(unittest.TestCase):
    """The gateway is optional: without it the shots are simply not known."""

    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory(prefix="test-product-gateway-"))
        self.picture = Path(self.temp) / "shot.jpg"
        self.picture.write_bytes(b"not-really-a-jpeg")

    def test_not_configured_without_credentials(self):
        with patch.dict(os.environ, {"NEW_API_BASE": "", "NEW_API_TOKEN": ""}, clear=False):
            self.assertFalse(ps.configured())

    def test_base_without_the_version_suffix(self):
        with patch.dict(os.environ, {"NEW_API_BASE": "https://gateway.example:8443/", "NEW_API_TOKEN": "t"}, clear=False):
            self.assertEqual(ps.gateway_base(), "https://gateway.example:8443")

    def test_base_with_the_version_suffix_is_accepted(self):
        with patch.dict(os.environ, {"NEW_API_BASE": "https://gateway.example:8443/v1", "NEW_API_TOKEN": "t"}, clear=False):
            self.assertEqual(ps.gateway_base(), "https://gateway.example:8443")

    def test_a_missing_picture_is_an_error(self):
        with patch.dict(os.environ, {"NEW_API_BASE": "https://g.example", "NEW_API_TOKEN": "t"}, clear=False):
            with self.assertRaises(ps.ProductVisionError):
                ps.ask_about_image(Path(self.temp) / "gone.jpg")


class FindProductShotsTest(unittest.TestCase):
    """Which shots come back, and which are left out."""

    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory(prefix="test-product-shots-"))
        self.dir = Path(self.temp)
        self.pictures = {}
        for number in (1, 2, 3):
            path = self.dir / f"shot_{number}.jpg"
            path.write_bytes(f"picture-{number}".encode())
            self.pictures[number] = path

    def shots(self, *numbers):
        return [
            {"shot": number, "frames": {"first": str(self.pictures[number])}}
            for number in numbers
        ]

    def judge(self, answers):
        """Answer each picture by its number, read off the file name."""
        def _judge(picture, overlays=""):
            number = int(Path(picture).stem.split("_")[-1])
            return answers.get(number)

        return _judge

    def test_only_confident_answers_are_kept(self):
        answers = {
            1: {"has_product": True, "product_desc": "a bag", "confidence": 0.9},
            2: {"has_product": True, "product_desc": "a lamp", "confidence": 0.3},
            3: {"has_product": False, "product_desc": "", "confidence": 0.95},
        }
        with patch.object(ps, "_judge", side_effect=self.judge(answers)):
            found = ps.find_product_shots(self.shots(1, 2, 3))
        self.assertEqual([item["shot"] for item in found], [1])
        self.assertEqual(found[0]["product_desc"], "a bag")

    def test_a_shot_the_model_cannot_judge_is_left_out(self):
        answers = {
            1: {"has_product": True, "product_desc": "a bag", "confidence": 0.9},
            2: None,
        }
        with patch.object(ps, "_judge", side_effect=self.judge(answers)):
            found = ps.find_product_shots(self.shots(1, 2))
        self.assertEqual([item["shot"] for item in found], [1])

    def test_a_missing_confidence_counts_as_no_confidence(self):
        answers = {1: {"has_product": True, "product_desc": "a bag"}}
        with patch.object(ps, "_judge", side_effect=self.judge(answers)):
            found = ps.find_product_shots(self.shots(1))
        self.assertEqual(found, [])

    def test_a_shot_without_a_frame_is_not_asked_about(self):
        asked = []

        def _judge(picture, overlays=""):
            asked.append(picture)
            return None

        with patch.object(ps, "_judge", side_effect=_judge):
            found = ps.find_product_shots([{"shot": 9, "frames": {}}])
        self.assertEqual(found, [])
        self.assertEqual(asked, [])

    def test_the_overlay_layers_are_told_to_the_model(self):
        seen = {}

        def _judge(picture, overlays=""):
            seen["overlays"] = overlays
            return None

        shots = self.shots(1)
        shots[0]["overlays"] = ["logo", "subtitle"]
        with patch.object(ps, "_judge", side_effect=_judge):
            ps.find_product_shots(shots)
        self.assertIn("logo", seen["overlays"])
        self.assertIn("subtitle", seen["overlays"])


class BindProductToSheetTest(unittest.TestCase):
    """The product lands on the shots that show one."""

    def sheet(self, count=3):
        return {
            "shots": [
                {"shot": number, "material_text": ""} for number in range(1, count + 1)
            ],
        }

    def test_the_named_shots_are_bound(self):
        sheet = self.sheet()
        product = {"name": "a bag", "selling_points": ["light"], "images": ["D:/bag.jpg"]}
        detected = [{"shot": 2, "confidence": 0.9, "product_desc": "a bag"}]
        out = rr.apply_product_to_sheet(sheet, product, detected)
        self.assertEqual(out["product"]["shots"], [2])
        needs = out["shots"][1]["needs_user_material"]
        self.assertEqual(needs[0]["kind"], "product_photo")
        self.assertEqual(needs[0]["detected"]["confidence"], 0.9)

    def test_both_signals_count(self):
        sheet = self.sheet()
        product = {"name": "a bag", "selling_points": [], "images": []}
        # The material text names shot 1, the model names shot 3. Each
        # signal catches what the other misses, so both are in.
        sheet["shots"][0]["material_text"] = "需要商品参考图"
        detected = [{"shot": 3, "confidence": 0.9, "product_desc": "a bag"}]
        out = rr.apply_product_to_sheet(sheet, product, detected)
        self.assertEqual(out["product"]["shots"], [1, 3])
        # The model named one is marked with what it saw; the text one is not.
        self.assertIn("detected", out["shots"][2]["needs_user_material"][0])
        self.assertNotIn("detected", out["shots"][0]["needs_user_material"][0])

    def test_the_detected_list_only_names_shots_the_sheet_has(self):
        sheet = self.sheet(count=3)
        product = {"name": "a bag", "selling_points": [], "images": []}
        # Shot 9 is not in this breakdown.
        detected = [{"shot": 3, "confidence": 0.9, "product_desc": "a bag"},
                    {"shot": 9, "confidence": 0.8, "product_desc": "a bag"}]
        out = rr.apply_product_to_sheet(sheet, product, detected)
        self.assertEqual(out["product"]["shots"], [3])
        self.assertEqual([item["shot"] for item in out["product"]["detected"]], [3])

    def test_the_material_text_is_the_fallback(self):
        sheet = self.sheet()
        sheet["shots"][0]["material_text"] = "需要商品参考图"
        product = {"name": "a bag", "selling_points": [], "images": []}
        out = rr.apply_product_to_sheet(sheet, product, [])
        self.assertEqual(out["product"]["shots"], [1])

    def test_a_sheet_without_shots_is_left_alone(self):
        out = rr.apply_product_to_sheet({}, {"name": "x", "images": []}, [])
        self.assertNotIn("product", out)


if __name__ == "__main__":
    unittest.main()
