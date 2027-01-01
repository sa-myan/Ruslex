import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lexicon_core import book_gaps, book_refs, repair, word_usage
from processing import adverb_repair, enrichment_merge, quality, morphology_references
from processing.storage import write_database, read_database


class AdverbTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.live = self.work / "candidate.db"
        with sqlite3.connect(self.live) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            repair.migrate(db)
            db.executescript("""
            INSERT INTO books VALUES(1,'Book','');
            INSERT INTO pages VALUES
             (1,1,239,238,'Письмо должно содержать не менее 20 предложений.','fixture'),
             (2,1,115,114,'Мало студентов, мало денег.','fixture');
            INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
             (1,'мало','ADVB','word'), (2,'мало','NUMR','word'),
             (3,'менее','ADVB','word'), (4,'не менее','ADVB','expression'),
             (5,'много','ADVB','word');
            INSERT INTO expression_components(expression_id,word_id,position,surface)
             VALUES(4,1,2,'менее');
            INSERT INTO senses(id,lexeme_id,meaning) VALUES
             (11,1,'not much'),(12,1,'few or little'),(13,1,'not enough');
            INSERT INTO patterns VALUES(101,12,'мало кого/чего? (род.)',1);
            INSERT INTO examples VALUES(102,12,'Осталось мало времени.','Little time remains.',1);
            INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type,source_sense_id)
             VALUES(1,5,'antonym',12);
            INSERT INTO lexeme_pages VALUES
             (2,2,'мало','Мало студентов, мало денег.',2),
             (3,1,'менее','не менее 20 предложений',1),
             (4,1,'не менее','не менее 20 предложений',1);
            INSERT INTO lexeme_book_checks
             SELECT 1,1,'менее','old','present','мало','ADVB','word',
             '[[11,"not much",""],[12,"few or little",""],[13,"not enough",""]]',
             markdown,'не менее 20','old comparative','model' FROM pages WHERE id=1;
            """)
            book_refs.derived(db)
            repair.set_origin(db, "senses", 12, "ai")

    def run_repair(self, apply=True):
        return adverb_repair.run(
            self.live, self.work / "backups", lemma="мало", confirmed=apply
        )

    def test_existing_repair_keeps_ids_and_real_citations(self):
        preview = self.run_repair(False)
        self.assertEqual(preview["move_sense"]["sense_id"], 12)
        self.assertEqual(
            preview["retire_references"], [dict(entry_id=1, page_id=1, surface="менее")]
        )
        self.assertEqual(preview["components"][0]["target"], 3)
        result = self.run_repair()
        self.assertEqual(result["reference_pages_after"], {"1": 0, "2": 1, "3": 1})
        with read_database(Path(result["backup"])) as old:
            self.assertEqual(
                old.execute("SELECT word_id FROM expression_components").fetchone()[0],
                1,
            )
        with read_database(self.live) as db:
            self.assertEqual(
                db.execute("SELECT word_id FROM expression_components").fetchone()[0], 3
            )
            self.assertEqual(
                dict(db.execute("SELECT id,lexeme_id FROM senses")),
                {11: 1, 12: 2, 13: 1},
            )
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT source_lexeme_id,source_sense_id FROM lexeme_relations"
                    ).fetchone()
                ),
                (2, 12),
            )
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT e.id,p.id FROM examples e JOIN patterns p USING(sense_id) WHERE sense_id=12"
                    ).fetchone()
                ),
                (102, 101),
            )
            self.assertEqual(
                db.execute(
                    "SELECT proof FROM _rx_retired_expression_checks"
                ).fetchone()[0],
                "не менее 20",
            )
            self.assertEqual(
                adverb_repair._links(db, [1, 2, 3, 4]),
                {(2, 2, "мало"), (3, 1, "менее"), (4, 1, "не менее")},
            )
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=1"
                ).fetchone()
            )
            self.assertFalse(book_gaps.detail(db, 1)["passages"][0]["can_link"])
            scan = morphology_references._scan(db, entry_ids=[1], all_books=True)[0]
            self.assertNotIn(
                "менее", [m["surface"] for m in scan["entries"][0]["matches"]]
            )
        self.assertEqual(self.run_repair()["live_mutation"], "none")

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "needs Russian morphology")
    def test_dictionary_wide_repair_includes_legacy_quantity_case(self):
        from processing.dictionary_audit import run
        result = run(self.live, self.work / "backups", confirmed=True)
        self.assertEqual(result["repairs"], {"sense": 1, "retire_reference": 1, "component": 1})
        self.assertEqual(result["references_after"], 3)
        self.assertEqual(self.run_repair()["live_mutation"], "none")

    def test_existing_numeral_sense_prevents_overwrite(self):
        with write_database(self.live) as db:
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(2,'a few')")
        plan = self.run_repair()
        self.assertTrue(plan["held"])
        self.assertIsNone(plan["move_sense"])

    def test_saved_checks_and_new_evidence_must_agree_with_headword(self):
        item = dict(
            word=dict(id=1, lemma="мало", pos="ADVB", entry_type="word"),
            link=dict(lexeme_id=1, page_id=1, surface="менее"),
            meanings=[],
            page="Не менее двадцати минут.",
        )
        result = dict(
            decision="present",
            confidence="high",
            excerpt=item["page"],
            reason="Comparative",
        )
        self.assertEqual(book_refs.check_row(item, result, "old")[4], "uncertain")
        reviewed = quality.validate(
            item, dict(result, decision="keep", membership=result), "evidence"
        )
        self.assertEqual(reviewed["decision"], "uncertain")
        self.assertNotIn("membership", reviewed)
        self.assertTrue(word_usage.compatible("мало", "ADVB", "Мáло"))
        self.assertTrue(word_usage.compatible("кошка", "NOUN", "кошек"))
        self.assertTrue(word_usage.compatible("давать", "VERB", "давай"))
        self.assertEqual(word_usage.component_lemma("много", "ADVB", "более"), "более")
        self.assertIsNone(word_usage.component_lemma("мало", "ADVB", "другое"))

    @unittest.skipUnless(
        importlib.util.find_spec("pymorphy3"), "needs Russian morphology"
    )
    def test_genitive_quantity_and_verb_modifier_are_separate(self):
        for pos, text, conflict in [
            ("ADVB", "У меня ма́ло денег.", True),
            ("NUMR", "У меня ма́ло денег.", False),
            ("NUMR", "Мы мало общаемся.", True),
            ("ADVB", "Мы мало общаемся.", False),
            ("NUMR", "Времени было очень мало.", False),
            ("ADVB", "Одного часа мало.", False),
        ]:
            self.assertEqual(
                word_usage.quantity_conflict("мало", pos, text), conflict, text
            )

    def test_import_reuses_completed_batch_and_corrects_components(self):
        import shutil

        with write_database(self.live) as db:
            db.execute("DELETE FROM lexeme_pages WHERE lexeme_id=4")
            db.execute("DELETE FROM lexemes WHERE id=4")
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(9,'очень','ADVB')")
        shutil.copyfile(self.live, self.work / "baseline.db")

        def sense(meaning, patterns):
            return dict(meaning=meaning, tags={}, patterns=patterns, examples=[])

        item = dict(
            id=5,
            aspect=None,
            animacy=None,
            senses=[sense("many", ["много чего? (род.)"]), sense("often", [])],
            relations=[dict(source_sense_index=0), dict(source_sense_index=1)],
        )
        phrase = dict(
            components=[
                dict(lemma="не", pos="PRCL", surface="не"),
                dict(lemma="мало", pos="ADVB", surface="менее"),
            ],
            senses=[sense("at least", [])],
            attestations=[dict(page_id=1, surface="не менее")],
        )
        with (
            patch.object(enrichment_merge, "checked_workspace", return_value=self.live),
            patch.object(
                enrichment_merge,
                "_staged_lexemes",
                return_value=(
                    {5: dict(lemma="много", pos="ADVB", entry_type="word")},
                    {5: item},
                ),
            ),
            patch.object(
                enrichment_merge,
                "_staged_expressions",
                return_value=(
                    {1: "Письмо должно содержать не менее 20 предложений."},
                    {("не менее", "ADVB"): phrase},
                ),
            ),
        ):
            summary = enrichment_merge.apply_enrichment(self.work)
        self.assertEqual(summary["held_quantity_senses"], 1)
        self.assertEqual(summary["relationship_suggestions"], 1)
        with read_database(self.live) as db:
            self.assertEqual(
                db.execute(
                    "SELECT word_id FROM expression_components WHERE position=2"
                ).fetchone()[0],
                3,
            )
            self.assertEqual(
                [
                    r[0]
                    for r in db.execute("SELECT meaning FROM senses WHERE lexeme_id=5")
                ],
                ["often"],
            )
