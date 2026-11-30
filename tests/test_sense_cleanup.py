"""Semantic review provenance and AI staging: real SQLite, fake provider only."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from processing.pos_repair import apply as repair_pos
from processing.sense_cleanup import (
    plan, initialize, suggest, stage, recover,
)
from processing.storage import read_database, write_database

ROOT = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class SenseCleanupTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "lexicon.db"
        self.backups = Path(self.temp.name) / "backups"
        self.workspace = Path(self.temp.name) / "suggestions"
        with sqlite3.connect(self.path) as db:
            db.executescript(ROOT.read_text(encoding="utf-8"))
            db.execute(
                """INSERT INTO lexemes(
                   id,lemma,pos,entry_type,human_status)
                   VALUES(10,'отработать','PRTF','word','kept')"""
            )
            db.execute(
                """INSERT INTO lexemes(
                   id,lemma,pos,entry_type,human_status)
                   VALUES(11,'отработать','VERB','word','kept')"""
            )
            db.execute(
                "INSERT INTO senses(id,lexeme_id,meaning) VALUES(21,10,'to finish a work shift')"
            )
            db.execute(
                "INSERT INTO senses(id,lexeme_id,meaning) VALUES(22,10,'to practise a skill')"
            )
            db.execute(
                "INSERT INTO senses(id,lexeme_id,meaning) VALUES(23,11,'to finish work')"
            )
            db.execute(
                "INSERT INTO examples(sense_id,russian,english) VALUES(21,'Он отработал смену.','He finished a shift.')"
            )
            db.execute(
                "INSERT INTO patterns(sense_id,pattern) VALUES(21,'отработать смену')"
            )
            db.execute(
                "INSERT INTO tags(name,category) VALUES('work','usage')"
            )
            db.execute(
                "INSERT INTO sense_tags(sense_id,tag_id) VALUES(21,1)"
            )
        self.repair_result = repair_pos(self.path, self.backups, confirmed=True)
        with read_database(self.path) as db:
            self.items = {
                row["meaning"]: row["id"]
                for row in db.execute(
                    "SELECT id,meaning FROM senses WHERE lexeme_id=11 AND active=0"
                )
            }
        self.candidate_id = self.items["to finish a work shift"]
        self.other_id = self.items["to practise a skill"]

    def test_repair_registers_senses_without_publication_and_plan_is_read_only(self):
        self.assertEqual(self.repair_result["changes"]["semantic_reviews_created"], 2)
        before = self.path.read_bytes()
        report = plan(self.path)
        self.assertEqual(report["total"], 2)
        self.assertEqual(report["counts"], {"pending": 2})
        self.assertEqual(report["words"], 1)
        self.assertEqual(before, self.path.read_bytes())
        with read_database(self.path) as db:
            row = db.execute(
                "SELECT source_lexeme_id,source_sense_id,initial_active FROM sense_cleanup_items WHERE sense_id=?",
                (self.candidate_id,),
            ).fetchone()
            self.assertEqual(tuple(row), (10, 21, 0))
        self.assertFalse(initialize(self.path, self.backups)["changed"])

    def test_one_ai_call_per_verb_then_stage_without_approving(self):
        calls = []
        def provider(prompt, model, executable, timeout):
            data = json.loads(prompt.split("INPUT JSON:\n")[-1])
            calls.append(data)
            return {
                "results": [
                    {"sense_id": item["id"],
                     "action": "merge" if item["meaning"] == "to finish a work shift" else "defer",
                     "target_sense_id": 23 if item["meaning"] == "to finish a work shift" else None,
                     "reason": "The verb usage overlaps the existing work meaning." if item["meaning"] == "to finish a work shift" else
                               "Different use; check the textbook context."}
                    for item in data["candidates"]
                ]
            }
        output = suggest(self.path, self.workspace, model="fake/model", limit=1,
                         provider=provider)
        self.assertEqual(len(calls), 1)
        self.assertEqual(output["counts"]["suggested_senses"], 2)
        self.assertEqual(plan(self.path)["suggestions_ready"], 0)
        before = self.path.read_bytes()
        rerun = suggest(self.path, self.workspace, model="fake/model", limit=1,
                        provider=provider)
        self.assertEqual(len(calls), 1)
        self.assertEqual(rerun["counts"]["cached_words"], 1)
        self.assertEqual(self.path.read_bytes(), before)

        staged = stage(self.path, self.backups, self.workspace, confirmed=True)
        self.assertEqual(staged["staged"], 2)
        self.assertEqual(plan(self.path)["suggestions_ready"], 2)
        with read_database(self.path) as db:
            self.assertEqual(db.execute(
                "SELECT status FROM sense_cleanup_items WHERE sense_id=?",
                (self.candidate_id,),
            ).fetchone()[0], "pending")
            self.assertEqual(db.execute(
                "SELECT suggested_target_id FROM sense_cleanup_items WHERE sense_id=?",
                (self.candidate_id,),
            ).fetchone()[0], 23)
            self.assertEqual(db.execute(
                "SELECT active FROM senses WHERE id=?", (self.candidate_id,),
            ).fetchone()[0], 0)

    def test_stale_ai_suggestion_not_staged_after_human_change(self):
        def provider(prompt, model, executable, timeout):
            data = json.loads(prompt.split("INPUT JSON:\n")[-1])
            return {"results": [
                {"sense_id": item["id"], "action": "defer", "target_sense_id": None,
                 "reason": "Insufficient technical context."}
                for item in data["candidates"]
            ]}
        suggest(self.path, self.workspace, model="fake/model", provider=provider)
        with write_database(self.path) as db:
            db.execute(
                "UPDATE senses SET description='Human revision' WHERE id=23"
            )
        self.assertEqual(stage(
            self.path, self.backups, self.workspace, confirmed=True
        )["staged"], 0)

    def test_recovery_for_preexisting_archived_copies_is_conservative(self):
        with write_database(self.path) as db:
            db.execute("DELETE FROM sense_cleanup_items")
        recovered = recover(self.path, self.backups, confirmed=True)
        self.assertEqual(recovered["counts"]["recovered"], 2)
        self.assertEqual(plan(self.path)["counts"], {"pending": 2})
        again = recover(self.path, self.backups, confirmed=True)
        self.assertEqual(again["counts"].get("recovered", 0), 0)

    def test_invalid_ai_response_never_stages(self):
        bad = lambda prompt, model, executable, timeout: {
            "results": [{"sense_id": 999, "action": "merge",
                         "target_sense_id": 23, "reason": "Invalid id"}]
        }
        output = suggest(self.path, self.workspace, model="fake/model",
                         provider=bad, limit=1)
        self.assertEqual(output["counts"]["invalid_words"], 1)
        self.assertEqual(output["staged_senses"], 0)
        self.assertEqual(plan(self.path)["suggestions_ready"], 0)


if __name__ == "__main__":
    unittest.main()
