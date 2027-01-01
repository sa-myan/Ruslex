"""Safe contrast backfill and incremental upgrade on synthetic dictionaries."""

import sqlite3
import unittest
from pathlib import Path

from lexicon_core import repair
from lexicon_core.paronym_explanations import legacy_snapshot, upgrade
from backend.dictionary.paronym_data import SCHEMA as PARONYM_SCHEMA
from processing.relation_schema import extended_sql


class ParonymExplanationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(
            extended_sql(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
        )
        self.db.executescript(PARONYM_SCHEMA)
        self.db.executescript("""
            INSERT INTO lexemes(id,lemma,pos) VALUES(1,'эффектный','ADJF'),(2,'эффективный','ADJF');
            INSERT INTO senses(id,lexeme_id,meaning) VALUES(1,1,'impressive'),(2,2,'effective'),(3,1,'another meaning');
            INSERT INTO lexeme_relations(id,source_lexeme_id,target_lexeme_id,relation_type,source_sense_id,target_sense_id,notes)
              VALUES(1,2,1,'paronym',2,1,'Private human note'),(2,1,2,'paronym',NULL,NULL,'Unscoped'),
                    (3,1,2,'paronym',3,2,'Other scope'),(4,1,2,'synonym',1,2,'Synonym');
        """)
        self.db.execute(
            """INSERT INTO paronym_review_items(proposal_key,source_lexeme_id,target_lexeme_id,
               source_sense_id,target_sense_id,reason,model,review_status,source_snapshot,created_at,reviewed_at)
               VALUES('approved',1,2,1,2,'Appearance versus results','fixture','approved','{}','now','now')"""
        )
        self.db.execute(
            """INSERT INTO paronym_review_items(proposal_key,source_lexeme_id,target_lexeme_id,
               reason,model,review_status,source_snapshot,created_at)
               VALUES('rejected',1,2,'Rejected explanation','fixture','rejected','{}','now')"""
        )
        self.db.commit()

    def test_backfill_exact_reversed_scope_only_without_exposing_notes(self):
        upgrade(self.db)
        self.assertEqual(
            self.db.execute(
                "SELECT explanation,ai_explanation,notes FROM lexeme_relations WHERE id=1"
            ).fetchone(),
            (
                "Appearance versus results",
                "Appearance versus results",
                "Private human note",
            ),
        )
        self.assertEqual(
            self.db.execute(
                "SELECT explanation,ai_explanation FROM lexeme_relations WHERE id!=1"
            ).fetchall(),
            [("", "")] * 3,
        )
        self.db.execute(
            "UPDATE lexeme_relations SET explanation='Human clarification' WHERE id=1"
        )
        upgrade(self.db)
        self.assertEqual(
            self.db.execute(
                "SELECT explanation,ai_explanation FROM lexeme_relations WHERE id=1"
            ).fetchone(),
            ("Human clarification", "Appearance versus results"),
        )

    def test_missing_review_table_is_supported(self):
        self.db.execute("DROP TABLE paronym_review_items")
        upgrade(self.db)
        self.assertEqual(
            self.db.execute(
                "SELECT explanation FROM lexeme_relations WHERE id=1"
            ).fetchone()[0],
            "",
        )

    def test_v1_upgrade_preserves_provenance_review_snapshots_and_recovery(self):
        repair.migrate(self.db)
        record = repair.rows(self.db, "SELECT * FROM senses WHERE id=1")[0]
        repair.set_origin(self.db, "senses", 1, "ai", "fixture-model")
        self.db.execute(
            "UPDATE content_origins SET reviewed_hash=content_hash,reviewed_by='editor'"
        )
        self.db.execute("INSERT INTO books(id,title,edition) VALUES(1,'Fixture','')")
        self.db.execute(
            "INSERT INTO relationship_review_items(proposal_key,book_id,source_lexeme_id,target_lexeme_id,relation_type,created_at,source_snapshot) VALUES('stale',1,1,2,'related','now','do not refresh')"
        )
        review = repair.rows(self.db, "SELECT * FROM relationship_review_items")
        # Simulate the exact pre-upgrade column/version contract.
        self.db.execute("ALTER TABLE lexeme_relations DROP COLUMN explanation")
        self.db.execute("ALTER TABLE lexeme_relations DROP COLUMN ai_explanation")
        self.db.execute("DELETE FROM _rx_versions WHERE version>=2")
        origins = repair.rows(self.db, "SELECT * FROM content_origins")
        recovery = repair.rows(self.db, "SELECT * FROM _rx_recovery")
        audit = repair.rows(self.db, "SELECT * FROM paronym_review_items")
        self.db.commit()
        self.assertTrue(repair.migrate(self.db)["changed"])
        self.assertEqual(
            review, repair.rows(self.db, "SELECT * FROM relationship_review_items")
        )
        self.assertEqual(origins, repair.rows(self.db, "SELECT * FROM content_origins"))
        self.assertEqual(recovery, repair.rows(self.db, "SELECT * FROM _rx_recovery"))
        self.assertEqual(
            audit, repair.rows(self.db, "SELECT * FROM paronym_review_items")
        )
        self.assertEqual(repair.origin(self.db, "senses", record)["origin"], "ai")
        self.assertFalse(repair.migrate(self.db)["changed"])
        self.assertFalse(self.db.execute("PRAGMA foreign_key_check").fetchall())

    def test_legacy_undo_snapshot_accounts_only_for_additive_fields(self):
        original = repair.rows(self.db, "SELECT * FROM lexeme_relations WHERE id=1")[0]
        upgrade(self.db)
        actual = repair.rows(self.db, "SELECT * FROM lexeme_relations WHERE id=1")[0]
        self.assertEqual(
            legacy_snapshot(original, ai_reason="Appearance versus results"), actual
        )
        self.db.execute(
            "UPDATE lexeme_relations SET explanation='Later edit' WHERE id=1"
        )
        self.assertNotEqual(
            legacy_snapshot(original, ai_reason="Appearance versus results"),
            repair.rows(self.db, "SELECT * FROM lexeme_relations WHERE id=1")[0],
        )
