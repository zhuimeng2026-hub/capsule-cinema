"""Delivery status of run_video when the release checkpoint is needs_review."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for path in (SCRIPTS, ROOT / "lib"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
import run_video  # noqa: E402


class ApplyPostRunDeliveryStatusTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="test-run-video-delivery-")
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.checkpoint = self.dir / "release_checkpoint.json"

    def write_checkpoint(self, status):
        self.checkpoint.write_text(json.dumps({"status": status}), encoding="utf-8")

    def base_result(self, **overrides):
        result = {
            "success": True,
            "final_video": str(self.dir / "final.mp4"),
            "edit_plan_validation_ok": True,
            "local_video_qa_ok": True,
            "release_checkpoint_path": str(self.checkpoint),
        }
        result.update(overrides)
        return result

    def test_needs_review_keeps_the_video_deliverable(self):
        self.write_checkpoint("needs_review")
        result = run_video.apply_post_run_delivery_status(self.base_result())
        self.assertTrue(result["deliverable"])
        self.assertEqual(result["run_status"], "deliverable")
        self.assertEqual(result["qa_blockers"], [])
        self.assertEqual(result["release_checkpoint_status"], "needs_review")
        self.assertTrue(result["release_review_required"])

    def test_pass_checkpoint_is_clean_delivery(self):
        self.write_checkpoint("pass")
        result = run_video.apply_post_run_delivery_status(self.base_result())
        self.assertTrue(result["deliverable"])
        self.assertFalse(result["release_review_required"])
        self.assertEqual(result["qa_blockers"], [])

    def test_blocked_checkpoint_blocks_delivery(self):
        self.write_checkpoint("blocked")
        result = run_video.apply_post_run_delivery_status(self.base_result())
        self.assertFalse(result["deliverable"])
        self.assertEqual(result["run_status"], "generated_but_failed_qa")
        self.assertEqual(result["qa_blockers"], ["release_checkpoint_blocked"])
        self.assertFalse(result["release_review_required"])

    def test_missing_qa_evidence_blocks_delivery_even_on_needs_review(self):
        self.write_checkpoint("needs_review")
        result = run_video.apply_post_run_delivery_status(
            self.base_result(
                final_video="",
                edit_plan_validation_ok=False,
                local_video_qa_ok=None,
            )
        )
        self.assertFalse(result["deliverable"])
        self.assertEqual(result["run_status"], "generated_but_failed_qa")
        self.assertEqual(
            result["qa_blockers"],
            [
                "edit_plan_validation_failed",
                "final_video_missing",
                "local_video_qa_failed",
            ],
        )

    def test_generation_failure_and_storyboard_only_are_not_deliverable(self):
        failed = run_video.apply_post_run_delivery_status({"success": False})
        self.assertFalse(failed["deliverable"])
        self.assertEqual(failed["run_status"], "generation_failed")
        preview = run_video.apply_post_run_delivery_status(
            {"success": True}, storyboarding_only=True
        )
        self.assertFalse(preview["deliverable"])
        self.assertEqual(preview["run_status"], "storyboard_only")


if __name__ == "__main__":
    unittest.main()
