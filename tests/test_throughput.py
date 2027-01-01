import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from processing import monitor
from processing.throughput import StageRate
from scripts.processing_jobs import rebuild_history


class ThroughputTests(unittest.TestCase):
    def test_rate_uses_changes_and_resets_between_stages(self):
        estimate = StageRate()
        estimate.observe("Learner entries", 640, 500, 0)
        estimate.observe("Learner entries", 640, 500, 300)
        self.assertIsNone(estimate.message(300))
        estimate.observe("Learner entries", 640, 520, 600)
        self.assertEqual(
            estimate.message(600), "About 1h left in this stage · 120 entries/hour"
        )
        estimate.observe("Learner entries", 640, 520, 700)
        self.assertEqual(estimate.message(700), estimate.message(600))
        self.assertIn("fresh progress", estimate.message(2500))
        estimate.observe("Expression checks", 640, 530, 800)
        self.assertIsNone(estimate.message(800))
        estimate.observe("Expression checks", 640, 531, 810)
        self.assertIsNone(estimate.message(810))
        estimate.observe("Expression checks", 640, 539, 890)
        self.assertIn("360 batches/hour", estimate.message(890))
        estimate.observe("Expression checks", 640, 10, 900)
        self.assertIsNone(estimate.message(900))

    def test_speed_adapts_to_last_hour(self):
        speed = StageRate()
        for t, count in [(0, 0), (1800, 200), (3600, 220), (5400, 240)]:
            speed.observe("Learner entries", 280, count, t)
        self.assertEqual(
            speed.message(5400), "About 1h left in this stage · 40 entries/hour"
        )

    def test_old_worker_can_show_eta_on_first_poll(self):
        text, points = rebuild_history(
            "2027-01-01T03:00:00.000123456Z full · 5580 entries · ai/example\n"
            "2027-01-01T03:09:12.000000000Z private message\n"
            "2027-01-01T03:12:00.000000000Z 20/5580 · 81 calls · 0 reused\n"
        )
        self.assertIn("20/5580", text)
        self.assertEqual(len(points), 2)
        with tempfile.TemporaryDirectory() as root, patch.dict(
            os.environ, RUSLEX_STATUS_DIR=root
        ), patch.object(monitor, "_record", None), patch.object(
            monitor.time, "time", return_value=points[-1][0] + 10
        ):
            monitor.start("legacy", {"processing": "Learner senses"})
            for _ in range(2):
                monitor.publish(
                    stage="Learner entries",
                    total=5580,
                    completed=20,
                    checkpoints=points,
                )
                row = json.loads((Path(root) / "legacy.json").read_text())
                self.assertEqual(
                    row["next"], "About 2d 8h left in this stage · 100 entries/hour"
                )
        _, next_points = rebuild_history(
            "2027-01-01T03:12:00Z 20/5580 · 81 calls · 0 reused\n"
            "2027-01-01T04:12:00Z Checking 4 expression batches…\n"
        )
        self.assertEqual([n for _, n in next_points], [0])

    def test_live_estimate_respects_cooldowns_messages_and_completion(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(
            os.environ, RUSLEX_STATUS_DIR=root
        ), patch.object(monitor, "_record", None), patch.object(
            monitor.time, "time", return_value=0
        ) as clock:

            def message():
                return json.loads((Path(root) / "live.json").read_text())["next"]

            monitor.start("live", {"processing": "Proofreading"})
            monitor.stage("Proofreading pages", 100, 10)
            clock.return_value = 60
            monitor.publish(completed=20)
            self.assertIn("600 pages/hour", message())
            monitor.publish(state="waiting", next="Cooling down")
            self.assertEqual(message(), "Cooling down")
            clock.return_value = 3660
            monitor.publish(state="running", next=None)
            self.assertIn("Estimating", message())
            clock.return_value = 3720
            monitor.publish(completed=25)
            self.assertIn("300 pages/hour", message())
            monitor.publish(completed=100)
            self.assertIsNone(message())
            monitor.finish(0)
            self.assertNotIn("hour", message())

    def test_restarted_rebuild_uses_fresh_work_and_safe_history(self):
        events = []
        _, points = rebuild_history(
            "2027-01-01T03:00:00.001Z full · 5580 entries · private-model\n"
            "2027-01-01T03:00:04Z 20/5580 · 0 calls · 20 reused\n"
            "2027-01-01T03:00:06Z 40/5580 · 0 calls · 40 reused\n"
            "2027-01-01T03:00:07Z private content\n"
            "2027-01-01T03:10:06Z 60/5580 · 98 calls · 40 reused\n",
            events=events,
        )
        self.assertEqual([n for _, n in points], [40, 60])
        self.assertNotIn("private", json.dumps(events))
        self.assertIn("98 calls · 40 reused", events[-1]["message"])
        with tempfile.TemporaryDirectory() as root, patch.dict(
            os.environ, RUSLEX_STATUS_DIR=root
        ), patch.object(monitor, "_record", None), patch.object(
            monitor.time, "time", return_value=points[-1][0] + 2
        ):
            monitor.start("two", {"processing": "Rebuild"})
            monitor.publish(
                workers=2,
                stage="Learner entries",
                completed=60,
                total=5580,
                checkpoints=points,
                events=events,
            )
            row = json.loads((Path(root) / "two.json").read_text())
            self.assertIn("120 entries/hour · 2 workers", row["next"])
            self.assertEqual(row["events"], events)

    def test_server_usage_samples_and_missing_procfs(self):
        with tempfile.TemporaryDirectory() as root:
            proc = Path(root)
            load = monitor.HostLoad(proc)
            self.assertEqual(load.read(0), "")
            (proc / "stat").write_text("cpu  50 0 50 100 0 0 0 0 0 0\n")
            (proc / "meminfo").write_text(
                "MemAvailable: 464896 kB\nSwapFree: 1656832 kB\nSwapTotal: 2097152 kB\n"
            )
            initial = load.read(10)
            self.assertIn("454 MiB RAM available", initial)
            self.assertIn("430 MiB swap used", initial)
            self.assertNotIn("CPU", initial)
            (proc / "stat").write_text("cpu  120 0 70 110 0 0 0 0 0 0\n")
            self.assertEqual(load.read(11), initial)
            self.assertIn("Host CPU 90%", load.read(20))
            (proc / "stat").unlink()
            self.assertEqual(load.read(30), "")
