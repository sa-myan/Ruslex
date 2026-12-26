"""No live dictionary, provider credentials or Docker required."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from lexicon_core.intelligent import read, save, fingerprint, validate_answer
from processing import intelligent_worker as worker
from processing.promotion import create_workspace
from scripts import intelligent_review as cli

MODEL = "fixture/strong"
SCHEMA = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class AutomationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.live = self.root / "live.db"
        self.workspace = self.root / "workspace"
        self.output = self.root / "status"
        self.cache = self.root / "cache"
        with sqlite3.connect(self.live) as db:
            db.executescript(SCHEMA.read_text())

    def task(self, key):
        item = dict(
            model=MODEL,
            key=key,
            category="paronyms",
            words=[dict(lemma="ток"), dict(lemma="толк")],
            actions=["correct", "escalate"],
            options={},
        )
        return dict(item, token=fingerprint(item))

    def test_retry_retains_paid_responses_and_rejects_fabricated_actions(self):
        tasks = [self.task("first"), self.task("second")]
        calls = []

        def provider(prompt, *args):
            calls.append(prompt)
            if len(calls) == 2:
                raise RuntimeError("Temporary outage")
            return dict(
                action="correct",
                choice=None,
                confidence="high",
                reason="Source",
                text="ток means current and толк means sense",
            )

        request = dict(tasks=tasks, workers=1, model=MODEL)
        with self.assertRaisesRegex(RuntimeError, "outage"):
            worker.infer(request, self.output, self.cache, provider)
        worker.infer(request, self.output, self.cache, provider)
        self.assertEqual(len(calls), 3)
        self.assertEqual(
            read(self.output / "progress.json"), dict(total=2, completed=2, reused=1)
        )
        worker.infer(request, self.output, self.cache, provider)
        self.assertEqual(len(calls), 3)
        answer = read(self.output / "answers.json")[tasks[0]["token"]]["answer"]
        for invalid in (
            {"action": "reverse"},
            {"text": "The first word means current."},
            {"choice": 2},
            {"id": 439},
        ):
            with self.assertRaises(ValueError):
                validate_answer(tasks[0], dict(answer, **invalid))

    def test_provider_malformed_response_becomes_a_human_exception(self):
        task = self.task("one")
        worker.infer(
            dict(tasks=[task], workers=1, model=MODEL),
            self.output,
            self.cache,
            lambda *args: {"action": "delete"},
        )
        self.assertEqual(
            read(self.output / "answers.json")[task["token"]]["answer"]["action"],
            "escalate",
        )

    def test_candidate_rehearsal_only_writes_to_copies_and_detects_drift(self):
        before = self.live.read_bytes()
        create_workspace(self.live, self.workspace)
        save(self.workspace / "book-import.json", dict(book="Book"))
        with sqlite3.connect(self.workspace / "candidate.db") as db:
            db.execute("INSERT INTO books(id,title) VALUES(1,'Book')")
            db.execute("INSERT INTO pages VALUES(1,1,2,1,'Мой дом','fixture')")
        worker.rehearse_book(self.workspace, self.live, self.output)
        summary = read(self.output / "book.json")
        self.assertEqual(summary["total_new_rows"], 2)
        self.assertEqual(summary["sample"][0]["pdf_page"], 2)
        self.assertEqual(self.live.read_bytes(), before)
        self.assertFalse((self.workspace / "promotion.json").exists())
        with sqlite3.connect(self.workspace / "candidate.db") as db:
            db.execute("UPDATE pages SET markdown='Дом'")
        self.assertNotEqual(worker.book_revision(self.workspace), summary["revision"])
        with sqlite3.connect(self.live) as db:
            db.execute("INSERT INTO books(id,title) VALUES(1,'Changed')")
        with self.assertRaises((ValueError, RuntimeError)):
            worker.rehearse_book(self.workspace, self.live, self.output)

    def test_staged_upload_can_resume_after_interruption(self):
        file = self.root / "source.md"
        file.write_text("<!-- page: 1 -->\nМой дом.")
        settings = dict(
            title="Book",
            edition="",
            extension=".md",
            sha=worker.checksum(file),
            book_model=MODEL,
            first=None,
            last=None,
            shift=1,
            offset=1,
            workers=1,
        )
        before = self.live.read_bytes()

        def finish(live, workspace, **kwargs):
            save(workspace / "book_completion.json", dict(book="Book"))

        with patch(
            "processing.book_pipeline.advance", side_effect=RuntimeError("interrupted")
        ):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                worker.stage(settings, self.root, self.workspace, self.live)
        with patch("processing.book_pipeline.advance", side_effect=finish) as mock:
            worker.stage(settings, self.root, self.workspace, self.live)
            worker.stage(settings, self.root, self.workspace, self.live)
            mock.assert_called_once()
        self.assertEqual(self.live.read_bytes(), before)
        self.assertTrue(
            Path(read(self.workspace / "book-import.json")["ocr_source"]).exists()
        )

    def test_offline_default_and_explicit_paid_choices(self):
        opts, source, machine = cli.parse(["intelligent-review"])
        self.assertEqual(opts["action"], "run")
        self.assertFalse(opts["config"]["escalate"] or machine or source)
        opts, _, _ = cli.parse(["intelligent-review", "--ask", MODEL, "--workers", "3"])
        self.assertEqual(opts["config"]["model"], MODEL)
        self.assertEqual(opts["config"]["workers"], 3)
        self.assertTrue(opts["config"]["escalate"])
        source = self.root / "book with spaces.md"
        source.write_text("слово")
        opts, actual, _ = cli.parse(
            [
                "book-import",
                str(source),
                "--model",
                MODEL,
                "--title",
                "Book 2",
                "--shift",
                "1",
            ]
        )
        self.assertEqual(actual, source)
        self.assertEqual(opts["config"]["shift"], 1)
        self.assertFalse(opts["config"]["escalate"])

    def test_cli_uses_offline_processing_and_only_writable_for_approved_commands(self):
        with patch.object(cli, "run") as run:
            run.return_value.stdout = "{}"
            for action in (
                "resume",
                "run",
                "promote",
                "apply",
                "correct",
                "status",
                "show",
                "book-import",
            ):
                cli.command(
                    dict(action=action),
                    self.root / "book 2.md" if action == "book-import" else None,
                )
                args = run.call_args.args
                self.assertNotIn("web", args)
                self.assertIn("docker-compose.processing.yml", args)
                self.assertEqual("review-apply" in args, action in ("apply", "correct"))
                if action == "book-import":
                    self.assertIn(str(self.root / "book 2.md") + ":/source.md:ro", args)

    def test_cli_dispatch_stops_at_review_and_requires_a_valid_book_receipt(self):
        uid = "a" * 24

        def pending(phase):
            return dict(state=dict(id=uid), next=dict(phase=phase))

        done = dict(state=dict(id=uid, status="import_review"))
        with patch.object(
            cli, "command", side_effect=[pending("stage"), pending("rehearse"), done]
        ), patch.object(cli, "run") as run:
            self.assertEqual(cli.advance(dict(action="resume", uid=uid)), done)
            self.assertEqual(
                [c.args[-1] for c in run.call_args_list], ["stage", "rehearse"]
            )
        with patch.object(cli, "run") as run:
            with self.assertRaises(ValueError):
                cli.external(uid, dict(phase="publish", workers=1, revision="bad"))
            with self.assertRaises(ValueError):
                cli.external("../other", dict(phase="infer"))
            run.assert_not_called()
            cli.external(uid, dict(phase="publish", workers=1, revision="a" * 64))
            self.assertEqual(run.call_args.args[2], "import_" + uid)
            self.assertEqual(
                run.call_args.kwargs["env"]["RUSLEX_REVIEWED_BOOK"], "a" * 64
            )

    def test_cli_interrupt_records_failure_without_retrying_paid_work(self):
        uid = "b" * 24
        with patch.object(
            cli,
            "command",
            return_value=dict(state=dict(id=uid), next=dict(phase="infer")),
        ) as command, patch.object(cli, "external", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                cli.advance(dict(action="resume", uid=uid))
            command.assert_called_with(dict(action="failed", uid=uid))

    def test_selection_file_and_revision(self):
        uid = "c" * 24
        path = self.root / "edits.json"
        save(path, dict(approve=["families:1"], exclude=["paronyms:9"]))
        options, _, _ = cli.parse(
            [
                "intelligent-review",
                "select",
                uid,
                "--revision",
                "d" * 12,
                "--file",
                str(path),
            ]
        )
        self.assertEqual(options["approve"], ["families:1"])
        self.assertEqual(options["exclude"], ["paronyms:9"])
