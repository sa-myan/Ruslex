"""Book associations survive excerpt loss, migration, and promotion."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from lexicon_core import book_refs, repair
from processing import book_references
from processing.promotion import create_workspace, promote


class BookReferenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.live = self.root / "live.db"
        with sqlite3.connect(self.live) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            db.executescript("""
                INSERT INTO books VALUES(1,'Book 1',''),(2,'Book 2','');
                INSERT INTO pages VALUES(1,1,1,1,'Книга лежит на столе.','fixture'),
                    (2,2,1,1,'Другая книга.','fixture');
                INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
                    (1,'книга','NOUN','word'),(2,'стол','NOUN','word'),
                    (3,'тайна','NOUN','word'),(4,'на столе','PREP','expression'),
                    (5,'на','PREP','word');
                INSERT INTO senses(id,lexeme_id,meaning) VALUES(1,1,'book');
                INSERT INTO surface_pages VALUES(1,'книга',1,'Книга лежит на столе.');
                INSERT INTO reviews(book_id,surface,status,entries_json)
                    VALUES(1,'книга','admitted','[["книга","NOUN","word"]]');
                INSERT INTO expression_components(expression_id,word_id,position,surface)
                    VALUES(4,5,1,'на');
            """)
        with sqlite3.connect(self.live) as db:
            repair.migrate(db)

    def test_legacy_admission_and_rejected_record_migration(self):
        with sqlite3.connect(self.live) as db:
            # Recreate the pre-reference schema with a completed evidence audit.
            db.execute("DROP TRIGGER book_ref_evidence")
            db.execute("DROP TRIGGER book_ref_candidate")
            db.execute("DROP TABLE lexeme_book_refs")
            db.execute("DELETE FROM _rx_versions WHERE version=4")
            db.execute(
                "INSERT INTO _rx_evidence VALUES(2,1,'столе','x','uncertain','not contextual','model')"
            )
            db.execute(
                "INSERT INTO lexeme_pages VALUES(4,1,'на столе','Книга лежит на столе.',1)"
            )
            db.execute("UPDATE lexemes SET notes='Important' WHERE id=1")
            repair.set_origin(db, "senses", 1, "ai", "original")
            db.commit()
            prior = [tuple(r) for r in db.execute("SELECT * FROM lexeme_pages")]
            self.assertTrue(repair.migrate(db)["changed"])
            self.assertFalse(repair.migrate(db)["changed"])
            self.assertEqual(list(db.execute("SELECT * FROM lexeme_pages")), prior)
            self.assertEqual(
                set(db.execute("SELECT lexeme_id,page_id,kind FROM lexeme_book_refs")),
                {
                    (1, 1, "import"),
                    (2, 1, "import"),
                    (4, 1, "import"),
                    (5, 1, "derived"),
                },
            )
            self.assertEqual(
                book_refs.report(db)["entries_without_book_association"], 1
            )
            self.assertEqual(
                db.execute("SELECT origin FROM content_origins").fetchone()[0], "ai"
            )
            self.assertEqual(
                db.execute("SELECT notes FROM lexemes WHERE id=1").fetchone()[0],
                "Important",
            )

    def test_quality_deletion_keeps_import_reference_and_lexeme_undo(self):
        with sqlite3.connect(self.live) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(
                "INSERT INTO lexeme_pages VALUES(2,1,'столе','Книга лежит на столе.',1)"
            )
            repair.remove(
                db,
                "lexeme_pages",
                "lexeme_id=?",
                (2,),
                actor="quality-audit",
                reason="uncertain",
            )
            self.assertFalse(
                db.execute("SELECT 1 FROM lexeme_pages WHERE lexeme_id=2").fetchone()
            )
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=2"
                ).fetchone()
            )
            db.execute("INSERT INTO _rx_evidence_candidates VALUES(2,2,'стол','raw',1)")
            event = repair.remove(
                db,
                "lexemes",
                "id=?",
                (2,),
                actor="owner",
                reason="test",
                identity={"lemma": "стол", "pos": "NOUN"},
            )
            self.assertFalse(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=2"
                ).fetchone()
            )
            repair.undo(db, event, "owner")
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM lexeme_book_refs WHERE lexeme_id=2"
                ).fetchone()[0],
                2,
            )
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_book_processing_uses_associations_without_inventing_context(self):
        from processing import constructions, families, relations_book, storage

        with sqlite3.connect(self.live) as db:
            db.row_factory = sqlite3.Row
            db.execute("INSERT INTO lexeme_book_refs VALUES(2,1,'столе','import')")
            db.execute("INSERT INTO lexeme_book_refs VALUES(4,1,'на столе','import')")
            db.execute("UPDATE lexemes SET human_status='kept' WHERE id=2")
            entries, _ = relations_book._eligible(db, "Book 1")
            self.assertEqual({r["id"] for r in entries}, {1, 2})
            self.assertTrue(all(not r["contexts"] for r in entries))
            self.assertEqual(
                {r["word"]["id"] for r in families.inputs(db, "Book 1")}, {1, 2}
            )
            self.assertEqual(
                [r["id"] for r in storage.inputs(db, "lexemes", book="Book 1")], [2]
            )
            self.assertEqual(
                [
                    r["source_id"]
                    for r in constructions.sources(
                        db, book="Book 1", kind="expressions"
                    )
                ],
                [4],
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 0
            )

    def test_rejected_candidate_promotes_reference_not_excerpt(self):
        work = self.root / "workspace"
        create_workspace(self.live, work)
        with sqlite3.connect(work / "candidate.db") as db:
            db.execute(
                "INSERT INTO _rx_evidence_candidates VALUES(2,2,'стол','unclear',1)"
            )
            db.execute("DELETE FROM _rx_evidence_candidates")
        result = promote(self.live, work, self.root / "backups", confirmed=True)
        self.assertTrue(result["promoted"])
        with sqlite3.connect(self.live) as db:
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=2 AND page_id=2"
                ).fetchone()
            )
            self.assertFalse(
                db.execute("SELECT 1 FROM lexeme_pages WHERE lexeme_id=2").fetchone()
            )

    def test_promoted_workspace_recovers_unpublished_expression_reference(self):
        work = self.root / "processed"
        work.mkdir()
        candidate = work / "candidate.db"
        with sqlite3.connect(self.live) as source, sqlite3.connect(candidate) as dest:
            source.backup(dest)
        with sqlite3.connect(candidate) as db:
            db.execute(
                "INSERT INTO _rx_evidence VALUES(4,1,'на столе','x','remove','not useful','model')"
            )
            # Same ID but changed identity; never assume this is the same entry.
            db.execute("UPDATE lexemes SET lemma='другая' WHERE id=3")
            db.execute(
                "INSERT INTO _rx_evidence VALUES(3,1,'тайна','x','remove','not useful','model')"
            )
        (work / "promotion.json").write_text(json.dumps({"promoted": True}))
        (work / "book-run-settings.json").write_text(json.dumps({"book": "Book 1"}))
        before = candidate.read_bytes()
        preview = book_references.recover(self.live, self.root, self.root / "backups")
        self.assertEqual(preview["additional_import_references"], 1)
        self.assertEqual(
            preview["workspaces"][0]["identity_or_page_conflicts_skipped"], 1
        )
        result = book_references.recover(
            self.live, self.root, self.root / "backups", confirmed=True
        )
        self.assertEqual(result["import_references_added"], 1)
        self.assertEqual(result["derived_references_added"], 1)
        self.assertEqual(candidate.read_bytes(), before)
        self.assertEqual(
            book_references.recover(self.live, self.root, self.root / "backups")[
                "additional_import_references"
            ],
            0,
        )
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 0
            )
            self.assertFalse(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=3"
                ).fetchone()
            )
