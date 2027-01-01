"""Inventory old/new AI jobs without starting workers or printing private output."""

from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import processing_jobs as jobs


def container(command, *, name="worker", state="running", mounts=None):
    return {
        "id": name,
        "name": "/" + name,
        "state": state,
        "command": ["python", "-m", "processing.cli", *command],
        "started_at": "2026-12-05T00:00:00Z",
        "mounts": mounts or [],
    }


class ProcessingJobsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_discovers_detached_and_old_unnamed_jobs_and_skips_other_work(self):
        records = {
            "a": container(
                ["paronyms", "run", "audit", "--model", "openai/sol"],
                name="ruslex-paronyms-audit",
            ),
            "b": container(
                [
                    "book-run",
                    "book2",
                    "--model=gemini/model",
                    "--book",
                    "Technical book",
                ],
                name="ruslex-processing-worker-run-abc",
            ),
            "c": container(["inventory"]),
            "d": container(
                ["sense-cleanup", "suggest", "senses", "--model", "test/model"],
                state="exited",
            ),
        }
        calls = []

        def docker(*args):
            calls.append(args)
            if args[0] == "ps":
                return SimpleNamespace(returncode=0, stdout="a\nb\nc\nd\n", stderr="")
            if args[0] == "inspect":
                return SimpleNamespace(
                    returncode=0, stdout=json.dumps(records[args[-1]]), stderr=""
                )
            self.assertEqual(args[:3], ("logs", "--tail", "100"))
            return SimpleNamespace(
                returncode=0,
                stdout="PRIVATE MODEL RESPONSE DO NOT PRINT",
                stderr="[AI paronyms] saved: 24/100 items (76 remaining); 3 new batches\n",
            )

        report = jobs.collect(run=docker)
        self.assertEqual(report["active_jobs"], 2)
        self.assertIn("label=com.docker.compose.project=ruslex-processing", calls[0])
        self.assertNotIn("label=com.docker.compose.service=worker", calls[0])
        self.assertEqual(
            {r["processing"] for r in report["jobs"]},
            {"Paronym audit", "Book processing"},
        )
        self.assertIn("24/100 (24.0%)", jobs.format_jobs(report))
        self.assertNotIn("PRIVATE", json.dumps(report))
        self.assertNotIn("PRIVATE", jobs.format_jobs(report))
        self.assertTrue(all(call[0] in {"ps", "inspect", "logs"} for call in calls))
        self.assertEqual(sum(call[0] == "logs" for call in calls), 2)

    def test_ai_and_offline_work_is_identified_but_diagnostics_excluded(self):
        for prefix, expected in jobs.TASKS.items():
            with self.subTest(prefix=prefix):
                info = jobs.task(
                    [
                        "python3",
                        "-m",
                        "processing.cli",
                        *prefix,
                        "workspace",
                        "--model",
                        "test/model",
                    ]
                )
                self.assertEqual(info["processing"], expected)
                self.assertEqual(info["workspace"], "workspace")
        for command in (
            ["opencode", "auth", "login"],
            ["python", "-m", "processing.cli", "--help"],
            ["python", "-m", "processing.antigravity", "auth"],
        ):
            self.assertIsNone(jobs.task(command))
        for command in (
            ["python", "-m", "processing.new_module", "private-source.zip"],
            ["python", "-m", "processing.cli", "future-audit", "private-source.zip"],
            ["python", "-m", "processing.cli", "paronyms", "plan", "audit"],
            ["python", "-m", "processing.cli", "book-promote", "book", "--confirm"],
        ):
            self.assertNotIn("private-source", json.dumps(jobs.task(command)))
            self.assertIsNotNone(jobs.task(command))

    def test_saved_book_settings_and_shared_cooldowns_are_read_without_mutation(self):
        work = self.root / "book2"
        work.mkdir()
        (work / "book-run-settings.json").write_text(
            json.dumps(
                {
                    "book": "Technical book",
                    "model": "test/primary",
                    "verify_model": "other/verifier",
                    "private_notes": "DO NOT PRINT",
                }
            )
        )
        state = self.root / "state"
        cooldown = state / "data/ruslex-ai"
        cooldown.mkdir(parents=True)
        (cooldown / (hashlib.sha256(b"other").hexdigest()[:24] + ".json")).write_text(
            '{"retry_at":4102444800}'
        )
        metadata = container(
            ["book-stress-run", "book2"],
            mounts=[
                {"Type": "bind", "Source": str(self.root), "Destination": "/work"},
                {"Type": "bind", "Source": str(state), "Destination": "/state"},
            ],
        )
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        report = jobs.describe(metadata, "", now=1000)
        self.assertEqual(report["model"], "test/primary")
        self.assertEqual(report["book"], "Technical book")
        self.assertEqual(report["state"], "provider_cooldown")
        self.assertIn("2100", report["provider_retry_at"])
        self.assertNotIn("DO NOT PRINT", json.dumps(report))
        self.assertEqual(
            before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        )
        metadata["state"] = "paused"
        self.assertEqual(jobs.describe(metadata, "", now=1000)["state"], "paused")

    def test_progress_is_current_stage_counts_and_does_not_confuse_batch_counts(self):
        logs = "\n".join(
            [
                "[AI forms] saved: 8/100 items",
                "[AI lexemes] start: 4/40 items completed",
                "[AI lexemes] batch 2/10 started: IDs 20-30, 4 items; 4/40 completed",
                "[AI provider] Limit reached; waiting until 2100-01-01T00:00:00+00:00. The current batch will retry automatically; saved batches are retained.",
            ]
        )
        result = jobs.log_progress(logs)
        self.assertEqual(
            (result["stage"], result["completed"], result["total"]), ("lexemes", 4, 40)
        )
        info = container(["enrich-run", "book", "--model", "test/model"])
        self.assertEqual(
            jobs.describe(info, logs, now=1000)["state"], "provider_cooldown"
        )
        self.assertEqual(jobs.describe(info, logs, now=4102444801)["state"], "running")
        self.assertEqual(
            jobs.log_progress(logs + "\n[AI lexemes] saved: 8/40 items")["retry_at"], 0
        )
        self.assertIsNone(
            jobs.log_progress(logs + "\n[AI stress] batch 1/5 started")["completed"]
        )

    def test_docker_failure_is_an_error_and_completed_containers_can_disappear(self):
        def fail(*args):
            return SimpleNamespace(
                returncode=1, stdout="", stderr="Cannot connect to Docker"
            )

        with self.assertRaisesRegex(RuntimeError, "Cannot list"):
            jobs.collect(run=fail)

        def disappeared(*args):
            return (
                SimpleNamespace(returncode=0, stdout="abc\n", stderr="")
                if args[0] == "ps"
                else SimpleNamespace(
                    returncode=1, stdout="", stderr="Error: No such object: abc"
                )
            )

        report = jobs.collect(run=disappeared)
        self.assertEqual(report["active_jobs"], 0)
        self.assertEqual(
            jobs.format_jobs(report), "No active Ruslex processing jobs."
        )

    def test_unavailable_logs_or_metadata_preserve_inventory(self):
        metadata = container(
            ["book-run", "book2"],
            mounts=[
                {
                    "Type": "bind",
                    "Source": str(self.root / "missing"),
                    "Destination": "/work",
                }
            ],
        )

        def no_logs(*args):
            if args[0] == "ps":
                return SimpleNamespace(returncode=0, stdout="abc\n", stderr="")
            if args[0] == "inspect":
                return SimpleNamespace(
                    returncode=0, stdout=json.dumps(metadata), stderr=""
                )
            return SimpleNamespace(returncode=1, stdout="", stderr="logs unavailable")

        report = jobs.collect(run=no_logs)
        self.assertEqual(report["active_jobs"], 1)
        self.assertIsNone(report["jobs"][0]["model"])
        self.assertFalse(report["jobs"][0]["cooldown_readable"])
        self.assertIn("Batch progress unavailable", report["warnings"][0])

    def test_cli_json_and_no_jobs_message(self):
        empty = {"active_jobs": 0, "jobs": [], "warnings": []}
        with patch.object(jobs, "collect", return_value=empty):
            output = io.StringIO()
            with redirect_stdout(output):
                jobs.main(["--json"])
            self.assertEqual(json.loads(output.getvalue()), empty)
            output = io.StringIO()
            with redirect_stdout(output):
                jobs.main([])
            self.assertIn("No active Ruslex processing jobs", output.getvalue())

    def test_real_host_launcher_reads_docker_inventory_without_a_worker_image(self):
        binary = self.root / "bin"
        binary.mkdir()
        metadata = self.root / "container.json"
        metadata.write_text(
            json.dumps(
                container(["stress", "ai-run", "audit", "--model", "test/model"])
            )
        )
        docker = binary / "docker"
        docker.write_text(
            "#!/usr/bin/env python3\n"
            "import os,sys\n"
            'if os.environ.get("JOBS_DENIED"): sys.exit(1)\n'
            'if sys.argv[1] == "ps": print("abc")\n'
            'elif sys.argv[1] == "inspect": print(open(os.environ["JOBS_FIXTURE"]).read())\n'
            'elif sys.argv[1] == "logs": print("[AI stress] saved: 8/40 items",file=sys.stderr)\n'
            "else: sys.exit(9)\n"
        )
        docker.chmod(0o755)
        env = dict(
            os.environ,
            PATH=str(binary) + os.pathsep + os.environ["PATH"],
            JOBS_FIXTURE=str(metadata),
        )
        result = subprocess.run(
            ["sh", str(jobs.ROOT / "process.sh"), "jobs", "--json"],
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["active_jobs"], 1)
        self.assertEqual(report["jobs"][0]["completed"], 8)
        env["JOBS_DENIED"] = "yes"
        failure = subprocess.run(
            ["sh", str(jobs.ROOT / "process.sh"), "jobs"],
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
        )
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("Cannot list processing jobs", failure.stderr)
        self.assertNotIn("No active", failure.stdout)


if __name__ == "__main__":
    unittest.main()
