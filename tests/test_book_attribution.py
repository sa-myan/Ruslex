import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lexicon_core import repair, book_refs, reference_review as review
from processing import (
    book_attribution as links,
    book_finish,
    morphology_references as scan,
    paradigms,
)
from processing.storage import write_database, read_database


class AttributionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.live = self.work / "live.db"
        self.backups = self.work / "backups"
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
                (1,1,1,1,'Мы кормим ко́шек. Ботинки, яблоки, шарф.','test'),
                (2,2,1,1,'Тут спит кошка.','test');
                INSERT INTO lexemes(id,lemma,pos) VALUES(1,'кошка','NOUN'),(2,'ботинок','NOUN');
                INSERT INTO lexeme_book_refs VALUES(1,1,'кошек','import'),(2,1,'ботинки','import');
                INSERT INTO lexeme_book_prior VALUES(2,1,'ботинки','fp','remove','Only a sorting list.','manual',1);
            """)

    def test_additive_upgrade_from_nine_and_refresh(self):
        with write_database(self.live) as db:
            db.executescript("""DELETE FROM _rx_versions WHERE version=10;
                DROP VIEW lexeme_book_occurrences;
                DROP VIEW _rx_current_attestations;
                DROP TABLE _rx_book_attestations;""")
            review.install(db)
            db.commit()
            self.assertTrue(repair.migrate(db)["changed"])
            self.assertFalse(repair.migrate(db)["changed"])
            db.execute("""INSERT INTO _rx_book_attestations
                SELECT 1,2,2,'кошка','NOUN','word','кошка',markdown,9,'кошка','headword'
                FROM pages WHERE id=2""")
            review.install(db)
            self.assertEqual(
                db.execute("SELECT kind FROM lexeme_book_occurrences").fetchone()[0],
                "attestation",
            )
            self.assertEqual(
                db.execute("SELECT blocks FROM lexeme_book_prior").fetchone()[0], 1
            )

    def associate(self, **kwargs):
        return links.associate(self.live, self.backups, **kwargs)

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "needs morphology")
    def test_backfill_and_invalidation(self):
        original = self.live.read_bytes()
        plan = self.associate(details=True)
        self.assertEqual(original, self.live.read_bytes())
        self.assertEqual(plan["proposed_pairs"], 3, plan)
        self.assertEqual(plan["first_links_in_filter"], 2)
        self.assertEqual(plan["pairs_with_prior_objections"], 1)
        report = self.associate(confirmed=True)
        self.assertEqual(report["left_filter"], 2)
        self.assertEqual(report["filter_after"], 0)
        self.assertEqual(self.associate(confirmed=True)["live_mutation"], "none")
        self.assertEqual(len(list(self.backups.iterdir())), 1)
        with write_database(self.live) as db:
            for table in ("lexeme_pages", "senses", "lexeme_book_checks"):
                self.assertFalse(db.execute("SELECT 1 FROM " + table).fetchone())
            self.assertEqual(
                db.execute("SELECT blocks FROM lexeme_book_prior").fetchone()[0], 1
            )
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(1,'cat')")
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_book_occurrences").fetchone()[
                    0
                ],
                3,
            )
            db.execute("UPDATE pages SET markdown='Кошка.' WHERE id=2")
            db.execute("UPDATE lexemes SET pos='OTHER' WHERE id=2")
            self.assertEqual(
                list(
                    map(
                        tuple,
                        db.execute(
                            "SELECT lexeme_id,page_id,surface FROM lexeme_book_occurrences"
                        ),
                    )
                ),
                [(1, 1, "кошек")],
            )
            event = repair.remove(
                db, "lexemes", "id=?", (1,), actor="editor", reason="test"
            )
            self.assertFalse(
                db.execute("SELECT 1 FROM lexeme_book_occurrences").fetchone()
            )

            repair.undo(db, event, "editor", editor=True)
            self.assertEqual(
                db.execute("SELECT count(*) FROM lexeme_book_occurrences").fetchone()[
                    0
                ],
                1,
            )

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "needs morphology")
    def test_closed_page_does_not_consume_the_book_proof(self):
        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO lexeme_book_checks VALUES
                (1,1,'кошек','rev','rejected','кошка','NOUN','word','[]','','','held','human');
                INSERT INTO pages VALUES(3,1,2,2,'У нас есть кошка.','test');
            """)
        report = self.associate(details=True, entry_ids=[1], book_id=1)
        self.assertEqual([p["page_id"] for p in report["proposals"]], [3])

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "needs morphology")
    def test_distinct_passages_places_expressions_and_namesakes(self):
        with write_database(self.live) as db:
            db.executescript("""
            INSERT INTO lexemes(id,lemma,pos) VALUES
            (3,'владимир','NOUN'),(4,'том','NOUN'),(5,'зенит','NOUN'),
            (6,'деньга','NOUN'),(7,'омск','NOUN'),(8,'потому','ADVB'),
            (9,'марс','NOUN'),(10,'школьница','NOUN'),(11,'деньги','NOUN'),
            (12,'позавчера','ADVB'),(13,'ключ','NOUN'),(14,'нева','NOUN');
            INSERT INTO lexeme_names VALUES(3,'владимир','NOUN','word','geography','old','run'),
            (10,'школьница','NOUN','word','organization','old','run');
            INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
            (15,'читать книгу','VERB','expression'),(16,'первая любовь','OTHER','expression'),
            (17,'парк культуры','OTHER','expression'),(18,'доброе утро','OTHER','expression');
            INSERT INTO pages VALUES
            (3,1,2,2,'У Владимира есть сайт. Том говорит о том доме. В магазине «Зенит» продают камеры. У меня есть деньги. Он ушёл, потому что устал. Это Марс. Тут школьница.
Журнал «Нева». Фильм «Первая любовь».
9.00 Доброе утро. В программе новости.
Он читает книгу. Это Парк культуры и отдыха.','test'),
            (4,2,2,2,'Владимир — старый русский город. Это город Омск. Я потерял ключи позавчера. Это моя первая любовь.','test');
            INSERT INTO lexeme_book_prior VALUES(13,4,'ключи','fp','remove','A different sense.','old',1);
            INSERT INTO lexeme_book_prior VALUES(7,4,'омск','fp','remove','A proper name, not a common noun.','old',1);
            """)
        result = self.associate(details=True, confirmed=True)
        self.assertEqual(
            {
                (p["lexeme_id"], p["book_id"])
                for p in result["proposals"]
                if p["lexeme_id"] > 2
            },
            {(3, 2), (7, 2), (11, 1), (12, 2), (15, 1), (16, 2)},
        )
        with read_database(self.live) as db:
            self.assertEqual(book_refs.name_kinds(db)[7], "geography")

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "needs morphology")
    def test_archived_expression_compound_and_partial_link(self):
        with write_database(self.live) as db:
            db.executescript("""
            INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
            (20,'настоящее время','OTHER','expression'),
            (21,'студент-иностранец','NOUN','word'),
            (22,'читать книгу','VERB','expression');
            INSERT INTO pages VALUES
            (3,1,3,3,'В настоящее время здесь учатся студенты-иностранцы. Надо читать книгу.','test');
            INSERT INTO lexeme_book_refs VALUES(21,3,'студенты-иностранцы','import');
            INSERT INTO _rx_retired_expression_checks VALUES
            (22,3,'читать книгу','fp','present','читать книгу','VERB','expression','[]',
             'old','читать книгу','retired','deterministic:shared-expression-v1');
            """)
        self.associate(confirmed=True, entry_ids=[1], book_id=1)
        plan = self.associate(details=True)
        self.assertEqual(
            {(r["lexeme_id"], r["book_id"]) for r in plan["proposals"]},
            {(1, 2), (2, 1), (21, 1)},
        )
        self.assertEqual(plan["first_links"], 2)

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "needs morphology")
    def test_new_import_scope_and_resume(self):
        with patch("processing.book_stress._context", return_value={"book": "Second"}):
            book_finish.enroll(self.work, "Second", references=True)
            result = scan.finish(
                self.live, self.work, self.backups, associate_only=True
            )
            self.assertEqual(result["applied_pairs"], 1)
            with patch.object(
                links, "associate", side_effect=AssertionError("Repeated")
            ):
                self.assertTrue(
                    scan.finish(
                        self.live, self.work, self.backups, associate_only=True
                    )["already_completed"]
                )
                self.assertTrue(
                    scan.finish(self.live, self.work, self.backups)["completed"]
                )
                self.assertTrue(
                    scan.finish(self.live, self.work, self.backups)["already_completed"]
                )
        self.assertEqual(
            self.associate(confirmed=True, book_id=2, new_entries={2})["applied_pairs"],
            1,
        )
        with read_database(self.live) as db:
            self.assertEqual(
                set(
                    map(
                        tuple,
                        db.execute(
                            "SELECT lexeme_id,page_id FROM lexeme_book_occurrences"
                        ),
                    )
                ),
                {(1, 2), (2, 1)},
            )

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "needs morphology")
    def test_geography_witness_after_import_does_not_need_another_verdict(self):
        with write_database(self.live) as db:
            db.executescript("""
            INSERT INTO pages VALUES(3,2,2,2,'Мы поехали во Владимир.','test');
            INSERT INTO lexemes(id,lemma,pos) VALUES(3,'владимир','NOUN');
            """)
        with patch("processing.book_stress._context", return_value={"book": "Second"}):
            book_finish.enroll(self.work, "Second", references=True)
            first = scan.finish(self.live, self.work, self.backups, associate_only=True)
            self.assertEqual(first["applied_pairs"], 1)
            with write_database(self.live) as db:
                db.execute(
                    """INSERT INTO _rx_usage_labels VALUES
                    (3,'владимир','NOUN','word','geography','[]',3,'Мы поехали во Владимир.',
                    'Travel destination','fixture',?,'[]','guard')""",
                    (self.work.name,),
                )
            result = scan.finish(self.live, self.work, self.backups)
            self.assertEqual(result["reviewed_places"]["applied_pairs"], 1)
            with read_database(self.live) as db:
                self.assertEqual(review.counts(db), {})
                self.assertEqual(book_refs.name_kinds(db)[3], "geography")

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "needs morphology")
    def test_concurrent_edit_aborts_all_links(self):
        def edit(*args):
            with write_database(self.live) as db:
                db.execute("UPDATE lexemes SET notes='changed' WHERE id=1")

        with patch.object(links, "_backup", side_effect=edit), self.assertRaises(
            RuntimeError
        ):
            self.associate(confirmed=True)
        with read_database(self.live) as db:
            self.assertFalse(
                db.execute("SELECT 1 FROM lexeme_book_occurrences").fetchone()
            )
