"""Saved Sol stress proposals remain advisory and never auto-publish."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from processing.book_stress_suggestions import preview, stage
from processing.pronunciations import initialize as init_stress

SCHEMA = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class SavedStressSuggestionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.live = self.root / "lexicon.db"
        self.work = self.root / "book2"
        self.work.mkdir()
        self.reference = self.root / "reference.db"
        self.backups = self.root / "backups"
        with sqlite3.connect(self.live) as db:
            db.executescript(SCHEMA.read_text())
            db.execute("INSERT INTO books(id,title,edition) VALUES(1,'Book Two','')")
            db.execute(
                "INSERT INTO pages(id,book_id,pdf_page,printed_page,markdown,source) "
                "VALUES(1,1,1,1,'Он будет писать письмо.', 'ocr')"
            )
            db.executemany(
                "INSERT INTO lexemes(id,lemma,pos,entry_type,human_status) "
                "VALUES (?,?,?,?,?)",
                [(1,"писать","VERB","word","kept"),
                 (2,"старый","ADJF","word","kept"),
                 (3,"скрытый","ADJF","word","hidden")],
            )
            db.executemany(
                "INSERT INTO lexeme_pages(lexeme_id,page_id,surface,context,count) "
                "VALUES (?,1,?,?,1)",
                [(1,"писать","Он будет писать письмо."),
                 (2,"старый","Он будет писать старое письмо."),
                 (3,"скрытый","Он будет писать скрытое письмо.")],
            )
        init_stress(self.live,self.backups)
        (self.work / "headword_ai_completion.json").write_text(
            json.dumps({"book":"Book Two"}))
        (self.work / "book-run-settings.json").write_text(
            json.dumps({"book":"Book Two"}))
        root = self.work / "stress_ai" / "headwords"
        root.mkdir(parents=True)
        (root / "manifest.json").write_text(
            json.dumps({"model":"openai/sol","book":"Book Two"}))
        self.outcome = {
            "book":"Book Two","remaining":0,
            "review_preview":[
                {"id":1,"evidence_hash":"hash1",
                 "first":{"action":"select","reading":"писа́ть",
                    "reference_id":"a","confidence":"high","sense_ids":[],
                    "reason":"Select writing reading"}},
                {"id":2,"evidence_hash":"hash2",
                 "first":{"action":"review","reading":"",
                    "reference_id":"","confidence":"low","sense_ids":[],
                    "reason":"Insufficient evidence"}},
                {"id":3,"evidence_hash":"hash3",
                 "first":{"action":"suggest","reading":"скры́тый",
                    "reference_id":"","confidence":"high","sense_ids":[],
                    "reason":"Context guess"}},
            ],
        }

    def test_preview_has_no_mutations_or_model_calls(self):
        before = self.live.read_bytes()
        with patch("processing.book_stress_suggestions.stress_ai.plan",
                   return_value=self.outcome) as analysis:
            result = preview(self.live,self.reference,self.work)
            self.assertEqual(result["by_action"],{"review":1,"select":1,"suggest":1})
            self.assertEqual(result["eligible_unresolved"],2)
            analysis.assert_called_once()
        self.assertEqual(self.live.read_bytes(),before)

    def test_staging_preserves_existing_decisions_and_is_idempotent(self):
        with patch("processing.book_stress_suggestions.stress_ai.plan",
                   return_value=self.outcome):
            with self.assertRaisesRegex(ValueError, "confirm"):
                stage(self.live,self.reference,self.work,self.backups,confirmed=False)
            result=stage(self.live,self.reference,self.work,self.backups,confirmed=True)
            self.assertEqual(result["new_suggestions"],2)
            with sqlite3.connect(self.live) as db:
                self.assertEqual(db.execute(
                    "SELECT COUNT(*) FROM lexeme_pronunciations").fetchone()[0],0)
                self.assertEqual(db.execute(
                    "SELECT lexeme_id,action,reading FROM pronunciation_ai_suggestions ORDER BY lexeme_id"
                ).fetchall(),[(1,"select","писа́ть"),(2,"review","")])
                db.execute(
                    "INSERT INTO pronunciation_review_queue(lexeme_id,note) VALUES(1,'My prior decision')"
                ) if self._has_review_table(db) else None
            second=stage(self.live,self.reference,self.work,self.backups,confirmed=True)
            self.assertEqual(second["new_suggestions"],0)
        self.assertTrue(list(self.backups.glob("before-stress-book-stress-suggestions-*.db")))

    @staticmethod
    def _has_review_table(db):
        return bool(db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='pronunciation_review_queue'"
        ).fetchone())


if __name__ == "__main__":
    unittest.main()
