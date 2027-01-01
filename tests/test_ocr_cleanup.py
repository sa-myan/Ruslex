import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lexicon_core import lexical, repair, russian_text as ru
from processing import (
    ocr,
    ocr_cleanup as cleanup,
    ocr_opinions,
    ocr_variants,
    paradigms,
)
from processing.relation_schema import extended_sql
from processing.storage import read_database


class OcrCleanup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = self.root / "live.db"
        self.backups = self.root / "backups"
        with sqlite3.connect(self.live) as db:
            db.executescript(
                extended_sql(
                    (
                        Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                    ).read_text()
                )
            )
            db.executescript(paradigms.SCHEMA)
            repair.migrate(db)
            db.executescript("""
                INSERT INTO books VALUES (1,'Textbook','');
                INSERT INTO pages VALUES(1,1,89,88,'В учё́бнике. Мой друзья.','test'),
                    (2,1,90,89,'Смотрю весёлый мультифи́льм.','test'),
                    (3,1,91,90,'Новый домъ, объектъ и съ.','test'), (4,1,92,91,'','test');
                INSERT INTO lexemes(id,lemma,pos) VALUES (1,'учёбник','NOUN'),(2,'учебник','NOUN'),
                    (3,'ученик','NOUN'),(4,'мультифильм','NOUN'),(5,'мультфильм','NOUN'),
                    (6,'домъ','NOUN'),(7,'дом','NOUN'),(8,'запроектный','ADJF');
                INSERT INTO senses(id,lexeme_id,meaning) VALUES (1,2,'textbook'),(2,3,'student');
                INSERT INTO lexeme_pages VALUES (1,1,'учёбнике','В учё́бнике.',1),
                   (4,2,'мультифильм','',1),(6,3,'домъ','',1);
                INSERT INTO lexeme_relations(id,source_lexeme_id,target_lexeme_id,relation_type,target_sense_id,explanation,notes)
                    VALUES(9,1,3,'paronym',2,'A book versus a student','keep');
                INSERT INTO word_families(id,family_key,label) VALUES(1,'учить','учить');
                INSERT INTO family_members(id,family_id,lexeme_id) VALUES(1,1,1);
                INSERT INTO examples(id,sense_id,russian,english) VALUES
                    (1,1,'В учё́бнике.','In the book.'),(2,1,'В моёй книге.','My book.'),
                    (3,1,'В своёй книге.','Own book.');
                INSERT INTO patterns(id,sense_id,pattern) VALUES(1,1,'мультифильм + о');
            """)
            repair.set_origin(db, "examples", 1, "ai", "saved", "old")
            repair.set_origin(db, "examples", 2, "ai", "saved", "old")
            repair.set_origin(db, "examples", 3, "manual")
            repair.set_origin(db, "patterns", 1, "ai", "saved", "old")
            db.execute(
                "UPDATE content_origins SET reviewed_hash=content_hash,reviewed_by='editor' WHERE record_id=2"
            )

    def test_rehearsal_save_replay(self):
        before = self.live.read_bytes()
        report = cleanup.preview(self.live, self.root)
        self.assertEqual(before, self.live.read_bytes())
        self.assertEqual(report["books"][1]["empty"], [92])
        self.assertEqual(len(report["actions"]["links"]), 3)
        self.assertEqual(len(report["actions"]["proofs"]), 3)
        self.assertEqual(len(report["actions"]["changes"]), 2)
        result = cleanup.apply(self.live, self.backups, report["revision"])
        with read_database(Path(result["backup"])) as db:
            self.assertFalse(lexical.active(db))
        with read_database(self.live) as db:
            self.assertEqual(
                lexical.active(db),
                {1: (2, "spelling"), 4: (5, "spelling"), 6: (7, "spelling")},
            )
            self.assertEqual(
                dict(
                    db.execute("SELECT lexeme_id,original FROM _rx_book_attestations")
                ),
                {2: "учё́бнике", 5: "мультифи́льм", 7: "домъ"},
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM lexeme_book_occurrences").fetchone()[
                    0
                ],
                6,
            )
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT source_lexeme_id,explanation,notes FROM lexeme_relations WHERE id=9"
                    ).fetchone()
                ),
                (1, "A book versus a student", "keep"),
            )
            self.assertEqual(
                db.execute("SELECT lexeme_id FROM family_members").fetchone()[0], 1
            )
            self.assertEqual(
                dict(db.execute("SELECT id,russian FROM examples")),
                {1: "В уче́бнике.", 2: "В моёй книге.", 3: "В своёй книге."},
            )
            self.assertEqual(
                repair.origin(
                    db,
                    "examples",
                    db.execute("SELECT * FROM examples WHERE id=1").fetchone(),
                )["model"],
                "saved",
            )
        self.assertEqual(cleanup.preview(self.live, self.root)["revision"], "-")
        with self.assertRaises(ValueError):
            cleanup.apply(self.live, self.backups, report["revision"])
        self.assertEqual(len(list(self.backups.iterdir())), 1)

    def test_blocked_citations_independent_meanings_and_manual_records(self):
        with sqlite3.connect(self.live) as db:
            db.executescript("""
                INSERT INTO lexeme_book_prior VALUES(2,1,'учебнике','old','remove','wrong','human',1);
                UPDATE lexemes SET notes='keep' WHERE id=4;
                INSERT INTO senses(lexeme_id,meaning) VALUES(6,'historical usage');
                UPDATE lexemes SET human_status='kept' WHERE id=2;
            """)
        report = cleanup.preview(self.live, self.root)
        self.assertEqual(report["revision"], "-")
        self.assertTrue(report["held"])

    def test_stale_and_rollback(self):
        revision = cleanup.preview(self.live, self.root)["revision"]
        with patch.object(cleanup, "_check", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                cleanup.apply(self.live, self.backups, revision)
        with read_database(self.live) as db:
            self.assertFalse(lexical.active(db))
        with sqlite3.connect(self.live) as db:
            db.execute("UPDATE pages SET markdown='Новый фрагмент.' WHERE id=1")
        with self.assertRaises(ValueError):
            cleanup.apply(self.live, self.backups, revision)

    def test_future_canonical_only_and_no_false_witnesses(self):
        with sqlite3.connect(self.live) as db:
            db.executescript("""
                DELETE FROM lexeme_pages WHERE lexeme_id=4;
                DELETE FROM lexeme_book_refs WHERE lexeme_id=4;
                DELETE FROM lexemes WHERE id=4;
                INSERT INTO lexeme_book_refs VALUES(5,2,'мультфильм','import');
            """)
            self.assertEqual(
                [r["original"] for r in ocr_variants.plan(db, 1)[1]], ["мультифи́льм"]
            )
        self.assertFalse(
            list(
                ocr_variants._matches(
                    "[домъ] https://x/домъ в...домъ домъ-музей объект администраторъ"
                )
            )
        )
        self.assertEqual(
            ru.ocr_reading("В учё́бнике на недёлю. Мультифи́льм."),
            "В уче́бнике на неде́лю. Мультфи́льм.",
        )
        self.assertEqual(ru.generated("своё́й учёбнице моёй"), "свое́й учёбнице мое́й")
        self.assertEqual(ru.checked("учёбник"), "учёбник")
        self.assertEqual(
            [w for w, _ in ocr.tokenize("учёбник мультифи́льм")],
            ["учебник", "мультфильм"],
        )
        self.assertEqual(lexical.spelling("домъ"), "дом")
        self.assertEqual(
            ru.ocr_reading("моёй, своей, всё, моё"), "мое́й, своей, всё, моё"
        )
        self.assertEqual(lexical.spelling("объект"), "объект")
        self.assertEqual(
            ru.ocr_reading("домъ, радиоизото́п, запроектная"),
            "домъ, радиоизото́п, запроектная",
        )

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "requires morphology")
    def test_new_import_uses_verbatim_source_for_variant(self):
        from processing import book_attribution

        with sqlite3.connect(self.live) as db:
            db.executescript("""
                INSERT INTO books VALUES(2,'Future book','');
                INSERT INTO pages VALUES(5,2,1,1,'Он открыл учё́бник.','test');
                INSERT INTO lexeme_book_refs VALUES(2,5,'учебник','import');
            """)
        # Simulate a previously consolidated variant, followed by normal book finish.
        cleanup.apply(
            self.live, self.backups, cleanup.preview(self.live, self.root)["revision"]
        )
        with sqlite3.connect(self.live) as db:
            db.execute("DELETE FROM _rx_book_attestations WHERE page_id=5")
        book_attribution.associate(self.live, self.backups, confirmed=True, book_id=2)
        with read_database(self.live) as db:
            self.assertEqual(
                db.execute(
                    "SELECT original FROM _rx_book_attestations WHERE lexeme_id=2 AND page_id=5"
                ).fetchone()[0],
                "учё́бник",
            )
        self.assertEqual(
            ru.ocr_reading("Мой друзья́ приéхали. стать́"),
            "Мои друзья́ прие́хали. ста́ть",
        )

    def test_advice_is_cached_and_never_changes_plan(self):
        report = cleanup.preview(self.live, self.root)
        calls = []

        def provider(prompt, *args):
            calls.append(prompt)
            return {
                "results": [
                    {
                        "id": 0,
                        "vote": "correct",
                        "reading": "Мои друзья",
                        "reason": "Agreement",
                    }
                ]
            }

        for model in ("test/a", "test/a", "test/b"):
            ocr_opinions.advise(self.root, model, report["revision"], provider)
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            cleanup.preview(self.live, self.root)["revision"], report["revision"]
        )
        with self.assertRaises(ValueError):
            ocr_opinions.validated(
                {
                    "results": [
                        dict(id=0, vote="correct", reading="<script>", reason="x")
                    ]
                },
                1,
            )
