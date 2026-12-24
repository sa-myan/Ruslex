import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lexicon_core import repair, book_refs, reference_review as queue
from processing import paradigms, morphology_references as search, book_finish
from processing.storage import write_database, read_database


class MorphologyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.live = self.root / "live.db"
        with sqlite3.connect(self.live) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            db.executescript(paradigms.SCHEMA)
            repair.migrate(db)
            db.executescript("""
                INSERT INTO books VALUES(1,'First',''),(2,'Second','');
                INSERT INTO pages VALUES
                (1,1,4,2,'У меня нет де́нег. Том пошёл домой.','test'),
                (2,1,5,3,'Деньгами делу не поможешь.','test'),
                (3,2,6,4,'На том столе лежит книга.','test'),
                (4,2,7,5,'Денежный вопрос. Книгами не торгуем.','test');
                INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
                    (1,'деньги','NOUN','word'),(2,'том','NOUN','word'),(3,'книга','NOUN','word');
                INSERT INTO senses(id,lexeme_id,meaning) VALUES
                    (1,1,'money'),(2,2,'volume'),(3,3,'book');
                INSERT INTO lexeme_book_refs VALUES(1,1,'деньги','derived'),(2,1,'том','import'),(3,3,'книга','import');
                INSERT INTO lexeme_forms(lexeme_id,lemma_at_generation,pos_at_generation,form,form_key,grammemes,created_at) VALUES
                    (1,'деньги','NOUN','денег','денег','plur,gent','now'),
                    (1,'деньги','NOUN','деньгами','деньгами','plur,ablt','now'),
                    (1,'деньга','NOUN','вопрос','вопрос','stale','now'),
                    (3,'книга','NOUN','книгами','книгами','plur,ablt','now');
            """)
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                book_refs.prior_row(
                    (2, 1, "Том"),
                    "fp",
                    "remove",
                    "A person's name, not the noun.",
                    "old",
                ),
            )
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                book_refs.prior_row(
                    (2, 3, "том"), "fp", "remove", "A demonstrative form.", "old"
                ),
            )

    def scan(self, **kwargs):
        with patch.object(
            paradigms, "analyzer", return_value=unittest.mock.Mock(parse=lambda _: [])
        ):
            return search.reconcile(self.live, self.root / "backups", **kwargs)

    def decide(self, db, item, action):
        return queue.decide(
            db,
            item["id"],
            {
                "snapshot": item["snapshot"],
                "status": item["status"],
                "action": action,
                "passage": 0,
            },
            "editor",
        )

    def test_read_only_offline_scan_reports_inflections_and_vetoes(self):
        before = self.live.read_bytes()
        report = self.scan(entry_ids=[1, 2, 3])
        self.assertEqual(self.live.read_bytes(), before)
        self.assertEqual(report["entries_with_other_forms_only"], 1)
        self.assertEqual(report["entries_with_headword_hits"], 2)
        self.assertEqual(report["entry_book_pairs_for_review"], 2)
        self.assertEqual(report["new_review_candidates"], 4)
        self.assertEqual(report["match_counts"]["pages_blocked"], 2)
        self.assertEqual(report["proposed_references"], [])
        self.assertEqual(report["ai_calls"], 0)
        self.assertEqual(report["entries"][0]["matches"][0]["surface"], "денег")

    def test_pair_approval_is_idempotent_and_has_no_example_side_effects(self):
        report = self.scan(confirmed=True)
        self.assertTrue(Path(report["backup"]).exists())
        self.assertEqual(self.scan(confirmed=True)["live_mutation"], "none")
        with write_database(self.live) as db:
            self.assertEqual(queue.counts(db), {"pending": 2})
            self.assertEqual(
                list(db.execute("SELECT * FROM lexeme_book_occurrences")), []
            )
            item = queue.next_item(db, "pending", 0)
            if item["lexeme_id"] != 1:
                item = queue.next_item(db, "pending", item["cursor"])
            self.assertEqual(item["alternatives"], 2)
            self.assertIn("де́нег", item["passages"][0])
            self.assertFalse(item["stale"])
            self.assertEqual(
                queue.next_item(db, "pending", item["cursor"] - 1, 1)["surface"],
                "деньгами",
            )
            self.decide(db, item, "approve")
            self.assertEqual(queue.counts(db), {"pending": 1})
            with self.assertRaises(ValueError):
                self.decide(db, item, "approve")
            self.assertEqual(list(db.execute("SELECT * FROM lexeme_pages")), [])
            self.assertEqual(
                [
                    tuple(r)
                    for r in db.execute(
                        "SELECT lexeme_id,page_id FROM lexeme_book_occurrences"
                    )
                ],
                [(1, 1)],
            )
            db.execute("UPDATE senses SET meaning='changed' WHERE id=1")
            self.assertFalse(
                db.execute("SELECT * FROM lexeme_book_occurrences").fetchone()
            )

    def test_defer_reject_and_changed_ocr(self):
        self.scan(confirmed=True, entry_ids=[1])
        with write_database(self.live) as db:
            item = queue.next_item(db, "pending", 0)
            self.decide(db, item, "defer")
            self.assertEqual(queue.counts(db), {"deferred": 1})
            item = queue.next_item(db, "deferred", 0)
            self.decide(db, item, "reject")
            next_item = queue.next_item(db, "deferred", 0)
            self.assertEqual(next_item["surface"], "деньгами")
            db.execute("UPDATE pages SET markdown='Теперь другой текст.' WHERE id=2")
            self.assertTrue(queue.next_item(db, "deferred", 0)["stale"])
            with self.assertRaises(ValueError):
                self.decide(db, next_item, "approve")
        report = self.scan(confirmed=True, entry_ids=[1])
        self.assertEqual(report["new_review_candidates"], 0)
        with read_database(self.live) as db:
            self.assertEqual(queue.counts(db), {})
        self.assertEqual(report["match_counts"]["pages_blocked"], 1)

    def test_scope_full_and_new_book_only(self):
        with write_database(self.live) as db:
            db.execute("INSERT INTO lexeme_pages VALUES(3,1,'книга','existing',1)")
        self.assertEqual(self.scan(entry_ids=[3])["entries_scanned"], 0)
        self.assertEqual(
            self.scan(all_books=True, entry_ids=[3])["new_review_candidates"], 2
        )
        self.assertEqual(
            self.scan(book_id=1, entry_ids=[3])["new_review_candidates"], 0
        )
        self.assertEqual(
            self.scan(book_id=2, entry_ids=[3])["new_review_candidates"], 2
        )

    def test_unique_glossary_and_human_resolution_of_uncertainty(self):
        with write_database(self.live) as db:
            db.execute("UPDATE pages SET markdown='книга — book' WHERE id=3")
            item = {
                "word": {
                    "id": 1,
                    "lemma": "деньги",
                    "pos": "NOUN",
                    "entry_type": "word",
                },
                "page": db.execute("SELECT markdown FROM pages WHERE id=1").fetchone()[
                    0
                ],
                "link": {"lexeme_id": 1, "page_id": 1, "surface": "денег"},
                "meanings": repair.rows(
                    db, "SELECT id,meaning,description FROM senses WHERE id=1"
                ),
            }
            row = book_refs.check_row(
                item,
                {"decision": "uncertain", "confidence": "low", "reason": "unclear"},
                "old",
            )
            db.execute(
                "INSERT INTO lexeme_book_checks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", row
            )
        result = self.scan(confirmed=True)
        self.assertEqual(result["applied_references"], 1)
        with write_database(self.live) as db:
            self.assertEqual(queue.counts(db), {"pending": 1})
            item = queue.next_item(db, "pending", 0)
            self.assertEqual(item["prior"], ["unclear"])
            self.decide(db, item, "approve")
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_book_occurrences").fetchone()[
                    0
                ],
                2,
            )
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM lexeme_book_checks WHERE decision='uncertain'"
                ).fetchone()
            )

    def test_book_receipt_and_v5_upgrade(self):
        with sqlite3.connect(self.live) as db:
            db.execute("DROP TABLE book_reference_review")
            db.execute("DELETE FROM _rx_versions WHERE version=6")
            db.commit()
            before = list(db.execute("SELECT * FROM lexeme_book_prior"))
            repair.migrate(db)
            self.assertEqual(
                before, list(db.execute("SELECT * FROM lexeme_book_prior"))
            )
            self.assertFalse(repair.migrate(db)["changed"])
        with patch("processing.book_stress._context", return_value={"book": "First"}):
            self.assertTrue(
                search.finish(self.live, self.root, self.root / "backups")[
                    "legacy_not_required"
                ]
            )
            book_finish.enroll(self.root, "First", references=True)
            with patch.object(
                paradigms,
                "analyzer",
                return_value=unittest.mock.Mock(parse=lambda _: []),
            ):
                result = search.finish(self.live, self.root, self.root / "backups")
            self.assertTrue(result["completed"])
            self.assertEqual(result["pages_scanned"], 2)
            self.assertTrue(
                search.finish(self.live, self.root, self.root / "backups")[
                    "already_completed"
                ]
            )

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "pymorphy3 unavailable")
    def test_real_pymorphy_plural_and_irregular(self):
        morph = paradigms.analyzer()
        money = set(search.expansions("деньги", "NOUN", morph))
        self.assertIn("денег", money)
        self.assertNotIn("деньгу", money)
        self.assertIn("людей", set(search.expansions("человек", "NOUN", morph)))
        self.assertIn("шёл", set(search.expansions("идти", "VERB", morph)))

    def test_changed_during_backup_rolls_back_staging(self):
        def concurrent_edit(*args):
            with sqlite3.connect(self.live) as db:
                db.execute("UPDATE senses SET meaning='edit' WHERE id=1")
            return self.root / "copy.db"

        with patch.object(search, "_backup", side_effect=concurrent_edit):
            with self.assertRaisesRegex(RuntimeError, "changed during staging"):
                self.scan(confirmed=True)
        with read_database(self.live) as db:
            self.assertEqual(queue.counts(db), {})

    def test_no_hit_labels_are_scoped_and_invalidated(self):
        with write_database(self.live) as db:
            db.execute("UPDATE pages SET markdown='Иные слова.'")
        self.scan(confirmed=True, book_id=1)
        with read_database(self.live) as db:
            self.assertEqual(list(db.execute(queue.NO_HITS)), [])
        self.scan(confirmed=True)
        with write_database(self.live) as db:
            self.assertEqual({r[0] for r in db.execute(queue.NO_HITS)}, {1, 2, 3})
            db.execute("INSERT INTO pages VALUES(5,1,18,17,'Новая книга','test')")
            self.assertEqual(list(db.execute(queue.NO_HITS)), [])

    def test_example_only_and_explicit_rejections_are_distinct(self):
        with write_database(self.live) as db:
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                book_refs.prior_row(
                    (1, 1, "денег"),
                    "audit",
                    "remove",
                    "Form drill with no usage example.",
                    "audit",
                ),
            )
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                book_refs.prior_row(
                    (1, 2, "деньгами"),
                    "audit",
                    "remove",
                    "Wrong meaning and no context.",
                    "audit",
                ),
            )
        self.scan(confirmed=True, entry_ids=[1])
        with write_database(self.live) as db:
            item = queue.next_item(db, "pending", 0)
            self.assertEqual(item["alternatives"], 1)
            self.decide(db, item, "approve")
            self.assertEqual(
                list(
                    map(
                        tuple,
                        db.execute(
                            "SELECT page_id,blocks FROM lexeme_book_prior WHERE lexeme_id=1 ORDER BY page_id"
                        ),
                    )
                ),
                [(1, 0), (2, 1)],
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 0
            )

    def test_future_rejected_example_does_not_erase_independent_membership(self):
        from processing import quality

        with write_database(self.live) as db:
            db.execute("UPDATE pages SET markdown='книга — книги — книг' WHERE id=3")
            db.execute(
                "INSERT INTO _rx_evidence_candidates VALUES(3,3,'книги','forms',1)"
            )

        def provider(*args):
            return {
                "decision": "remove",
                "confidence": "high",
                "reason": "Form drill with no usage example.",
                "membership": {
                    "decision": "present",
                    "confidence": "high",
                    "excerpt": "книга — книги — книг",
                    "reason": "Explicit declension paradigm.",
                },
            }

        work = self.root / "quality"
        quality.run(
            self.live,
            work,
            kind="evidence",
            model="test",
            only_candidates=True,
            provider=provider,
        )
        quality.apply(self.live, work, self.root / "backups", confirmed=True)
        with read_database(self.live) as db:
            self.assertEqual(
                list(
                    map(
                        tuple,
                        db.execute(
                            "SELECT lexeme_id,page_id FROM lexeme_book_occurrences"
                        ),
                    )
                ),
                [(3, 3)],
            )
            self.assertFalse(db.execute("SELECT * FROM lexeme_pages").fetchone())

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "pymorphy3 unavailable")
    def test_end_to_end_without_saved_paradigms(self):
        with write_database(self.live) as db:
            db.execute("DELETE FROM lexeme_forms")
            db.execute(
                "INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES(4,'идти','VERB','word')"
            )
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(4,'go')")
            db.execute("INSERT INTO lexeme_book_refs VALUES(4,1,'идти','import')")
            db.execute(
                "UPDATE pages SET markdown='У него нет денег. Он шел домой.' WHERE id=1"
            )
        report = search.reconcile(
            self.live, self.root / "backups", entry_ids=[1, 4], confirmed=True
        )
        self.assertEqual(report["entries_with_other_forms_only"], 2)
        self.assertEqual(report["match_counts"]["е/ё variant"], 1)
        self.assertEqual(report["applied_references"], 0)
        self.assertEqual(report["entry_book_pairs_for_review"], 2)
