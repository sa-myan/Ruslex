"""Run the actual image entry point without Docker, AI, or live data."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from processing import job_logs, monitor
from scripts import processing_jobs as jobs

ROOT = Path(__file__).resolve().parents[1]


class ProcessingMonitoringTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.status = self.root / "status"
        self.logs = self.root / "logs"

    def launch(self, *command):
        return subprocess.run(
            [sys.executable, "-m", "processing.launch", "python", "-m", *command],
            env=dict(
                os.environ,
                RUSLEX_JOB_LOG_DIR=str(self.logs),
                RUSLEX_STATUS_DIR=str(self.status),
                PYTHONPATH=str(ROOT),
            ),
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def snapshot(self):
        (path,) = self.status.glob("*.json")
        return json.loads(path.read_text())

    def test_existing_cli_has_one_run_even_on_parser_error(self):
        result = self.launch("processing.cli", "paronyms", "run", "sample")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.snapshot()["state"], "failed")
        self.assertEqual(len(job_logs.records(self.logs)), 1)

    def test_learner_full_rebuild_is_tracked_before_validation(self):
        result = self.launch(
            "processing.learner_senses", "full", "--strategy", "corpus"
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        row = self.snapshot()
        self.assertEqual(row["task"], "Learner senses · full rebuild")
        self.assertEqual(row["state"], "failed")
        self.assertEqual(job_logs.records(self.logs)[0]["task"], "senses-full")

    def test_future_module_keeps_receipt_and_private_args_out_of_web(self):
        with patch.dict(
            os.environ,
            RUSLEX_STATUS_DIR=str(self.status),
            RUSLEX_JOB_LOG_DIR=str(self.logs),
        ), patch.object(monitor, "_record", None), patch.object(sys, "argv", []), patch(
            "runpy.run_module"
        ) as run:
            from processing import launch

            def work(*args, **kwargs):
                self.assertEqual(sys.argv[1:], ["private.zip", "--confirm", "SECRET"])
                self.assertEqual(self.snapshot()["state"], "running")
                monitor.stage("Checking", 5)
                monitor.publish(completed=3, state="waiting", retry_at=99999)
                self.assertEqual(self.snapshot()["completed"], 3)
                self.assertEqual(self.snapshot()["state"], "waiting")
                monitor.publish(state="running", retry_at=None)
                monitor.stage("Finishing", 2)
                self.assertEqual(self.snapshot()["completed"], 0)
                monitor.publish(completed=2)
                print("receipt")

            run.side_effect = work
            output = io.StringIO()
            with redirect_stdout(output):
                code = launch.main(
                    [
                        "python",
                        "-m",
                        "processing.future_test",
                        "private.zip",
                        "--confirm",
                        "SECRET",
                    ]
                )
            self.assertEqual(code, 0)
            self.assertEqual(output.getvalue(), "receipt\n")
            self.assertEqual(self.snapshot()["state"], "completed")
            self.assertNotRegex(
                json.dumps(self.snapshot()), "private.zip|receipt|SECRET"
            )
            self.assertEqual(len(job_logs.records(self.logs)), 1)

    def test_controller_restores_environment_and_marks_errors(self):
        previous = os.environ.get("RUSLEX_STATUS_DIR")
        with self.assertRaisesRegex(ValueError, "secret"):
            with monitor.controller(self.status, "Book import"):
                self.assertEqual(self.snapshot()["state"], "running")
                raise ValueError("secret")
        self.assertEqual(os.environ.get("RUSLEX_STATUS_DIR"), previous)
        self.assertEqual(self.snapshot()["state"], "failed")
        self.assertNotIn("secret", json.dumps(self.snapshot()))

    def test_watch_old_full_without_signalling_or_exposing_logs(self):
        target = dict(
            id="a" * 64,
            name="/old-worker",
            state="running",
            started_at="2027-01-01T00:00:00.123456789Z",
            command=[
                "python",
                "-m",
                "processing.learner_senses",
                "full",
                "--approve",
                "PRIVATE",
            ],
            mounts=[dict(Type="bind", Source=str(self.root), Destination="/work")],
        )
        counts = iter(
            [
                "20/117 · 9 calls · 1 reused",
                "Checking 8 expression batches…",
                "Expression checks 7/8",
                "Expression cards 1/2",
            ]
        )

        def docker(*args):
            if args[0] == "ps":
                data = target["id"]
            elif args[0] == "inspect":
                data = json.dumps(target)
            else:
                self.assertEqual(
                    args, ("logs", "--timestamps", "--tail", "100", target["id"])
                )
                data = "PRIVATE\n" + next(counts)
            return subprocess.CompletedProcess(args, 0, data, "")

        client = Mock(returncode=0)
        client.poll.return_value = 0
        samples = []

        def communicate(timeout):
            row = self.snapshot()
            self.assertNotIn("PRIVATE", json.dumps(row))
            samples.append((row["stage"], row["completed"], row["total"]))
            if len(samples) < 4:
                raise subprocess.TimeoutExpired("docker wait", timeout)
            return "0\n", None

        client.communicate.side_effect = communicate
        wait = Mock(return_value=client)
        with patch.dict(os.environ), patch.object(monitor, "_record", None):
            jobs.watch_rebuild("ruslex-processing", self.root, run=docker, wait=wait)
            self.assertEqual(
                samples,
                [
                    ("Learner entries", 20, 117),
                    ("Expression checks", 0, 8),
                    ("Expression checks", 7, 8),
                    ("Expression cards", 1, 2),
                ],
            )
            self.assertEqual(self.snapshot()["state"], "completed")
            self.assertEqual(wait.call_args.args[0], ["docker", "wait", target["id"]])
            client.terminate.assert_not_called()
            target["entrypoint"] = ["python", "-m", "processing.launch"]
            jobs.watch_rebuild("ruslex-processing", self.root, run=docker, wait=wait)
            self.assertEqual(wait.call_count, 1)
            with self.assertRaises(RuntimeError):
                jobs.watch_rebuild(
                    "ruslex-processing", self.root / "wrong", run=docker, wait=wait
                )
