"""Whole-dictionary paronym coverage, schema migration and resumable staging."""

from __future__ import annotations

import json
import fcntl
import io
from contextlib import redirect_stdout
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from processing.paronyms import (
    initialize,
    scan,
    plan,
    stage,
    stats,
    status,
    format_status,
    _validate,
    _inputs,
)
from processing.provider import _pause, ModelResponseError, ContextLimit
from processing.promotion import create_workspace, plan as promotion_plan
from processing.relationship_review import initialize as relationship_init
from processing.storage import read_database

SCHEMA = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class ParonymTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.live = self.root / "live.db"
        self.work = self.root / "audit"
        with sqlite3.connect(self.live) as db:
            db.executescript(SCHEMA.read_text())
            db.executemany(
                "INSERT INTO lexemes(id,lemma,pos,human_status,notes) VALUES(?,?,?,?,?)",
                [
                    (1, "эффектный", "ADJF", "kept", "Human note"),
                    (2, "эффективный", "ADJF", "kept", "Another note"),
                    (3, "далёкий", "ADJF", "hidden", "Hidden retained word"),
                    (4, "стол", "NOUN", "kept", "Table"),
                ],
            )
            db.executemany(
                "INSERT INTO senses(id,lexeme_id,meaning) VALUES(?,?,?)",
                [
                    (1, 1, "impressive"),
                    (2, 2, "effective"),
                    (3, 3, "distant"),
                    (4, 4, "table"),
                ],
            )
            db.execute(
                "INSERT INTO lexeme_relations(id,source_lexeme_id,target_lexeme_id,relation_type,source_sense_id,target_sense_id,notes) VALUES(10,2,1,'synonym',2,1,'Keep this note')"
            )
        self.backups = self.root / "backups"
        self.seen = []

    def provider(self, prompt, model, executable, timeout):
        batch = json.loads(
            prompt.split("INPUT:\n", 1)[1].split("\nCorrect the previous", 1)[0]
        )
        self.seen.extend(w["id"] for w in batch)
        return {
            "results": [
                {
                    "id": w["id"],
                    "relations": (
                        [
                            {
                                "target_lemma": "эффективный",
                                "target_pos": "ADJF",
                                "source_sense_id": 1,
                                "target_sense_id": 2,
                                "confidence": "high",
                                "reason": "Distinct meanings: impressive appearance versus achieving a practical result.",
                            }
                        ]
                        if w["id"] == 1
                        else []
                    ),
                }
                for w in batch
            ]
        }

    def test_all_word_rows_are_checked_once_and_resumed_without_repeating_calls(self):
        before = self.live.read_bytes()
        first = scan(
            self.live,
            self.work,
            model="test/model",
            batch_size=2,
            max_batches=1,
            provider=self.provider,
        )
        self.assertEqual((first["reviewed_words"], first["remaining_words"]), (2, 2))
        second = scan(
            self.live,
            self.work,
            model="test/model",
            batch_size=2,
            provider=self.provider,
        )
        self.assertTrue(second["complete"])
        self.assertEqual(self.seen, [1, 2, 3, 4])
        scan(
            self.live,
            self.work,
            model="test/model",
            batch_size=2,
            provider=lambda *a: self.fail("Completed audit called provider"),
        )
        self.assertEqual(self.live.read_bytes(), before)
        self.assertEqual(len(second["proposals"]), 1)
        self.assertEqual(
            second["proposals"][0]["snapshot"]["synonyms"][0]["notes"], "Keep this note"
        )

    def test_parallel_paronyms_resume_disjoint_sources(self):
        import threading
        scan(self.live, self.work, model="test/model", batch_size=1,
             max_batches=1, provider=self.provider)
        saved = {p: p.read_bytes() for p in (self.work/"results").glob("*.json")}
        gate = threading.Barrier(3, timeout=5)
        before = self.live.read_bytes()
        def provider(prompt, *args):
            gate.wait()
            return self.provider(prompt, *args)
        result = scan(self.live, self.work, model="test/model", batch_size=1,
                      workers=3, provider=provider)
        self.assertTrue(result["complete"])
        self.assertEqual(sorted(self.seen), [1,2,3,4])
        self.assertEqual({p: p.read_bytes() for p in saved}, saved)
        self.assertEqual(self.live.read_bytes(), before)

    def test_smaller_batches_resume_completed_word_results(self):
        scan(
            self.live,
            self.work,
            model="test/model",
            batch_size=2,
            max_batches=1,
            provider=self.provider,
        )
        result = scan(
            self.live,
            self.work,
            model="test/model",
            batch_size=1,
            provider=self.provider,
        )
        self.assertTrue(result["complete"])
        self.assertEqual(self.seen, [1, 2, 3, 4])

    def test_status_reports_not_started_without_creating_a_workspace(self):
        report = status(self.work)
        self.assertEqual(report["state"], "not_started")
        self.assertFalse(report["running"])
        self.assertIsNone(report["total_words"])
        self.assertFalse(self.work.exists())

    def test_status_reports_saved_progress_and_completion_without_proposals(self):
        scan(
            self.live,
            self.work,
            model="test/model",
            batch_size=2,
            max_batches=1,
            provider=self.provider,
        )
        before = {p: p.read_bytes() for p in self.work.rglob("*") if p.is_file()}
        report = status(self.work, provider_state=self.root / "no_provider_state")
        self.assertEqual(report["state"], "stopped")
        self.assertFalse(report["running"])
        self.assertEqual(
            (report["reviewed_words"], report["remaining_words"], report["percent"]),
            (2, 2, 50),
        )
        self.assertIsNotNone(report["last_saved_at"])
        self.assertNotIn("proposals", report)
        self.assertIn("2/4 words (50.0%)", format_status(report))
        self.assertEqual(
            before, {p: p.read_bytes() for p in self.work.rglob("*") if p.is_file()}
        )
        scan(self.live, self.work, model="test/model", provider=self.provider)
        done = status(self.work, provider_state=self.root / "no_provider_state")
        self.assertEqual(
            (done["state"], done["percent"], done["remaining_words"]),
            ("complete", 100, 0),
        )

    def test_status_detects_another_process_and_shared_provider_wait(self):
        scan(
            self.live,
            self.work,
            model="test/model",
            batch_size=2,
            max_batches=1,
            provider=self.provider,
        )
        lock_script = "import fcntl,sys; f=open(sys.argv[1]); fcntl.flock(f,fcntl.LOCK_EX); print('ready',flush=True); sys.stdin.readline()"
        state_root = self.root / "provider_state"
        with subprocess.Popen(
            [sys.executable, "-c", lock_script, str(self.work / ".scan.lock")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        ) as child:
            try:
                self.assertEqual(child.stdout.readline().strip(), "ready")
                self.assertEqual(
                    status(self.work, provider_state=state_root)["state"], "running"
                )
                with patch.dict("os.environ", {"RUSLEX_AI_STATE_DIR": str(state_root)}):
                    _pause("test", 120)
                waiting = status(self.work, provider_state=state_root)
                self.assertTrue(waiting["running"])
                self.assertEqual(waiting["state"], "waiting_for_provider")
                self.assertGreater(waiting["provider_wait_seconds"], 0)
                self.assertIsNotNone(waiting["provider_retry_at"])
                self.assertIn("automatic retry", format_status(waiting))
                with patch(
                    "processing.paronyms.time.time", return_value=time.time() + 1000
                ):
                    recovered = status(self.work, provider_state=state_root)
                self.assertEqual(recovered["state"], "running")
                self.assertIsNone(recovered["provider_retry_at"])
            finally:
                child.communicate("\n", timeout=5)
        self.assertEqual(
            status(self.work, provider_state=state_root)["state"], "stopped"
        )
        # A leftover lock file or a provider cooldown alone never implies a live job.
        self.assertFalse(status(self.work, provider_state=state_root)["running"])

    def test_status_reports_initialization_and_supports_text_and_json_cli(self):
        self.work.mkdir()
        with (self.work / ".scan.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(status(self.work)["state"], "starting")
        from processing.cli import main

        with patch("processing.cli.WORK_ROOT", self.root):
            output = io.StringIO()
            with redirect_stdout(output):
                main(["paronyms", "status", self.work.name])
            self.assertIn("Running now: no", output.getvalue())
            output = io.StringIO()
            with redirect_stdout(output):
                main(["paronyms", "status", self.work.name, "--json"])
            self.assertEqual(json.loads(output.getvalue())["state"], "not_started")

    def test_stats_cover_unstaged_findings_and_match_only_this_audits_decisions(self):
        scan(
            self.live,
            self.work,
            model="test/model",
            batch_size=2,
            max_batches=1,
            provider=self.provider,
        )
        before = self.live.read_bytes()
        partial = stats(self.live, self.work)
        self.assertFalse(partial["complete"])
        self.assertEqual(
            (partial["reviewed_words"], partial["remaining_words"]), (2, 2)
        )
        self.assertEqual(partial["unique_word_pairs"], 1)
        self.assertEqual(partial["proposals"], 1)
        self.assertEqual(partial["confidence"], {"high": 1, "medium": 0, "low": 0})
        self.assertEqual(partial["review_decisions"]["not_staged"], 1)
        self.assertEqual(partial["proposals_with_original_synonym_links"], 1)
        self.assertEqual(partial["proposals_with_saved_paronym_link"], 0)
        self.assertEqual(before, self.live.read_bytes())
        stage(self.live, self.work, self.backups, confirmed=True)
        pending = stats(self.live, self.work)
        self.assertEqual(pending["review_decisions"]["pending"], 1)
        self.assertEqual(pending["review_decisions"]["not_staged"], 0)
        with sqlite3.connect(self.live) as db:
            db.execute(
                "UPDATE paronym_review_items SET review_status='approved',removed_synonyms='[{\"id\":10}]'"
            )
            db.execute("DELETE FROM lexeme_relations WHERE id=10")
            db.execute(
                "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,source_sense_id,target_sense_id,relation_type) VALUES(1,2,1,2,'paronym')"
            )
            db.execute(
                "INSERT INTO paronym_review_items(proposal_key,source_lexeme_id,target_lexeme_id,source_snapshot,reason,model,created_at) VALUES('another-audit',1,4,'{}','Different audit proposal','test/model','2026-12-05')"
            )
        before = self.live.read_bytes()
        approved = stats(self.live, self.work)
        self.assertEqual(approved["review_decisions"]["approved"], 1)
        self.assertEqual(approved["review_decisions"]["pending"], 0)
        self.assertEqual(approved["proposals_with_saved_paronym_link"], 1)
        self.assertEqual(approved["synonym_links_removed_by_approved_decisions"], 1)
        self.assertEqual(before, self.live.read_bytes())
        from processing.cli import main

        output = io.StringIO()
        with patch("processing.cli.WORK_ROOT", self.root), patch(
            "processing.cli.LIVE_DB", self.live
        ), redirect_stdout(output):
            main(["paronyms", "stats", self.work.name])
        self.assertEqual(json.loads(output.getvalue())["proposals"], 1)
        self.assertNotIn("Distinct meanings", output.getvalue())

    def test_truncated_batches_split_and_resume_successful_words_without_skipping_failures(
        self,
    ):
        calls = []

        def small_only(prompt, *args):
            batch = json.loads(
                prompt.split("INPUT:\n", 1)[1].split("\nCorrect the previous", 1)[0]
            )
            calls.append([row["id"] for row in batch])
            if len(batch) > 1:
                raise ModelResponseError("truncated after bounded provider retries")
            if batch[0]["id"] == 3:
                raise ModelResponseError("single-word output remains invalid")
            return self.provider(prompt, *args)

        with self.assertRaisesRegex(RuntimeError, "word ID 3"):
            scan(
                self.live,
                self.work,
                model="test/model",
                batch_size=4,
                provider=small_only,
            )
        self.assertEqual(plan(self.live, self.work)["reviewed_words"], 2)
        self.assertFalse((self.work / "results/00000003.json").exists())
        self.assertFalse((self.work / "results/00000004.json").exists())
        self.seen.clear()
        completed = scan(
            self.live, self.work, model="test/model", provider=self.provider
        )
        self.assertTrue(completed["complete"])
        self.assertEqual(self.seen, [3, 4])
        self.assertEqual(calls[:4], [[1, 2, 3, 4], [1, 2], [1], [2]])

    def test_context_limits_and_validation_failures_also_reduce_batches(self):
        for error in (ContextLimit("input too large"), ValueError("invalid response")):
            work = self.root / type(error).__name__

            def small_only(prompt, *args):
                batch = json.loads(
                    prompt.split("INPUT:\n", 1)[1].split("\nCorrect the previous", 1)[0]
                )
                if len(batch) > 1:
                    raise error
                return self.provider(prompt, *args)

            self.assertTrue(
                scan(
                    self.live,
                    work,
                    model="test/model",
                    batch_size=4,
                    provider=small_only,
                )["complete"]
            )

    def test_failure_keeps_completed_word_checkpoints(self):
        calls = 0

        def failing(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("provider failed")
            return self.provider(*args)

        with self.assertRaisesRegex(RuntimeError, "provider failed"):
            scan(
                self.live, self.work, model="test/model", batch_size=2, provider=failing
            )
        self.assertEqual(plan(self.live, self.work)["reviewed_words"], 2)
        scan(
            self.live,
            self.work,
            model="test/model",
            batch_size=2,
            provider=self.provider,
        )
        self.assertEqual(self.seen, [1, 2, 3, 4])

    def test_migration_keeps_ids_rows_indexes_triggers_and_old_import_baselines(self):
        relationship_init(self.live, self.backups)
        with sqlite3.connect(self.live) as db:
            db.execute("CREATE INDEX custom_relation_notes ON lexeme_relations(notes)")
            db.execute("CREATE TABLE relation_events(id INTEGER)")
            db.execute(
                "CREATE TRIGGER custom_relation_event AFTER INSERT ON lexeme_relations BEGIN INSERT INTO relation_events VALUES(NEW.id); END"
            )
            before = db.execute("SELECT * FROM lexeme_relations ORDER BY id").fetchall()
        import_work = self.root / "old_import"
        create_workspace(self.live, import_work)
        result = initialize(self.live, self.backups)
        self.assertTrue(result["changed"])
        self.assertTrue(Path(result["backup"]).is_file())
        self.assertFalse(initialize(self.live, self.backups)["changed"])
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                before,
                db.execute("SELECT * FROM lexeme_relations ORDER BY id").fetchall(),
            )
            db.execute(
                "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type) VALUES(1,2,'paronym')"
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM relation_events").fetchone()[0], 1
            )
            db.execute("DELETE FROM lexeme_relations WHERE relation_type='paronym'")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertTrue(promotion_plan(self.live, import_work)["live_matches_baseline"])

    def test_staging_is_idempotent_and_does_not_change_relations_or_human_decisions(
        self,
    ):
        scan(self.live, self.work, model="test/model", provider=self.provider)
        first = stage(self.live, self.work, self.backups, confirmed=True)
        self.assertEqual(first["new_items"], 1)
        self.assertEqual(
            stage(self.live, self.work, self.backups, confirmed=True)["new_items"], 0
        )
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                db.execute(
                    "SELECT notes FROM lexeme_relations WHERE relation_type='synonym'"
                ).fetchone()[0],
                "Keep this note",
            )
            db.execute(
                "UPDATE paronym_review_items SET review_status='rejected',notes='Human rejected this'"
            )
        stage(self.live, self.work, self.backups, confirmed=True)
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                db.execute(
                    "SELECT review_status,notes FROM paronym_review_items"
                ).fetchone(),
                ("rejected", "Human rejected this"),
            )
            self.assertEqual(
                db.execute("SELECT notes FROM lexemes WHERE id=1").fetchone()[0],
                "Human note",
            )

    def test_stale_synonym_edits_are_not_staged(self):
        scan(self.live, self.work, model="test/model", provider=self.provider)
        with sqlite3.connect(self.live) as db:
            db.execute("UPDATE lexeme_relations SET notes='A newer human edit'")
        result = stage(self.live, self.work, self.backups, confirmed=True)
        self.assertEqual((result["new_items"], result["stale_proposals"]), (0, 1))

    def test_review_status_and_word_note_changes_do_not_invalidate_lexical_evidence(
        self,
    ):
        scan(self.live, self.work, model="test/model", provider=self.provider)
        with sqlite3.connect(self.live) as db:
            db.execute(
                "UPDATE lexemes SET human_status='followup',notes='New private note' WHERE id=1"
            )
        result = stage(self.live, self.work, self.backups, confirmed=True)
        self.assertEqual(result["new_items"], 1)

    def test_existing_paronym_without_a_synonym_is_not_requeued(self):
        initialize(self.live, self.backups)
        with sqlite3.connect(self.live) as db:
            db.execute("DELETE FROM lexeme_relations")
            db.execute(
                "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type,source_sense_id,target_sense_id) VALUES(1,2,'paronym',1,2)"
            )
        scan(self.live, self.work, model="test/model", provider=self.provider)
        result = stage(self.live, self.work, self.backups, confirmed=True)
        self.assertEqual((result["new_items"], result["existing_paronyms"]), (0, 1))

    def test_unknown_self_and_wrong_sense_proposals_cannot_become_edges(self):
        with read_database(self.live) as db:
            words = _inputs(db)
        source = words[0]
        link = {
            "target_lemma": "Несуществующий",
            "target_pos": "ADJF",
            "reason": "A model nomination outside the lexicon",
            "confidence": "high",
        }
        self.assertEqual(
            _validate({"results": [{"id": 1, "relations": [link]}]}, [source], words)[
                0
            ]["relations"],
            [],
        )
        for sid in (True, 999, 2):
            invalid = {**link, "target_lemma": "эффективный", "source_sense_id": sid}
            with self.subTest(sid=sid), self.assertRaises(ValueError):
                _validate(
                    {"results": [{"id": 1, "relations": [invalid]}]}, [source], words
                )
        with self.assertRaises(ValueError):
            _validate({"results": []}, [source], words)


if __name__ == "__main__":
    unittest.main()
