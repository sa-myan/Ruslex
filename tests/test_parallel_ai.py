"""Bounded parallel AI scheduler: safety and resumption without network."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from processing.parallel import process_batches


class ParallelSchedulerTests(unittest.TestCase):
    def test_rejects_invalid_worker_counts(self):
        for workers in (0, 4, -1, 2.5, True):
            with self.subTest(workers=workers), self.assertRaises(ValueError):
                process_batches([1], workers=workers, produce=lambda x: x,
                                save=lambda task, result: None)

    def test_opt_in_parallelism_uses_multiple_threads_but_serial_saves(self):
        started = threading.Barrier(3, timeout=5)
        writer = threading.Lock()
        saved = []
        writing = False

        def produce(task):
            started.wait()
            return task * 10

        def save(task, result):
            nonlocal writing
            with writer:
                self.assertFalse(writing)
                writing = True
                saved.append((task, result))
                writing = False

        count = process_batches([1, 2, 3], workers=3,
                                produce=produce, save=save)
        self.assertEqual(count, 3)
        self.assertEqual(sorted(saved), [(1, 10), (2, 20), (3, 30)])

    def test_ordered_saves_follow_input_not_completion_order(self):
        import time
        saved = []
        def produce(task):
            if task == 1:
                time.sleep(0.035)
            return task
        process_batches([1, 2, 3], workers=3, produce=produce,
                        save=lambda task, result: saved.append(task),
                        ordered_saves=True)
        self.assertEqual(saved, [1, 2, 3])

    def test_ordered_failure_never_applies_later_batch(self):
        import time
        saved = []
        def produce(task):
            if task == 1:
                time.sleep(0.025)
            if task == 2:
                raise RuntimeError("batch 2 failed")
            return task
        with self.assertRaisesRegex(RuntimeError, "batch 2 failed"):
            process_batches([1, 2, 3], workers=3, produce=produce,
                            save=lambda task, result: saved.append(task),
                            ordered_saves=True)
        self.assertEqual(saved, [1])

    def test_failure_cancels_other_workers_waiting_on_a_quota(self):
        from unittest.mock import patch
        from processing import provider
        barrier = threading.Barrier(2, timeout=5)
        provider._deadlines.pop("cancel-test", None)

        def produce(task):
            if task == 1:
                barrier.wait()
                raise RuntimeError("permanent failure")
            provider._pause("cancel-test", 3600)
            barrier.wait()
            return provider.opencode("prompt", "cancel-test/model", "opencode", 30)

        try:
            with patch.dict("os.environ", {"RUSLEX_AI_STATE_DIR": ""}), patch("processing.provider._opencode_once") as api:
                with self.assertRaisesRegex(RuntimeError, "permanent failure"):
                    process_batches([1, 2], workers=2, produce=produce, save=lambda *args: None)
                api.assert_not_called()
        finally:
            provider._deadlines.pop("cancel-test", None)

    def test_workspace_writer_refuses_overlapping_commands(self):
        from processing.parallel import workspace_writer
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            with workspace_writer(work):
                with self.assertRaisesRegex(RuntimeError, "Another command"):
                    with workspace_writer(work):
                        self.fail("Second writer entered")
            with workspace_writer(work):
                pass

    def test_shared_request_slots_limit_distinct_processes_and_release_on_exit(self):
        import os
        import subprocess
        import sys
        from contextlib import ExitStack
        from unittest.mock import patch
        from processing.provider import request_slot, MAX_AI_REQUESTS

        code = """import threading
from processing.provider import request_slot, cancellation_scope
cancel = threading.Event()
timer = threading.Timer(0.35, cancel.set)
timer.start()
try:
    with cancellation_scope(cancel), request_slot():
        print('acquired')
except RuntimeError as exc:
    print(str(exc))
finally:
    timer.cancel()
"""
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"RUSLEX_AI_STATE_DIR": temp}):
            with ExitStack() as stack:
                for _ in range(MAX_AI_REQUESTS):
                    stack.enter_context(request_slot())
                blocked = subprocess.run([sys.executable, "-c", code], text=True,
                                         capture_output=True, timeout=5, check=True)
                self.assertIn("cancelled", blocked.stdout)
                self.assertNotIn("acquired", blocked.stdout)
            allowed = subprocess.run([sys.executable, "-c", code], text=True,
                                     capture_output=True, timeout=5, check=True)
            self.assertEqual(allowed.stdout.strip(), "acquired")

    def test_failed_request_keeps_successful_checkpoints(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = threading.Barrier(2, timeout=5)

            def produce(value):
                first.wait()
                if value == 2:
                    raise RuntimeError("provider error")
                return value * 10

            def save(value, result):
                (root / f"{value}.txt").write_text(str(result))

            with self.assertRaisesRegex(RuntimeError, "provider error"):
                process_batches([1, 2], workers=2, produce=produce, save=save)
            self.assertEqual((root / "1.txt").read_text(), "10")
            remaining = [i for i in (1, 2) if not (root / f"{i}.txt").exists()]
            with self.assertRaisesRegex(RuntimeError, "provider error"):
                process_batches(remaining, workers=1, produce=lambda _: (_ for _ in ()).throw(RuntimeError("provider error")),
                                save=save)
            self.assertEqual((root / "1.txt").read_text(), "10")


if __name__ == "__main__":
    unittest.main()
