import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from lexicon_core import book_refs, repair, word_usage
from processing import dictionary_audit, occurrence_guard, promotion, paradigms
from processing.storage import read_database, write_database


class ImportGuardTests(unittest.TestCase):
    def test_one_occurrence_cannot_be_credited_twice_in_a_batch(self):
        page = "Это хорошо."
        current = {k: dict(page=page) for k in (1, 2)}

        def units():
            return [
                dict(
                    input=dict(
                        key=k,
                        word=dict(lemma="хорошо", pos=p),
                        link=dict(lexeme_id=k, page_id=10, surface="хорошо"),
                    ),
                    result=dict(
                        decision="keep",
                        confidence="high",
                        membership=dict(decision="present"),
                    ),
                )
                for k, p in [(1, "ADVB"), (2, "PRED")]
            ]

        batch = units()
        occurrence_guard.hold_competing_claims(batch, current)
        for item in batch:
            self.assertEqual(item["result"]["decision"], "uncertain")
            self.assertNotIn("membership", item["result"])
        batch = units()
        occurrence_guard.hold_competing_claims(
            batch, {k: dict(page=page + " Он хорошо читает.") for k in current}
        )
        self.assertEqual([u["result"]["decision"] for u in batch], ["keep", "keep"])

    def test_component_alone_is_not_an_expression(self):
        self.assertFalse(word_usage.compatible("играть в шахматы", "VERB", "играет"))
        self.assertTrue(
            word_usage.compatible("играть в шахматы", "VERB", "играем в шахматы")
        )
        self.assertFalse(word_usage.compatible("реже", "ADVB", "редко"))


@unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "needs Russian morphology")
class DictionaryAuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.live = self.root / "live.db"
        self.backups = self.root / "backups"
        with sqlite3.connect(self.live) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            repair.migrate(db)
            db.executescript(paradigms.SCHEMA)
            db.executescript("""
            INSERT INTO books VALUES(1,'Book',''),(2,'Other','');
            INSERT INTO pages VALUES
            (1,1,1,1,'Давай читать по-русски.','fixture'),
            (2,2,1,1,'Вчера мы видели кошек.','fixture'),
            (3,2,2,2,'Я плохо знаю язык.','fixture'),
            (4,2,3,3,'Они пекут хлеб.','fixture'),
            (5,1,2,2,'Это хорошо.','fixture'),
            (6,1,3,3,'Сейчас или никогда.','fixture');
            INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
            (1,'дать','VERB','word'),(2,'давать','VERB','word'),
            (3,'по','PREP','word'),(4,'кошка','NOUN','word'),(5,'собака','NOUN','word'),
            (6,'плохо','ADVB','word'),(7,'плохо','PRED','word'),
            (8,'печь','VERB','word'),(9,'печь','NOUN','word'),
            (10,'хорошо','ADVB','word'),(11,'хорошо','PRED','word'),
            (12,'завтра','ADVB','word'),(13,'сейчас','ADVB','word'),
            (14,'сейчас или никогда','ADVB','expression');
            INSERT INTO expression_components(expression_id,word_id,position,surface)
            VALUES(14,12,1,'сейчас');
            INSERT INTO lexeme_pages VALUES
            (1,1,'давай','Давай читать по-русски.',1),
            (2,1,'давай','Давай читать по-русски.',1),
            (3,1,'по','Давай читать по-русски.',1),
            (4,2,'кошек','Вчера мы видели кошек.',1),
            (5,2,'кошек','Вчера мы видели кошек.',1),
            (6,3,'плохо','Я плохо знаю язык.',1),
            (7,3,'плохо','Я плохо знаю язык.',1),
            (10,5,'хорошо','Это хорошо.',1),(11,5,'хорошо','Это хорошо.',1);
            INSERT INTO _rx_evidence VALUES(5,2,'кошек','abc','human_keep','','human');
            INSERT INTO senses(id,lexeme_id,meaning) VALUES
            (20,8,'bake'),(21,9,'oven'),(22,10,'well'),(23,11,'well');
            INSERT INTO examples VALUES(17,21,'Они пекут хлеб.','They bake bread.',1);
            INSERT INTO lexeme_forms(lexeme_id,lemma_at_generation,pos_at_generation,form,form_key,grammemes,created_at)
            VALUES(1,'дать','VERB','давай','даваи','VERB','now'),(2,'давать','VERB','давай','даваи','VERB','now');
            INSERT INTO _rx_book_attestations SELECT 9,4,2,'печь','NOUN','word','пекут',markdown,4,'пекут','inflection' FROM pages WHERE id=4;
            """)

    def run_audit(self, confirmed=False):
        return dictionary_audit.run(
            self.live, self.backups, confirmed=confirmed, details=True
        )

    def test_complete_sweep_and_reversible_repairs(self):
        result = self.run_audit()
        self.assertEqual(result["scanned"]["entries"], 14)
        self.assertEqual(result["scanned"]["pages"], 6)
        self.assertEqual(result["live_mutation"], "none")
        self.assertFalse(self.backups.exists())
        self.assertEqual(result["repairs"], {"component": 1, "retire_reference": 4})
        self.assertEqual(
            result["held"],
            dict(
                different_word=1,
                shared_single_occurrence=1,
                shared_gloss=1,
                sense_grammar=1,
                paradigm_mismatch=1,
            ),
        )
        applied = self.run_audit(True)
        with read_database(Path(applied["backup"])) as backup, read_database(
            self.live
        ) as db:
            self.assertEqual(len(dictionary_audit._links(backup)), 10)
            self.assertEqual(
                {r[0] for r in dictionary_audit._links(db)}, {2, 4, 5, 6, 10, 11}
            )
            self.assertEqual(
                db.execute("SELECT word_id FROM expression_components").fetchone()[0],
                13,
            )
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM _rx_recovery WHERE actor='dictionary-audit'"
                ).fetchone()[0],
                4,
            )
            self.assertEqual(
                set(map(tuple, db.execute("SELECT * FROM lexeme_book_refs"))),
                set(map(tuple, backup.execute("SELECT * FROM lexeme_book_refs"))),
            )
        self.assertEqual(self.run_audit(True)["repairs"], {})
        self.assertEqual(len(list(self.backups.glob("*.db"))), 1)

    def test_promotion_rechecks_stale_candidate_and_ignores_baseline_issues(self):
        workspace = self.root / "import"
        promotion.create_workspace(self.live, workspace)
        promotion.plan(self.live, workspace)
        with write_database(workspace / "candidate.db") as db:
            db.execute(
                "INSERT INTO lexeme_pages VALUES(12,6,'сейчас','Сейчас или никогда.',1)"
            )
        with self.assertRaisesRegex(ValueError, "Conflicting import surface"):
            promotion.plan(self.live, workspace)

    def test_concurrent_edit_aborts_repair(self):
        backup = dictionary_audit._backup

        def intervening_change(*args):
            result = backup(*args)
            with write_database(self.live) as db:
                db.execute("UPDATE lexemes SET notes='manual' WHERE id=3")
            return result

        with patch.object(dictionary_audit, "_backup", side_effect=intervening_change):
            with self.assertRaisesRegex(RuntimeError, "changed during audit"):
                self.run_audit(True)
        with read_database(self.live) as db:
            self.assertEqual(
                db.execute("SELECT notes FROM lexemes WHERE id=3").fetchone()[0],
                "manual",
            )
            self.assertEqual(len(dictionary_audit._links(db)), 10)
