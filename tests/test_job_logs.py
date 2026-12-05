"""Logs survive exited/killed processes; metadata and reading never require Docker."""

from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from processing import job_logs
from scripts import processing_logs
from processing.paronyms import status, format_status

PROJECT = Path(__file__).resolve().parents[1]


class JobLogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "logs"
        self.args = ["paronyms", "run", "audit", "--model", "test/model"]

    def test_failure_exit_stdout_stderr_and_private_permissions_are_preserved(self):
        out, err = io.StringIO(), io.StringIO()

        def failed():
            print('{"results":[]}')
            print(
                "ERROR: incomplete JSON for word ID 3276", file=sys.stderr, flush=True
            )
            raise SystemExit(7)

        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(
                job_logs.run_logged(failed, argv=self.args, root=self.root), 7
            )
        self.assertEqual(out.getvalue(), '{"results":[]}\n')
        record = job_logs.latest(self.root, "paronyms", "audit")
        self.assertEqual(
            (record["state"], record["exit_code"], record["active"]),
            ("failed", 7, False),
        )
        log = job_logs.tail(Path(record["path"]), 100)
        self.assertIn("incomplete JSON", log)
        self.assertIn('{"results":[]}', log)
        self.assertIn("exit code 7", log)
        for p in self.root.rglob("*"):
            if p.is_file():
                self.assertEqual(p.stat().st_mode & 0o077, 0)
        reader = io.StringIO()
        with redirect_stdout(reader):
            processing_logs.main(["audit", "--task", "paronyms"], root=self.root)
        self.assertIn("incomplete JSON", reader.getvalue())
        self.assertIn("failed | exit 7", reader.getvalue())
        with patch.dict(os.environ, {"RUSLEX_JOB_LOG_DIR": str(self.root)}):
            report = status(self.root.parent / "audit")
        self.assertEqual(report["last_run"]["exit_code"], 7)
        self.assertIn("Last run: failed | exit 7", format_status(report))

    def test_follow_drains_final_error_when_the_process_exits(self):
        source = """import sys,time
from processing.job_logs import run_logged
def work():
 print('ready',flush=True)
 time.sleep(.3)
 print('FINAL DIAGNOSTIC',file=sys.stderr,flush=True)
 raise SystemExit(9)
raise SystemExit(run_logged(work,argv=['paronyms','run','audit','--model','test/model']))
"""
        env = dict(
            os.environ, RUSLEX_JOB_LOG_DIR=str(self.root), PYTHONPATH=str(PROJECT)
        )
        with subprocess.Popen(
            [sys.executable, "-u", "-c", source],
            cwd=PROJECT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as child:
            self.assertEqual(child.stdout.readline().strip(), "ready")
            output = io.StringIO()
            with redirect_stdout(output):
                processing_logs.main(["audit", "--follow"], root=self.root)
            child.communicate(timeout=5)
            self.assertEqual(child.returncode, 9)
        self.assertIn("FINAL DIAGNOSTIC", output.getvalue())
        self.assertIn("exit code 9", output.getvalue())

    def test_non_ai_queries_do_not_create_logs_or_change_outputs(self):
        output = io.StringIO()
        with redirect_stdout(output):
            job_logs.run_logged(
                lambda: print("status"),
                argv=["paronyms", "status", "audit"],
                root=self.root,
            )
        self.assertFalse(self.root.exists())
        self.assertEqual(output.getvalue(), "status\n")

    def test_unexpected_exceptions_are_logged_and_return_failure(self):
        def failure():
            raise RuntimeError("Synthetic diagnostic")

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(
                job_logs.run_logged(failure, argv=self.args, root=self.root), 1
            )
        record = job_logs.latest(self.root, "paronyms", "audit")
        self.assertIn(
            "RuntimeError: Synthetic diagnostic",
            job_logs.tail(Path(record["path"]), 100),
        )

    def test_rotation_and_history_retention_keep_latest_failure(self):
        with patch.object(job_logs, "MAX_BYTES", 256), patch.object(
            job_logs, "KEEP_RUNS", 2
        ), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            for i in range(4):

                def noisy():
                    for j in range(20):
                        print("x" * 60)
                    print(f"FINAL FAILURE {i}", file=sys.stderr)
                    raise SystemExit(1)

                job_logs.run_logged(noisy, argv=self.args, root=self.root)
        records = job_logs.records(self.root, "paronyms", "audit")
        self.assertEqual(len(records), 2)
        self.assertIn("FINAL FAILURE 3", job_logs.tail(Path(records[0]["path"]), 100))
        self.assertLessEqual(len(list(self.root.rglob("*.log*"))), 6)

    def test_actual_process_term_and_kill_leave_inspectable_logs(self):
        source = """import sys,time
from processing.job_logs import run_logged
def work():
 print('ready',flush=True)
 while True:time.sleep(1)
raise SystemExit(run_logged(work,argv=['paronyms','run','audit','--model','test/model']))
"""
        for sig in (signal.SIGTERM, signal.SIGKILL):
            env = dict(
                os.environ, RUSLEX_JOB_LOG_DIR=str(self.root), PYTHONPATH=str(PROJECT)
            )
            with subprocess.Popen(
                [sys.executable, "-u", "-c", source],
                cwd=PROJECT,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as child:
                try:
                    self.assertEqual(child.stdout.readline().strip(), "ready")
                    record = job_logs.latest(self.root, "paronyms", "audit")
                    self.assertTrue(record["active"])
                    child.send_signal(sig)
                    child.communicate(timeout=5)
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.communicate()
            record = job_logs.latest(self.root, "paronyms", "audit")
            self.assertFalse(record["active"])
            self.assertIn("ready", job_logs.tail(Path(record["path"]), 100))
            if sig == signal.SIGTERM:
                self.assertEqual(
                    (record["state"], record["exit_code"]), ("interrupted", 143)
                )
            else:
                self.assertEqual(record["state"], "terminated_without_exit_status")
                self.assertIsNone(record["exit_code"])
        output = io.StringIO()
        with redirect_stdout(output):
            processing_logs.main(["audit", "--runs"], root=self.root)
        self.assertIn("terminated_without_exit_status", output.getvalue())

    def test_resumed_runs_keep_history_and_run_selection_is_read_only(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            job_logs.run_logged(
                lambda: print("FIRST RUN"), argv=self.args, root=self.root
            )
            first = job_logs.latest(self.root, "paronyms", "audit")
            job_logs.run_logged(
                lambda: print("SECOND RUN"), argv=self.args, root=self.root
            )
        output = io.StringIO()
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with redirect_stdout(output):
            processing_logs.main(["audit", "--run", first["id"]], root=self.root)
        self.assertIn("FIRST RUN", output.getvalue())
        self.assertNotIn("SECOND RUN", output.getvalue())
        self.assertEqual(
            before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        )

    def test_real_cli_argument_error_is_saved_before_container_removal(self):
        env = dict(
            os.environ, RUSLEX_JOB_LOG_DIR=str(self.root), PYTHONPATH=str(PROJECT)
        )
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "processing.cli",
                "paronyms",
                "run",
                "audit",
                "--bogus",
            ],
            cwd=PROJECT,
            env=env,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 2)
        record = job_logs.latest(self.root, "paronyms", "audit")
        self.assertEqual(record["exit_code"], 2)
        output = subprocess.run(
            ["sh", "./process.sh", "paronyms", "logs", "audit"],
            cwd=PROJECT,
            env=env,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(output.returncode, 0, output.stderr)
        self.assertIn("exit 2", output.stdout)
        self.assertIn("required: --model", output.stdout)


if __name__ == "__main__":
    unittest.main()
