"""Handoff schema version negotiation (G3).

rea-video and Capsule Cinema ship as independent distributions, each with its
own HANDOFF_SCHEMA constant. load_handoff must accept the known version set and
the rea-video-side `schema_compat` declaration, and only reject truly unknown
versions. Kept dependency-light: cv2/numpy are irrelevant to schema parsing.
"""
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

# remake_assembly imports cv2/numpy at module scope for the assembly math, but
# schema negotiation needs neither. Stub them so this unit test runs anywhere.
if "cv2" not in sys.modules:
    try:
        import cv2  # noqa: F401
    except ImportError:
        sys.modules["cv2"] = types.ModuleType("cv2")
if "numpy" not in sys.modules:
    try:
        import numpy  # noqa: F401
    except ImportError:
        np = types.ModuleType("numpy")
        np.ndarray = object
        sys.modules["numpy"] = np

from src import remake_assembly as ra  # noqa: E402

REA_VIDEO_SCHEMA = "rea_video.remake_handoff.v1"  # the string rea-video writes today


class HandoffSchemaTest(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory(prefix="test-handoff-schema-"))
        self.root = Path(self.temp)

    def write(self, data):
        rdir = self.root / "remake"
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / "handoff.json").write_text(json.dumps(data), encoding="utf-8")

    def test_rea_video_schema_string_is_accepted(self):
        # Known version written by rea-video must not be flagged as drift.
        self.write({"schema": REA_VIDEO_SCHEMA, "shots": []})
        self.assertEqual(ra.load_handoff(self.root)["schema"], REA_VIDEO_SCHEMA)

    def test_all_known_versions_accepted(self):
        for schema in ra.KNOWN_HANDOFF_SCHEMAS:
            with self.subTest(schema=schema):
                self.write({"schema": schema})
                self.assertEqual(ra.load_handoff(self.root)["schema"], schema)

    def test_schema_compat_object_is_honoured(self):
        # A newer writer declaring compatibility with a known version passes.
        self.write({"schema": "rea_video.remake_handoff.v3",
                    "schema_compat": {"schema": REA_VIDEO_SCHEMA}})
        self.assertEqual(ra.load_handoff(self.root)["schema"], "rea_video.remake_handoff.v3")

    def test_schema_compat_string_is_honoured(self):
        self.write({"schema": "rea_video.remake_handoff.v3",
                    "schema_compat": REA_VIDEO_SCHEMA})
        self.assertEqual(ra.load_handoff(self.root)["schema"], "rea_video.remake_handoff.v3")

    def test_schema_compat_list_is_honoured(self):
        self.write({"schema": "rea_video.remake_handoff.v3",
                    "schema_compat": [REA_VIDEO_SCHEMA]})
        self.assertEqual(ra.load_handoff(self.root)["schema"], "rea_video.remake_handoff.v3")

    def test_unknown_version_rejected_with_both_sources(self):
        self.write({"schema": "rea_video.remake_handoff.v99"})
        with self.assertRaises(ra.AssemblyError) as ctx:
            ra.load_handoff(self.root)
        message = str(ctx.exception)
        self.assertIn("v99", message)
        # D2: both sides' constant sources are printed for drift diagnosis.
        self.assertIn("lib/src/remake_assembly.py", message)
        self.assertIn("rea_video/integrations/capsule_cinema.py", message)


if __name__ == "__main__":
    unittest.main()
