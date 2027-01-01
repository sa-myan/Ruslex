"""Book relationship proposals must remain reviewable and non-destructive."""
from __future__ import annotations
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from processing.relationship_review import initialize, preview, stage, installed
from processing.storage import write_database

SCHEMA = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class RelationshipReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "live.db"
        with sqlite3.connect(self.db) as db:
            db.executescript(SCHEMA.read_text(encoding="utf-8"))
            db.execute("INSERT INTO books(id,title,edition) VALUES(1,'Book 2','')")
            db.execute(
                "INSERT INTO pages(id,book_id,pdf_page,printed_page,markdown,source) "
                "VALUES(1,1,7,7,'Он будет читать и прочитать.', 'ocr')"
            )
            db.execute(
                "INSERT INTO lexemes(id,lemma,pos,entry_type,human_status,notes,aspect) "
                "VALUES(1,'читать','VERB','word','kept','human data','imperfective')"
            )
            db.execute(
                "INSERT INTO lexemes(id,lemma,pos,entry_type,human_status,notes,aspect) "
                "VALUES(2,'прочитать','VERB','word','kept','another human note','perfective')"
            )
            db.execute("INSERT INTO senses(id,lexeme_id,meaning) VALUES(1,1,'read')")
            db.execute("INSERT INTO senses(id,lexeme_id,meaning) VALUES(2,2,'finish reading')")
            db.execute(
                "INSERT INTO lexeme_pages(lexeme_id,page_id,surface,context,count) "
                "VALUES(1,1,'читать','Он будет читать и прочитать.',1)"
            )
        self.report = self.root / "report.json"
        self.proposal = {
            "source_id": 1, "target_id": 2, "type": "aspect_pair",
            "source_sense_id": 1, "target_sense_id": 2,
            "reason": "Two aspectual meanings", "review_reason": "Check semantic alignment",
        }
        self.report.write_text(json.dumps({
            "book": "Book 2", "needs_review": [self.proposal],
        }), encoding="utf-8")

    def test_stage_does_not_approve_or_edit_existing_words(self):
        before = self.db.read_bytes()
        view = preview(self.db, self.report)
        self.assertEqual(len(view["validated"]), 1)
        self.assertEqual(self.db.read_bytes(), before)
        init = initialize(self.db, self.root / "backups")
        self.assertTrue(init["changed"])
        first = stage(self.db, self.report, self.root / "backups", confirmed=True)
        second = stage(self.db, self.report, self.root / "backups", confirmed=True)
        self.assertEqual(first["new_items"], 1)
        self.assertEqual(second["new_items"], 0)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute(
                "SELECT review_status FROM relationship_review_items"
            ).fetchone()[0], "pending")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM lexeme_relations").fetchone()[0], 0)
            self.assertEqual(
                db.execute("SELECT notes FROM lexemes WHERE id=1").fetchone()[0],
                "human data"
            )
            db.execute(
                "UPDATE relationship_review_items SET review_status='rejected',notes='Human rejected'"
            )
            db.commit()
        repeated = stage(self.db, self.report, self.root / "backups", confirmed=True)
        self.assertEqual(repeated["new_items"], 0)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute(
                "SELECT review_status,notes FROM relationship_review_items"
            ).fetchone(), ("rejected", "Human rejected"))

    def test_audit_identifies_conflicting_scopes_without_reopening_rejections(self):
        from dictionary.paronym_data import SCHEMA as PARONYMS
        from lexicon_core import relationship_audit as checks
        from processing import review_check
        initialize(self.db, self.root / "backups")
        with sqlite3.connect(self.db) as db:
            db.executescript(PARONYMS)
            db.executescript("""
                INSERT INTO paronym_review_items(id,proposal_key,source_lexeme_id,target_lexeme_id,
                    source_sense_id,target_sense_id,source_snapshot,reason,model,created_at)
                VALUES(1,'p',1,2,1,2,'{}','Test','old','now');
                INSERT INTO relationship_review_items(id,proposal_key,book_id,source_lexeme_id,target_lexeme_id,
                    relation_type,source_sense_id,target_sense_id,created_at)
                VALUES(1,'r',1,2,1,'paronym',2,1,'now'),
                      (2,'r2',1,1,2,'paronym',1,NULL,'now');
            """)
            self.assertEqual({r["id"] for r in checks.project(checks.proposals(db))},{3,4})
            db.execute("UPDATE relationship_review_items SET review_status='rejected' WHERE id=1")
            self.assertEqual([r["id"] for r in checks.project(checks.proposals(db))],[4])
            db.execute("UPDATE senses SET meaning=' ' WHERE id=2")
            self.assertEqual([r["id"] for r in checks.gaps(db)], [2])
        before = self.db.read_bytes()
        calls = []
        def vote(prompt,*args):
            calls.append(prompt)
            self.assertNotIn("human data",prompt)
            self.assertNotIn("rejected",prompt)
            return dict(vote="approve",confidence="high",reason="Synthetic disagreement.")
        first = review_check.inspect(self.db,self.root,"test/fixture",vote)
        self.assertGreater(first["advice"],0)
        self.assertEqual(review_check.inspect(self.db,self.root,"test/fixture",vote)["new_opinions"],0)
        self.assertEqual(first["new_opinions"],len(calls))
        self.assertEqual(before,self.db.read_bytes())
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE senses SET meaning='different reading' WHERE id=2")
        self.assertEqual(review_check.inspect(self.db,self.root)["advice"],0)

    def test_invalid_or_missing_source_is_not_staged(self):
        initialize(self.db, self.root / "backups")
        bogus = {**self.proposal, "source_sense_id": 999}
        self.report.write_text(json.dumps({
            "book": "Book 2", "needs_review": [bogus],
        }), encoding="utf-8")
        self.assertEqual(preview(self.db, self.report)["discarded_invalid"], 1)
        self.assertEqual(stage(self.db, self.report, self.root / "backups",
                               confirmed=True)["new_items"], 0)
        with write_database(self.db) as db:
            db.execute("DELETE FROM lexeme_pages")
        self.report.write_text(json.dumps({
            "book": "Book 2", "needs_review": [self.proposal],
        }), encoding="utf-8")
        self.assertEqual(preview(self.db, self.report)["discarded_invalid"], 1)

    def test_required_confirmation(self):
        initialize(self.db, self.root / "backups")
        with self.assertRaisesRegex(ValueError, "confirm"):
            stage(self.db, self.report, self.root / "backups", confirmed=False)


if __name__ == "__main__":
    unittest.main()
