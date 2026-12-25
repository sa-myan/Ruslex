import sqlite3
import unittest
from pathlib import Path

from lexicon_core import book_gaps, book_refs, repair, reference_review


class EditorGapTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        schema = Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
        self.db.executescript(schema.read_text())
        repair.migrate(self.db)
        self.db.executescript("""
            INSERT INTO books VALUES(1,'Book','');
            INSERT INTO pages VALUES
              (1,1,1,2,'Мы были в Подмоско́вье.','test'),
              (2,1,2,3,'В магазине «Зенит» мы купили фотоаппарат.','test'),
              (3,1,3,4,'Мы купили деньги. Олимпийские игры.','test'),
              (4,1,4,5,'Кошки играют. Кошки спят.','test');
            INSERT INTO lexemes(id,lemma,pos) VALUES
              (1,'подмосковье','NOUN'),(2,'зенит','NOUN'),(3,'марс','NOUN'),
              (4,'деньга','NOUN'),(5,'летние олимпийские игры','NOUN'),
              (6,'кошка','NOUN'),(7,'ручной','ADJF');
            INSERT INTO lexeme_book_refs VALUES
              (1,1,'подмосковье','import'),(2,2,'зенит','import'),
              (3,2,'марс','import'),(4,3,'деньги','import'),
              (5,3,'олимпийские игры','derived'),(6,4,'кошки','import');
            INSERT INTO lexeme_book_checks VALUES
              (1,1,'подмосковье','old','rejected','подмосковье','NOUN','word','[]','','','title','old');
            INSERT INTO book_reference_review(lexeme_id,page_id,surface,snapshot,passages,reason,priority)
               VALUES(2,2,'зенит','old','[]','Which meaning?',0);
        """)

    def decision(self, wid, action="approve", index=0, override=False):
        record = book_gaps.detail(self.db, wid)
        return dict(
            action=action, index=index, override=override, snapshot=record["snapshot"]
        )

    def test_place_requires_explicit_override_and_survives_sense_addition(self):
        record = book_gaps.detail(self.db, 1)
        self.assertEqual(record["passages"][0]["original"], "Подмоско́вье")
        payload = self.decision(1, "geography")
        with self.assertRaises(ValueError):
            book_gaps.decide(self.db, 1, payload, "test")
        payload["override"] = True
        book_gaps.decide(self.db, 1, payload, "test")
        self.db.execute(
            "INSERT INTO senses(lexeme_id,meaning) VALUES(1,'Moscow region')"
        )
        self.assertEqual(book_refs.name_kinds(self.db)[1], "geography")
        self.assertNotIn(1, book_gaps.exclusion_snapshot(self.db)[1])
        self.assertEqual(
            self.db.execute("SELECT decision FROM lexeme_book_checks").fetchone()[0],
            "rejected",
        )
        self.assertFalse(self.db.execute("SELECT 1 FROM lexeme_pages").fetchone())
        with self.assertRaises(ValueError):
            book_gaps.decide(self.db, 1, payload, "test")

    def test_name_moves_out_of_filter_without_book_link(self):
        self.assertEqual(reference_review.counts(self.db), {"pending": 1})
        book_gaps.decide(self.db, 2, self.decision(2, "organization"), "test")
        self.assertEqual(book_refs.name_kinds(self.db), {2: "organization"})
        self.assertEqual(reference_review.counts(self.db), {})
        self.assertFalse(
            self.db.execute("SELECT 1 FROM lexeme_book_occurrences").fetchone()
        )
        self.assertEqual(len(book_gaps.overview(self.db)), 6)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM lexemes").fetchone()[0], 7
        )

    def test_new_evidence_reopens_names_and_explicit_clear_is_respected(self):
        self.db.execute("INSERT INTO _rx_usage_keep VALUES(2,'зенит','NOUN','word')")
        self.assertFalse(book_gaps.detail(self.db, 2)["can_aside"])
        self.assertTrue(book_gaps.detail(self.db, 3)["word"]["planet"])
        self.db.execute("DELETE FROM _rx_usage_keep")
        book_gaps.decide(self.db, 2, self.decision(2, "organization"), "test")
        self.db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(2,'zenith')")
        self.assertIn(2, book_gaps.exclusion_snapshot(self.db)[1])

    def test_no_source_partial_phrase_coin_planet_and_stale_data(self):
        for wid in (3, 4, 5, 7):
            with self.assertRaises(ValueError):
                book_gaps.decide(self.db, wid, self.decision(wid), "test")
        payload = self.decision(2, "title")
        self.db.execute("UPDATE lexemes SET notes='editor note' WHERE id=2")
        with self.assertRaises(ValueError):
            book_gaps.decide(self.db, 2, payload, "test")
        with self.assertRaises(ValueError):
            book_gaps.decide(self.db, 2, self.decision(2, "title"), "test")
        old = self.decision(6)
        self.db.execute("UPDATE pages SET markdown='Кошки спят.' WHERE id=4")
        with self.assertRaises(ValueError):
            book_gaps.decide(self.db, 6, old, "test")

    def test_search_outside_saved_pages_rechecks_valid_paradigm_and_scope(self):
        self.db.execute("DELETE FROM lexeme_book_refs WHERE lexeme_id=6")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS lexeme_forms(
                lexeme_id INTEGER, lemma_at_generation TEXT, pos_at_generation TEXT, form TEXT);
            INSERT INTO lexeme_forms(lexeme_id,lemma_at_generation,pos_at_generation,form)
            VALUES(6,'кошка','NOUN','кошки'),(6,'кот','NOUN','деньги'),(6,'кошка','ADJF','зенит');
            INSERT INTO pages VALUES(5,1,5,6,'Кошкин дом. Кошка.','test');
        """)
        self.assertEqual(book_gaps.detail(self.db, 6)["passages"], [])
        record = book_gaps.detail(self.db, 6, all_books=True)
        self.assertEqual(
            [p["original"] for p in record["passages"]], ["Кошки", "Кошки", "Кошка"]
        )
        payload = dict(
            action="approve", index=0, snapshot=record["snapshot"], override=False
        )
        with self.assertRaises(ValueError):
            book_gaps.decide(self.db, 6, payload, "test")
        book_gaps.decide(self.db, 6, payload, "test", all_books=True)
        self.assertNotIn(6, book_gaps.exclusion_snapshot(self.db)[1])

    def test_only_known_offsets_are_accepted(self):
        payload = self.decision(6, index=1)
        for changes in ({"index": True}, {"index": -1}, {"excerpt": "invented"}):
            with self.assertRaises(ValueError):
                book_gaps.decide(self.db, 6, {**payload, **changes}, "test")
        book_gaps.decide(self.db, 6, payload, "test")
        self.assertEqual(
            self.db.execute("SELECT start FROM _rx_book_attestations").fetchone()[0],
            len("Кошки играют. "),
        )
