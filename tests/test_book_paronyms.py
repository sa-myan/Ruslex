"""Test incremental book finish against an isolated dictionary and paid-result stand-ins."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from processing import book_finish, book_paronyms, paronyms, relationship_review
from processing.promotion import create_workspace
from processing.pronunciations import initialize
from processing.storage import atomic_json
from processing.book_status import status

SCHEMA = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class BookParonymTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.live = self.root / "live.db"
        self.work = self.root / "book"
        self.backups = self.root / "backups"
        with sqlite3.connect(self.live) as db:
            db.executescript(SCHEMA.read_text())
            db.execute("INSERT INTO books(id,title) VALUES(1,'Book')")
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(1,'эффектный','ADJF')")
            db.execute("INSERT INTO senses(id,lexeme_id,meaning) VALUES(1,1,'impressive')")
        initialize(self.live, self.backups)
        paronyms.initialize(self.live, self.backups)
        create_workspace(self.live, self.work)
        self.seen = []
        # Pretend an existing whole-dictionary audit was already paid for.
        self.old_audit = self.root / "paronyms_all_v1"
        paronyms.scan(self.live, self.old_audit, model="old/model",
                      provider=lambda *a: {"results": [{"id": 1, "relations": []}]})
        self.old_files = self.old_audit_files()
        self.record("book-run-settings.json", {"book": "Book", "model": "new/model"})
        self.record("book_completion.json", {"book": "Book", "expressions_scanned": True,
                    "relationships_completed": True, "constructions_completed": True})
        self.record("promotion.json", {"promoted": True})
        self.record("book_aftercare_completion.json", {"book": "Book", "all_stages_completed": True})
        self.record("headword_ai_completion.json", {"book": "Book"})
        self.record("family_completion.json", {"book": "Book", "completed": True})

    def record(self, name, data):
        atomic_json(self.work / name, data)

    def old_audit_files(self):
        return {str(p.relative_to(self.old_audit)): p.read_bytes()
                for p in self.old_audit.rglob("*") if p.is_file()}

    def add_new(self):
        for path in (self.work / "candidate.db", self.live):
            with sqlite3.connect(path) as db:
                db.executemany("INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES(?,?,?,?)", [
                    (2, "эффективный", "ADJF", "word"),
                    (3, "стол", "NOUN", "word"),
                    (4, "вот так", "EXPRESSION", "expression")])
                db.execute("INSERT INTO senses(id,lexeme_id,meaning) VALUES(2,2,'effective')")
        # A word introduced elsewhere after this book is not a source.
        with sqlite3.connect(self.live) as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(5,'друг','NOUN')")
        book_finish.enroll(self.work, "Book")
        self.record(book_finish.STRESS_SUGGESTIONS, {"book": "Book", "completed": True})

    def provider(self, prompt, model, executable, timeout):
        batch = json.loads(prompt.split("INPUT:\n", 1)[1])
        self.seen.extend(row["id"] for row in batch)
        self.assertEqual(model, "new/model")
        results = []
        for row in batch:
            relations = []
            if row["id"] == 2:
                self.assertTrue(any(x["id"] == 1 for x in row["candidates"]))
                relations = [{"target_lemma": "эффектный", "target_pos": "ADJF",
                              "source_sense_id": 2, "target_sense_id": 1,
                              "confidence": "high", "reason": "Effective versus impressive appearance."}]
            results.append({"id": row["id"], "relations": relations})
        return {"results": results}

    def test_new_sources_only_resume_and_stage_idempotently(self):
        self.add_new()
        before = self.live.read_bytes()
        first = book_paronyms.run(self.live, self.work, max_batches=1, batch_size=1, provider=self.provider)
        self.assertEqual((first["reviewed_words"], first["remaining_words"]), (1, 1))
        self.assertEqual(self.live.read_bytes(), before)
        self.assertEqual(status(self.work, "Book")["paronym_progress"]["remaining_words"], 1)
        with self.assertRaisesRegex(RuntimeError, "Complete all"):
            book_paronyms.apply(self.live, self.work, self.backups, confirmed=True)
        second = book_paronyms.run(self.live, self.work, batch_size=1, provider=self.provider)
        self.assertTrue(second["complete"])
        self.assertEqual(self.seen, [2, 3])
        self.assertFalse(status(self.work, "Book")["all_automatic_stages_complete"])
        result = book_paronyms.apply(self.live, self.work, self.backups, confirmed=True)
        self.assertEqual(result["new_items"], 1)
        self.assertTrue(status(self.work, "Book")["all_automatic_stages_complete"])
        with sqlite3.connect(self.live) as db:
            self.assertEqual(db.execute("SELECT source_lexeme_id,target_lexeme_id,source_sense_id,target_sense_id FROM paronym_review_items").fetchall(), [(1,2,1,2)])
            db.execute("UPDATE paronym_review_items SET review_status='rejected',notes='human decision'")
        before = self.live.read_bytes()
        self.assertTrue(book_paronyms.run(self.live, self.work,
            provider=lambda *a: self.fail("Already completed audit called AI"))["already_completed"])
        # Simulate interruption between committed staging and recording receipt.
        (self.work / book_finish.PARONYMS).unlink()
        again = book_paronyms.apply(self.live, self.work, self.backups, confirmed=True)
        self.assertEqual(again["new_items"], 0)
        self.assertEqual(again["existing_reviews"], 1)
        self.assertEqual(self.live.read_bytes(), before)
        self.assertEqual(self.old_audit_files(), self.old_files)

    def test_existing_generic_review_not_duplicated(self):
        self.add_new()
        relationship_review.initialize(self.live, self.backups)
        with sqlite3.connect(self.live) as db:
            db.execute("""INSERT INTO relationship_review_items
                (proposal_key,book_id,source_lexeme_id,target_lexeme_id,relation_type,
                 source_sense_id,target_sense_id,reason,created_at,review_status)
                VALUES('prior',1,1,2,'paronym',1,2,'old explanation','now','rejected')""")
        book_paronyms.run(self.live, self.work, provider=self.provider)
        result = book_paronyms.apply(self.live, self.work, self.backups, confirmed=True)
        self.assertEqual(result["existing_reviews"], 1)
        self.assertEqual(result["new_items"], 0)
        with sqlite3.connect(self.live) as db:
            self.assertEqual(db.execute("SELECT reason,review_status FROM relationship_review_items").fetchall(), [("old explanation", "rejected")])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM paronym_review_items").fetchone()[0], 0)

    def test_no_new_words_and_finished_legacy_never_call_ai(self):
        book_finish.enroll_unfinished(self.work, "Book")
        self.assertFalse(book_finish.required(self.work, "Book"))
        self.assertTrue(book_paronyms.run(self.live, self.work,
            provider=lambda *a: self.fail("Legacy audit rerun"))["legacy_not_required"])
        self.assertFalse((self.work / book_paronyms.AUDIT).exists())
        self.assertTrue(status(self.work, "Book")["all_automatic_stages_complete"])
        book_finish.enroll(self.work, "Book")
        before = self.live.read_bytes()
        result = book_paronyms.run(self.live, self.work, provider=lambda *a: self.fail("No new words"))
        self.assertTrue(result["complete"])
        self.assertEqual(result["total_words"], 0)
        applied = book_paronyms.apply(self.live, self.work, self.backups, confirmed=True)
        self.assertIsNone(applied["backup"])
        self.assertEqual(self.live.read_bytes(), before)

    def test_stale_live_pair_skipped_without_repeating_paid_scan(self):
        self.add_new()
        book_paronyms.run(self.live, self.work, provider=self.provider)
        with sqlite3.connect(self.live) as db:
            db.execute("UPDATE senses SET meaning='changed' WHERE id=2")
        result = book_paronyms.apply(self.live, self.work, self.backups, confirmed=True)
        self.assertEqual(result["stale_proposals"], 1)
        self.assertEqual(result["new_items"], 0)
        self.assertEqual(self.seen, [2, 3])

    def test_one_queue_for_book_nominations_and_specific_new_word_votes(self):
        self.add_new()
        for path in (self.live, self.work / "candidate.db"):
            with sqlite3.connect(path) as db:
                db.execute("INSERT INTO pages VALUES(1,1,1,1,'эффективный','fixture')")
                db.execute(
                    "INSERT INTO lexeme_pages VALUES(2,1,'эффективный','эффективный',1)"
                )
        path = self.work / "book_relationships_review.json"
        self.record(
            path.name,
            dict(
                book="Book",
                needs_review=[
                    dict(
                        source_id=2,
                        target_id=target,
                        type="paronym",
                        confidence="high",
                        reason="Original nomination from the book.",
                    )
                    for target in [1, 3]
                ],
            ),
        )
        original = path.read_bytes()
        self.assertEqual(
            paronyms.ordered_reason(
                "The first means effective.",
                {
                    "words": [
                        {"id": 1, "lemma": "эффектный"},
                        {"id": 2, "lemma": "эффективный"},
                    ],
                },
                2,
            ),
            "эффективный / эффектный — The first means effective.",
        )
        relationship_review.initialize(self.live, self.backups)
        generic = relationship_review.stage(
            self.live, path, self.backups, confirmed=True, dedicated_paronyms=True
        )
        self.assertEqual(generic["new_items"], 0)
        book_paronyms.run(self.live, self.work, provider=self.provider)
        result = book_paronyms.apply(self.live, self.work, self.backups, confirmed=True)
        self.assertEqual(result["overlapping_scopes"], 1)
        self.assertEqual(result["new_items"], 2)
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                db.execute(
                    """SELECT source_lexeme_id,target_lexeme_id,
                source_sense_id,target_sense_id FROM paronym_review_items ORDER BY id"""
                ).fetchall(),
                [(1, 2, 1, 2), (2, 3, None, None)],
            )
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.old_audit_files(), self.old_files)
