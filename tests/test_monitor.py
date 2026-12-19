import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from processing import monitor


class MonitorTests(unittest.TestCase):
    def test_partial_success_is_paused_and_log_is_bounded(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(
            os.environ, RUSLEX_STATUS_DIR=root
        ), patch.object(monitor, "_record", None):
            monitor.start(
                "test-run",
                {
                    "processing": "Evidence audit",
                    "workspace": "audit-v1",
                    "model": "synthetic/model",
                },
            )
            monitor.publish(total=10, completed=4)
            for index in range(40):
                monitor.event(str(index) * 300)
            monitor.finish(0)
            result = json.loads((Path(root) / "test-run.json").read_text())
            self.assertEqual(result["state"], "paused")
            self.assertIn("Resume", result["next"])
            self.assertEqual(len(result["events"]), 30)
            self.assertLessEqual(len(result["events"][0]["message"]), 250)
            monitor.publish(completed=10)
            monitor.finish(0)
            self.assertEqual(
                json.loads((Path(root) / "test-run.json").read_text())["state"],
                "completed",
            )

    def test_failure_does_not_erase_saved_progress(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(
            os.environ, RUSLEX_STATUS_DIR=root
        ), patch.object(monitor, "_record", None):
            monitor.start("failure", {"processing": "Example audit"})
            monitor.publish(total=10, completed=7, retry_at=99999)
            monitor.finish(1)
            result = json.loads((Path(root) / "failure.json").read_text())
            self.assertEqual(result["state"], "failed")
            self.assertEqual(result["completed"], 7)
            self.assertIsNone(result["retry_at"])
