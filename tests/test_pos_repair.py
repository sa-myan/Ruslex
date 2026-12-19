"""Safe repair of pre-existing malformed lexical POS, in a disposable database."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from processing.pos_repair import plan, apply
from processing.pos_audit import audit
from processing.pronunciations import SCHEMA as PRONUNCIATIONS_SCHEMA
from processing.storage import read_database, write_database

SCHEMA = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class PosRepairTest(unittest.TestCase):
    def test_upgraded_repair_removes_duplicate_with_recovery_and_redirect(self):
        from lexicon_core import repair

        with sqlite3.connect(self.dbpath) as db:
            repair.migrate(db)
        result = apply(self.dbpath, self.backups, confirmed=True)
        self.assertEqual(result["changes"]["duplicates_removed_with_recovery"], 1)
        with sqlite3.connect(self.dbpath) as db:
            self.assertIsNone(
                db.execute("SELECT id FROM lexemes WHERE id=10").fetchone()
            )
            self.assertEqual(
                db.execute(
                    "SELECT new_id FROM lexeme_redirects WHERE old_id=10"
                ).fetchone()[0],
                11,
            )
            self.assertTrue(
                db.execute(
                    "SELECT id FROM _rx_recovery WHERE actor='pos-repair'"
                ).fetchone()
            )
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM lexemes WHERE human_status='hidden'"
                ).fetchone()[0],
                0,
            )

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.dbpath = self.root / "lexicon.db"
        self.backups = self.root / "backups"
        db = sqlite3.connect(self.dbpath)
        db.executescript(SCHEMA.read_text(encoding="utf-8"))
        db.executescript(PRONUNCIATIONS_SCHEMA)
        db.execute("INSERT INTO books(title,edition) VALUES('technical_book2','')")
        db.execute(
            "INSERT INTO pages(book_id,pdf_page,printed_page,markdown,source)"
            " VALUES(1,3,3,'отработанный и рад','ocr')"
        )
        db.execute(
            """INSERT INTO lexemes(
               id,lemma,pos,human_status,notes,entry_type,aspect)
               VALUES(10,'отработать','PRTF','unreviewed','Legacy note','word','perfective')"""
        )
        db.execute("""INSERT INTO lexemes(
               id,lemma,pos,human_status,entry_type)
               VALUES(11,'отработать','VERB','kept','word')""")
        db.execute("""INSERT INTO lexemes(id,lemma,pos,human_status,entry_type)
               VALUES(12,'рад','ADJF','kept','word')""")
        db.execute(
            "INSERT INTO senses(id,lexeme_id,meaning,description)"
            " VALUES(21,10,'to complete a shift','legacy meaning')"
        )
        db.execute(
            "INSERT INTO senses(id,lexeme_id,meaning) VALUES(22,11,'to finish work')"
        )
        db.execute(
            "INSERT INTO examples(sense_id,russian,english) VALUES(21,'Он отработал.','He worked.')"
        )
        db.execute("INSERT INTO patterns(sense_id,pattern) VALUES(21,'отработать X')")
        db.execute("INSERT INTO tags(name,category) VALUES('technical','usage')")
        db.execute("INSERT INTO sense_tags(sense_id,tag_id) VALUES(21,1)")
        db.execute(
            "INSERT INTO lexeme_pages(lexeme_id,page_id,surface,context,count)"
            " VALUES(10,1,'отработанный','from the text',2)"
        )
        db.execute("""INSERT INTO lexeme_pronunciations(
               id,lexeme_id,stressed,source,is_primary,created_at)
               VALUES(31,10,'отрабо́тать','manual',1,datetime('now'))""")
        db.execute(
            "INSERT INTO sense_pronunciations(sense_id,pronunciation_id) VALUES(21,31)"
        )
        db.execute("""INSERT INTO external_links(lexeme_id,label,url)
               VALUES(10,'reference','https://example.org/legacy')""")
        db.commit()
        db.close()

    def test_plan_and_apply_preserves_every_legacy_record(self):
        before = self.dbpath.read_bytes()
        preview = plan(self.dbpath)
        self.assertEqual(preview["actions"], {"copy_and_archive": 1, "relabel": 1})
        self.assertEqual(preview["new_senses_staged_inactive"], 1)
        self.assertEqual(preview["new_senses_kept_active"], 0)
        self.assertEqual(self.dbpath.read_bytes(), before)
        result = apply(self.dbpath, self.backups, confirmed=True)
        self.assertEqual(result["changes"]["duplicates_archived"], 1)
        self.assertEqual(result["changes"]["new_senses_staged_inactive"], 1)
        self.assertEqual(result["changes"]["relabelled"], 1)
        self.assertTrue(Path(result["backup"]).is_file())
        with read_database(self.dbpath) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            old = db.execute(
                "SELECT pos,human_status,notes FROM lexemes WHERE id=10"
            ).fetchone()
            self.assertEqual(old["pos"], "PRTF")
            self.assertEqual(old["human_status"], "hidden")
            self.assertIn("canonical entry #11", old["notes"])
            new = db.execute(
                "SELECT pos,human_status,notes,aspect FROM lexemes WHERE id=11"
            ).fetchone()
            self.assertEqual(new["pos"], "VERB")
            self.assertEqual(new["human_status"], "kept")
            self.assertIn("Legacy note", new["notes"])
            self.assertEqual(new["aspect"], "perfective")
            self.assertEqual(
                db.execute("SELECT pos FROM lexemes WHERE id=12").fetchone()[0], "ADJS"
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM senses WHERE lexeme_id=10").fetchone()[
                    0
                ],
                1,
            )
            copied = db.execute(
                "SELECT id FROM senses WHERE lexeme_id=11 AND meaning='to complete a shift'"
            ).fetchone()
            self.assertIsNotNone(copied)
            sense_id = copied["id"]
            self.assertEqual(
                db.execute(
                    "SELECT active FROM senses WHERE id=?",
                    (sense_id,),
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                db.execute("SELECT active FROM senses WHERE id=22").fetchone()[0], 1
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM examples WHERE sense_id=?",
                    (sense_id,),
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM patterns WHERE sense_id=?",
                    (sense_id,),
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM sense_tags WHERE sense_id=?",
                    (sense_id,),
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM lexeme_pages WHERE lexeme_id=11"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM external_links WHERE lexeme_id=11"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM lexeme_pronunciations WHERE lexeme_id=11"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute(
                    """SELECT COUNT(*) FROM sense_pronunciations sp
                   JOIN lexeme_pronunciations p ON p.id=sp.pronunciation_id
                   WHERE sp.sense_id=? AND p.lexeme_id=11""",
                    (sense_id,),
                ).fetchone()[0],
                1,
            )
        followup = apply(self.dbpath, self.backups, confirmed=True)
        self.assertEqual(followup["data_mutation"], "none")
        post_audit = audit(self.dbpath)
        self.assertEqual(post_audit["archived_pos_duplicates_exempted"], 1)
        self.assertFalse(
            any(item["lemma"] == "отработать" for item in post_audit["issues"])
        )

    def test_conflicting_relation_is_deferred_without_any_source_changes(self):
        with write_database(self.dbpath) as db:
            db.execute(
                """INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type)
                   VALUES(10,12,'related')"""
            )
        preview = plan(self.dbpath)
        self.assertEqual(preview["actions"], {"blocked": 1, "relabel": 1})
        self.assertIn(
            "linked:lexeme_relations.source_lexeme_id",
            next(p for p in preview["sample"] if p["id"] == 10)["blockers"],
        )
        apply(self.dbpath, self.backups, confirmed=True)
        with read_database(self.dbpath) as db:
            self.assertEqual(
                db.execute("SELECT human_status FROM lexemes WHERE id=10").fetchone()[
                    0
                ],
                "unreviewed",
            )
            self.assertEqual(
                db.execute("SELECT pos FROM lexemes WHERE id=12").fetchone()[0], "ADJS"
            )

    def test_new_parent_without_active_senses_receives_visible_meaning(self):
        with write_database(self.dbpath) as db:
            db.execute("UPDATE senses SET active=0 WHERE lexeme_id=11")
        preview = plan(self.dbpath)
        self.assertEqual(preview["new_senses_staged_inactive"], 0)
        self.assertEqual(preview["new_senses_kept_active"], 1)
        result = apply(self.dbpath, self.backups, confirmed=True)
        self.assertEqual(result["changes"]["new_senses_kept_active"], 1)
        with read_database(self.dbpath) as db:
            self.assertEqual(
                db.execute(
                    """SELECT active FROM senses WHERE lexeme_id=11
                   AND meaning='to complete a shift'""",
                ).fetchone()[0],
                1,
            )

    def test_exact_duplicate_sense_reused_without_losing_children(self):
        with write_database(self.dbpath) as db:
            db.execute("""INSERT INTO senses(id,lexeme_id,meaning,description,active)
                   VALUES(33,11,'to complete a shift','legacy meaning',1)""")
            db.execute("""INSERT INTO examples(sense_id,russian,english)
                   VALUES(33,'Он отработал.','He worked.')""")
        preview = plan(self.dbpath)
        source = next(item for item in preview["sample"] if item["id"] == 10)
        self.assertEqual(source["exact_senses_already_at_target"], 1)
        self.assertEqual(source["distinct_senses_to_copy"], 0)
        result = apply(self.dbpath, self.backups, confirmed=True)
        self.assertEqual(result["changes"]["identical_senses_reused"], 1)
        self.assertEqual(result["changes"].get("senses_copied", 0), 0)
        with read_database(self.dbpath) as db:
            self.assertEqual(
                db.execute("""SELECT COUNT(*) FROM senses
                   WHERE lexeme_id=11 AND meaning='to complete a shift'""").fetchone()[
                    0
                ],
                1,
            )
            self.assertEqual(
                db.execute("""SELECT COUNT(*) FROM examples
                   WHERE sense_id=33 AND russian='Он отработал.'""").fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM patterns WHERE sense_id=33"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM sense_pronunciations WHERE sense_id=33"
                ).fetchone()[0],
                1,
            )

    def test_expression_links_and_pronunciation_candidates_survive_merge(self):
        from processing.pronunciation_review import SCHEMA as REVIEW_SCHEMA

        with write_database(self.dbpath) as db:
            db.executescript(REVIEW_SCHEMA)
            db.execute("""INSERT INTO lexemes(
                   id,lemma,pos,entry_type,human_status)
                   VALUES(44,'отработать смену','OTHER','expression','kept')""")
            db.execute("""INSERT INTO expression_components(
                   expression_id,word_id,position,surface)
                   VALUES(44,10,1,'отработать')""")
            db.execute("""INSERT INTO pronunciation_review_candidates(
                   lexeme_id,reading,reference_ids,reference_types,reference_glosses,
                   source_warnings,fingerprint)
                   VALUES(10,'отрабо́тать','[]','[]','[]','[]','fake')""")
        before = plan(self.dbpath)
        source = next(item for item in before["sample"] if item["id"] == 10)
        self.assertEqual(source["action"], "copy_and_archive")
        result = apply(self.dbpath, self.backups, confirmed=True)
        self.assertEqual(result["changes"]["expression_component_links_retargeted"], 1)
        self.assertEqual(result["changes"]["pronunciation_candidates_copied"], 1)
        with read_database(self.dbpath) as db:
            self.assertEqual(
                db.execute(
                    "SELECT word_id FROM expression_components WHERE expression_id=44"
                ).fetchone()[0],
                11,
            )
            self.assertEqual(
                db.execute("""SELECT COUNT(*) FROM pronunciation_review_candidates
                   WHERE lexeme_id=11 AND reading='отрабо́тать'""").fetchone()[0],
                1,
            )
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_incompatible_primary_readings_block_merge(self):
        with write_database(self.dbpath) as db:
            db.execute("""INSERT INTO lexeme_pronunciations(
                   lexeme_id,stressed,source,is_primary,created_at)
                   VALUES(11,'отработа́ть','manual',1,datetime('now'))""")
        result = plan(self.dbpath)
        source = next(item for item in result["sample"] if item["id"] == 10)
        self.assertEqual(source["action"], "blocked")
        self.assertIn("conflicting_primary_pronunciations", source["blockers"])
        apply(self.dbpath, self.backups, confirmed=True)
        with read_database(self.dbpath) as db:
            self.assertEqual(
                db.execute("SELECT human_status FROM lexemes WHERE id=10").fetchone()[
                    0
                ],
                "unreviewed",
            )

    def test_explicit_confirm_required(self):
        before = self.dbpath.read_bytes()
        with self.assertRaisesRegex(ValueError, "confirm"):
            apply(self.dbpath, self.backups)
        self.assertEqual(before, self.dbpath.read_bytes())


if __name__ == "__main__":
    unittest.main()
