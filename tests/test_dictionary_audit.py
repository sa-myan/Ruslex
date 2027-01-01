import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from lexicon_core import book_refs, lexical, repair, word_usage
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

    def test_whole_word_required_in_this_quote_even_if_present_elsewhere(self):
        for page, form, quote in [
            ("Немного книг. Он много пишет.", "много", "много книг."),
            ("Это томаты.", "том", "Это том"),
            ("Говорю по-русски.", "русски", "русски."),
        ]:
            with self.subTest(page=page), self.assertRaises(book_refs.ClippedProof):
                book_refs.exact_proof(page, form, quote)
        self.assertEqual(
            book_refs.exact_proof(
                "Немного книг. И много книг.", "много", "много книг."
            ),
            "много книг.",
        )
        self.assertEqual(
            book_refs.exact_proof("Вот слова́рь¹", "словарь", "Вот слова́рь"),
            "Вот слова́рь",
        )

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

    def test_private_baseline_is_repeatable_and_does_not_change_live_data(self):
        import json
        from lexicon_core import families
        from processing import dictionary_baseline, pronunciations

        with sqlite3.connect(self.live) as db:
            families.install(db)
            db.executescript(pronunciations.SCHEMA)
            db.executescript("""
                UPDATE lexemes SET notes='private note' WHERE id=1;
                INSERT INTO word_families(family_key,label) VALUES('a','A'),('b','B');
                INSERT INTO family_members(family_id,lexeme_id) VALUES(1,1),(2,2),(2,4);
                INSERT INTO lexeme_pronunciations(lexeme_id,stressed,source,created_at)
                  VALUES(1,'кот','manual','now');
                INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type)
                  VALUES(1,2,'aspect_pair'),(2,3,'derivation'),(3,2,'derivation');
            """)
        before = self.live.read_bytes()
        args = (self.live, self.root / 'absent.db', self.root / 'audits')
        first = dictionary_baseline.run(*args)
        second = dictionary_baseline.run(*args, compare_to=Path(first["report"]).name)
        self.assertEqual(second["comparison"]["changed"], [])
        self.assertEqual(second["comparison"]["entered_filter"], 0)
        self.assertEqual(second["comparison"]["left_filter"], 0)
        self.assertNotIn("private note", json.dumps(second))
        with self.assertRaises(ValueError):
            dictionary_baseline.run(*args, compare_to="../" + Path(first["report"]).name)
        self.assertEqual(self.live.read_bytes(), before)
        self.assertEqual(first["live_mutation"], "none")
        self.assertEqual(first["ai_calls"], 0)
        self.assertEqual(first["relationships"]["findings"]["derivation_cycle"], 2)
        self.assertEqual(first["relationships"]["reciprocal_aspects"], "unavailable")
        self.assertEqual(first["families"]["singletons"], 1)
        self.assertEqual(first["families"]["listed"], 1)
        self.assertEqual(first["pronunciations"]["spellings"]["spelling_mismatch"], 1)
        self.assertNotEqual(first["report"], second["report"])
        private = Path(first["report"]).read_text()
        self.assertNotIn("private note", private)
        data = json.loads(private)
        self.assertEqual(len(data["gaps"]), first["not_from_book"])
        self.assertEqual(data["fingerprints"], json.loads(Path(second["report"]).read_text())["fingerprints"])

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

    def test_baseline_cli_compares_reciprocal_partners_without_network(self):
        from contextlib import redirect_stdout
        from io import StringIO
        import json
        from processing import cli

        reference = self.root / "reference.db"
        with sqlite3.connect(reference) as db:
            db.executescript("""
                CREATE TABLE words(id, bare, accented, type, rank, level);
                CREATE TABLE verbs(word_id, aspect, partner);
                INSERT INTO words(id, bare) VALUES(1,'дать'),(2,'давать');
                INSERT INTO verbs(word_id, partner) VALUES(1,'давать'),(2,'дать');
            """)
        with sqlite3.connect(self.live) as db:
            db.executescript("""
                UPDATE lexemes SET aspect='perfective' WHERE id=1;
                UPDATE lexemes SET aspect='imperfective' WHERE id=2;
                INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type)
                VALUES(2,1,'aspect_pair');
            """)
        output = StringIO()
        with patch.multiple(cli, LIVE_DB=self.live, WORK_ROOT=self.root, REFERENCE_DB=reference), redirect_stdout(output):
            cli.main(["dictionary-baseline"])
        summary = json.loads(output.getvalue())
        self.assertNotIn("dictionary", summary)
        self.assertEqual(summary["relationships"]["reciprocal_aspects"], {"corroborated": 1, "uncorroborated": 0})
        self.assertTrue(Path(summary["report"]).is_file())

    def test_saved_baseline_compares_one_sided_evidence_and_content(self):
        import json
        from processing import dictionary_baseline
        from lexicon_core import families

        reference = self.root / "reference.db"
        with sqlite3.connect(reference) as db:
            db.executescript("""
                CREATE TABLE words(id, bare, accented, type, rank, level);
                CREATE TABLE verbs(word_id, aspect, partner);
                INSERT INTO words(id, bare) VALUES(1,'дать'),(2,'давать');
                INSERT INTO verbs(word_id, partner) VALUES(1,'давать');
            """)
        args = self.live, reference, self.root / "audits"
        first = dictionary_baseline.run(*args)
        with sqlite3.connect(self.live) as db:
            families.install(db)
            db.executescript("""
                UPDATE lexemes SET notes='private' WHERE id=1;
                INSERT INTO pages VALUES(31,1,31,31,'дава́ть / дать (*что?*) *to give*','fixture');
                INSERT INTO word_families(family_key,label) VALUES('a','A');
                INSERT INTO family_members(family_id,lexeme_id,branch,prefix) VALUES
                    (1,1,'дать','за-'),(1,2,'дать','по-'),(1,3,'','на-');
                INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type)
                    VALUES(1,2,'aspect_pair');
                INSERT INTO senses(id,lexeme_id,meaning,description) VALUES
                    (50,8,'bake',''),(51,8,'bake','second description'),
                    (52,9,'oven',''), (53,10,'well','');
            """)
        result = dictionary_baseline.run(*args, compare_to=Path(first["report"]).name)
        self.assertIn("notes", result["comparison"]["changed"])
        self.assertIn("relationships", result["comparison"]["changed"])
        self.assertEqual(len(result["focus"]["branches"]), 2)
        self.assertIn("дать → давать", result["focus"]["aspects"][0])
        self.assertIn("glossary pages [31]", result["focus"]["aspects"][0])
        self.assertEqual(result["repeated_glosses"], dict(partial_repeat=1,usage_differs=1,identical_content=1))
        report = json.loads(Path(result["report"]).read_text())
        self.assertEqual(next(x for x in report["sense_comparison"] if x["entry_id"]==8)["identical_sets"], [[20,50]])
        self.assertEqual(len(report["comparison"]["entered_filter"]),result["comparison"]["entered_filter"])

    def test_relationship_scope_matches_csv_and_import_guards(self):
        from processing import audit

        with sqlite3.connect(self.live) as db:
            db.executescript("""
              INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,
                                            relation_type,source_sense_id,target_sense_id)
              VALUES(8,9,'related',20,21),(8,9,'related',NULL,NULL);
            """)
        workspace = self.root / "relations"
        promotion.create_workspace(self.live, workspace)
        promotion.plan(self.live, workspace)
        with write_database(workspace / "candidate.db") as db:
            db.execute("""INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,
                                       relation_type,source_sense_id,target_sense_id)
                       VALUES(9,8,'related',21,20)""")
            result = audit.make_audit(db, self.root / "csv", 5, 1)
            self.assertEqual(result["surplus_rows"], 1)
        with self.assertRaisesRegex(ValueError, "duplicate_scope"):
            promotion.plan(self.live, workspace)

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

    def test_real_phrase_variants_and_conflicts(self):
        from processing.citation_repair import expression_owner
        from processing.reference_inference import Phrases
        from processing.morphology_references import matches

        for lemma, surface in [
            ("речь идёт", "идёт речь"),
            ("чувствовать себя", "себя́ чу́вствовала"),
            ("произвести впечатление", "впечатлéние произвелá"),
            ("принимать меры", "меры принимают"),
            ("принять решение", "решéние прíнял"),
            ("закрыть на ремонт", "закры́то на ремо́нт"),
            ("ввести в действие", "введена в действие"),
            ("выйти из строя", "вышедшие из строя"),
            ("принимать меры", "принимаемых мерах"),
            ("принимать решение", "принимаются решения"),
            ("принимать решение", "решение принималось"),
            ("принимать меры", "принимаются меры"),
            ("подходить по смыслу", "подходящими по смыслу"),
            ("и так далее", "и т.д."),
            ("как вас зовут", "Как вас_{з}зову́т?"),
        ]:
            with self.subTest(surface=surface):
                self.assertTrue(word_usage.compatible(lemma, "VERB", surface))
        for lemma, surface, owner in [
            ("дать возможность", "даёт возможность", "давать возможность"),
            ("как вы думаете", "Как ты ду́маешь", "как ты думаешь"),
            ("как тебя зовут", "как его зовут", "как его зовут"),
            ("как его зовут", "Как её зовут?", "как ее зовут"),
            ("задавать вопрос", "Задайте вопросы", "задать вопрос"),
            ("принять решение", "принимает решение", "принимать решение"),
            ("представить себе", "представлял себе", "представлять себе"),
            ("менять деньги", "поменять деньги", "поменять деньги"),
            ("принимать решение", "принимаются решение", None),
            ("принять решение", "принимаются решения", None),
            ("принимать решение", "принимаешься решение", None),
        ]:
            with self.subTest(surface=surface):
                self.assertFalse(word_usage.compatible(lemma, "VERB", surface))
                self.assertEqual(expression_owner(lemma, surface), owner)
        self.assertFalse(word_usage.compatible("если бы", "OTHER", "бы если"))
        decisions = Phrases({1: dict(lemma="принимать решение")}, paradigms.analyzer())
        self.assertEqual(
            set(
                matches(
                    "Принимаются решения. Принимается решения. Решение принималось.",
                    {},
                    {},
                    decisions,
                )
            ),
            {(1, "принимаются решения"), (1, "решение принималось")},
        )
        phrases = Phrases({1: dict(lemma="принимать меры")}, paradigms.analyzer())
        found = matches("Меры принимают. О принимаемых мерах.", {}, {}, phrases)
        self.assertEqual(set(found), {(1, "меры принимают"), (1, "принимаемых мерах")})

    def test_citation_text_preserves_offsets_and_whole_tokens(self):
        page = "Мо́й_друг видел радиоактивные изотопы⁴. Как вас_{з}зову́т?"
        self.assertEqual(len(book_refs.citation_text(page)), len(page))
        self.assertEqual(
            book_refs.surface_tokens(page),
            "мой друг видел радиоактивные изотопы как вас зовут".split(),
        )
        self.assertEqual(
            book_refs.exact_proof(page, "радиоактивные изотопы", page), page
        )
        self.assertNotIn("дом", book_refs.surface_tokens("дом2 x_дом дом⁴ик"))
        self.assertEqual(
            book_refs.surface_tokens("словáрь¹ и слóво¹²"), ["словарь", "и", "слово"]
        )
        self.assertEqual(book_refs.surface_tokens("ток_макс"), [])
        for lemma in ("много", "мало"):
            self.assertEqual(
                paradigms.generate(lemma, "NUMR", paradigms.analyzer()),
                ([], "invariable"),
            )

    def test_reassign_only_unique_unprotected_destination(self):
        with write_database(self.live) as db:
            db.executescript("""
            INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
                (31,'как его зовут','OTHER','expression'),(32,'как тебя зовут','OTHER','expression'),
                (33,'принимать решение','VERB','expression'),(34,'принять решение','VERB','expression'),
                (35,'много','ADVB','word'),(36,'много','NUMR','word');
            INSERT INTO pages VALUES
                (20,1,20,20,'— Как его зовут? — Иван.','fixture'),
                (21,1,21,21,'Он принимает решение.','fixture'),
                (22,1,22,22,'Как его зовут?','fixture'),
                (23,1,23,23,'У меня много друзей.','fixture'),
                (24,1,24,24,'Как его зовут? Как его зовут?','fixture');
            INSERT INTO lexeme_pages VALUES
                (32,20,'как его зовут','Как его зовут?',1),
                (34,21,'принимает решение','Он принимает решение.',1),
                (32,22,'как его зовут','Как его зовут?',1),
                (35,23,'много','У меня много друзей.',1),
                (32,24,'как его зовут','Как его зовут?',2);
            INSERT INTO _rx_evidence VALUES(32,22,'как его зовут','abc','human_keep','','human');
            """)
        plan = self.run_audit()
        self.assertEqual(plan["new_witnesses"], 3)
        self.assertEqual(self.run_audit(True)["reassigned_references"], 3)
        with read_database(self.live) as db:
            self.assertEqual(
                {(w, p) for w, p, _ in dictionary_audit._links(db) if p >= 20},
                {(31, 20), (33, 21), (32, 22), (36, 23), (32, 24)},
            )
            self.assertEqual(
                db.execute(
                    "SELECT original FROM _rx_book_attestations WHERE lexeme_id=31"
                ).fetchone()[0],
                "Как его зовут",
            )
        self.assertEqual(self.run_audit(True)["repairs"], {})

    def test_quantity_consolidation_and_price_usage(self):
        with write_database(self.live) as db:
            db.executescript("""
            INSERT INTO lexemes(id,lemma,pos) VALUES
              (31,'много','ADVB'),(32,'много','NUMR'),(33,'мало','NUMR'),
              (34,'сколько','ADVB'),(35,'сколько','NUMR');
            INSERT INTO senses(id,lexeme_id,meaning) VALUES
              (41,31,'many or much'),(42,32,'many, much, a lot of'),(43,33,'few or little'),
              (44,34,'how much, how many'),(45,35,'how many; how much');
            INSERT INTO patterns VALUES(51,41,'много кого/чего? (род.)',1),
              (52,42,'много кого/чего? (род.)',1),(53,43,'мало кого/чего? (род.)',1),
              (54,45,'сколько кого/чего? (род.)',1);
            INSERT INTO examples VALUES(61,41,'У меня много друзей.','I have many friends.',1),
              (62,44,'Сколько стоит эта сумка?','How much is this bag?',1),
              (63,45,'Вы не знаете, сколько стоит эта сумка?','Do you know how much this bag costs?',1),
              (64,44,'Сколько книг ты взял?','How many books did you take?',1);
            INSERT INTO example_patterns VALUES(61,51,'e','p','model');
            INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type,source_sense_id)
             VALUES(31,33,'antonym',41);
            """)
            repair.set_origin(db, "senses", 42, "ai")
        self.assertEqual(self.run_audit()["consolidated_senses"], 1)
        result = self.run_audit(True)
        self.assertEqual(result["repairs"]["example"], 2)
        with read_database(self.live) as db:
            self.assertEqual(
                dict(db.execute("SELECT id,sense_id FROM examples WHERE id>=61")),
                {61: 42, 62: 44, 63: 44, 64: 45},
            )
            self.assertEqual(
                dict(db.execute("SELECT id,active FROM senses WHERE id IN (41,42)")),
                {41: 0, 42: 1},
            )
            self.assertEqual(
                tuple(db.execute("SELECT * FROM example_patterns").fetchone()),
                (61, 52, "e", "p", "model"),
            )
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT source_lexeme_id,target_lexeme_id,source_sense_id,target_sense_id FROM lexeme_relations"
                    ).fetchone()
                ),
                (32, 33, 42, 43),
            )
        self.assertEqual(self.run_audit(True)["repairs"], {})

    def test_edited_quantity_example_and_sense_bound_proof_stay_intact(self):
        with write_database(self.live) as db:
            db.executescript("""
            INSERT INTO lexemes(id,lemma,pos) VALUES(31,'много','ADVB'),(32,'много','NUMR');
            INSERT INTO senses(id,lexeme_id,meaning) VALUES(41,31,'many or much'),(42,32,'many, much, a lot of');
            INSERT INTO patterns VALUES (51,41,'много чего?',1),(52,42,'много чего?',1);
            INSERT INTO examples VALUES(61,41,'У меня много друзей.','I have many friends.',1);
            """)
            repair.set_origin(db, "examples", 61, "human")
        self.assertEqual(self.run_audit()["consolidated_senses"], 0)
        with write_database(self.live) as db:
            repair.set_origin(db, "examples", 61, "ai")
            db.executescript("""
            INSERT INTO pages VALUES(21,1,21,21,'Я много читаю.','fixture');
            INSERT INTO lexeme_book_checks SELECT 31,21,'много','old','present','много','ADVB','word',
                '[[41,"many or much",""]]',markdown,markdown,'amount','model' FROM pages WHERE id=21;
            """)
        result = self.run_audit(True)
        self.assertEqual(result["consolidated_senses"], 0)
        self.assertEqual(result["held_after"]["quantity_sense"], 1)
        with read_database(self.live) as db:
            self.assertIn((31, 21, "много"), dictionary_audit._links(db))

    def test_import_rules_separate_questions_and_keep_ambiguous_uses(self):
        conflict = word_usage.context_conflict
        self.assertTrue(conflict("сколько", "ADVB", "Сколько книг он купил?"))
        self.assertFalse(conflict("сколько", "NUMR", "Сколько книг он купил?"))
        self.assertTrue(conflict("сколько", "NUMR", "Сколько стоит эта книга?"))
        self.assertFalse(conflict("сколько", "ADVB", "Сколько лет тебе?"))
        self.assertFalse(
            conflict("сколько", "ADVB", "Сколько книг и сколько стоит каждая?")
        )
        self.assertTrue(
            word_usage.quantity_pattern("сколько", ["сколько кого/чего? (род.)"])
        )

    def _quantity_check(self, page, quote, model="model"):
        with write_database(self.live) as db:
            db.executescript("""
            INSERT INTO lexemes(id,lemma,pos) VALUES(31,'много','ADVB'),(32,'много','NUMR');
            INSERT INTO senses(id,lexeme_id,meaning) VALUES(40,31,'a lot'),(41,31,'many or much'),(42,32,'many, much, a lot of');
            INSERT INTO patterns VALUES(51,41,'много чего?',1),(52,42,'много чего?',1);
            INSERT INTO examples VALUES(61,41,'У меня много друзей.','I have many friends.',1);
            """)
            db.execute("INSERT INTO pages VALUES(21,1,21,21,?,'fixture')", (page,))
            db.execute(
                """INSERT INTO lexeme_book_checks SELECT 31,21,'много','old','present','много','ADVB','word',
                '[[40,"a lot",""],[41,"many or much",""]]',markdown,?,'amount',? FROM pages WHERE id=21""",
                (quote, model),
            )

    def test_preserve_real_adverb_after_consolidation(self):
        page = "Он мно́го работает. У Анны много книг."
        self._quantity_check(page, "Он мно́го работает.")
        preview = self.run_audit()
        self.assertEqual(preview["quantity_citations"][0]["result"], "adverb")
        result = self.run_audit(True)
        self.assertEqual(result["consolidated_senses"], 1)
        with read_database(self.live) as db:
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT lexeme_id,start,original FROM _rx_book_attestations WHERE page_id=21"
                    ).fetchone()
                ),
                (31, 3, "мно́го"),
            )
            self.assertIn((31, 21, "много"), dictionary_audit._links(db))
            self.assertEqual(
                db.execute(
                    "SELECT revision FROM lexeme_book_checks WHERE page_id=21"
                ).fetchone()[0],
                "old",
            )
            self.assertEqual(
                db.execute("SELECT sense_id FROM examples WHERE id=61").fetchone()[0],
                42,
            )
        self.assertEqual(self.run_audit()["repairs"], {})

    def test_revalidate_only_quoted_use_on_mixed_page(self):
        page = "Он много работает. У Анны много книг."
        self._quantity_check(page, "У Анны много книг.")
        result = self.run_audit(True)
        self.assertEqual(result["quantity_citations"][0]["result"], "numeral")
        with read_database(self.live) as db:
            self.assertIn((32, 21, "много"), dictionary_audit._links(db))
            self.assertNotIn((31, 21, "много"), dictionary_audit._links(db))
            self.assertEqual(
                db.execute(
                    "SELECT start FROM _rx_book_attestations WHERE page_id=21"
                ).fetchone()[0],
                page.rindex("много"),
            )

    def test_ambiguous_proof_staged_against_final_meanings_only(self):
        from lexicon_core import reference_review

        page = "Это очень много."
        self._quantity_check(page, page)
        result = self.run_audit(True)
        self.assertEqual(result["quantity_citations"][0]["result"], "review")
        self.assertEqual(result["consolidated_senses"], 1)
        with read_database(self.live) as db:
            self.assertNotIn((31, 21, "много"), dictionary_audit._links(db))
            self.assertNotIn((32, 21, "много"), dictionary_audit._links(db))
            card = reference_review.next_item(db, "pending", 0)
            self.assertFalse(card["stale"])
            self.assertEqual(card["passages"], [page])
            self.assertEqual([s["id"] for s in card["meanings"]], [40])
            self.assertEqual(
                db.execute(
                    "SELECT proof FROM lexeme_book_checks WHERE page_id=21"
                ).fetchone()[0],
                page,
            )
        self.assertEqual(self.run_audit(True)["repairs"], {})

    def test_approved_check_is_not_downgraded(self):
        self._quantity_check(
            "Это очень много.", "Это очень много.", "human:book-reference"
        )
        result = self.run_audit(True)
        self.assertEqual(result["consolidated_senses"], 0)
        self.assertEqual(result["held_after"]["quantity_sense"], 1)
        citation = result["quantity_citations"][0]
        self.assertEqual(citation["result"], "held")
        self.assertEqual(citation["excerpt"], "Это очень много.")
        self.assertEqual(citation["reason"], "amount")

    def test_clipped_word_is_not_new_evidence(self):
        self._quantity_check("Немного книг. Он много пишет.", "много книг.")
        result = self.run_audit(True)
        self.assertEqual(result["held_after"]["clipped_surface"], 1)
        self.assertEqual(result["quantity_citations"][0]["result"], "held")
        self.assertEqual(result["consolidated_senses"], 0)

    def test_cut_off_verb_does_not_create_a_numeral(self):
        self._quantity_check("Он много работал.", "Он много работ")
        result = self.run_audit()
        self.assertEqual(result["quantity_citations"][0]["result"], "review")

    def test_replace_only_with_independent_correct_expression(self):
        with write_database(self.live) as db:
            db.executescript("""
            INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
                (31,'как его зовут','OTHER','expression'),(32,'как тебя зовут','OTHER','expression'),
                (33,'писать диктант','VERB','expression'),(34,'написать диктант','VERB','expression');
            INSERT INTO pages VALUES
                (20,1,20,20,'— Как его зовут? — Иван.','fixture'),
                (21,1,21,21,'Меня́ зову́т — А как тебя́ зову́т?','fixture'),
                (22,1,22,22,'Напишите диктант.','fixture'),
                (23,1,23,23,'Она написала диктант.','fixture');
            INSERT INTO lexeme_pages VALUES
                (32,20,'как его зовут','Как его зовут?',1),
                (33,22,'напишите диктант','Напишите диктант.',1);
            """)
        plan = self.run_audit()
        self.assertEqual(plan["replacement_search"]["32"]["pages"], [21])
        self.assertEqual(plan["replacement_search"]["33"]["status"], "no_match")
        result = self.run_audit(True)
        self.assertIn(33, result["newly_unlinked_ids"])
        self.assertNotIn(32, result["newly_unlinked_ids"])
        self.assertEqual(self.run_audit(True)["repairs"], {})
        with write_database(self.live) as db:
            db.execute(
                "INSERT INTO pages VALUES(24,2,24,24,'Мы писали диктант.','fixture')"
            )
        again = self.run_audit(True)
        self.assertEqual(again["replacement_search"]["33"]["pages"], [24])
        with read_database(self.live) as db:
            self.assertEqual(
                {(w, p) for w, p, s in dictionary_audit._links(db) if w >= 31},
                {(31, 20), (32, 21), (34, 22), (33, 24)},
            )

    equation = "**многоступенчатое** (упаривание) = много + ступеней"

    def _old_equation_review(self, linked=False):
        from processing import citation_repair

        self._quantity_check(self.equation, self.equation)
        with write_database(self.live) as db:
            db.executescript("""
            UPDATE senses SET active=0 WHERE id=41;
            UPDATE patterns SET active=0 WHERE id=51;
            UPDATE examples SET sense_id=42 WHERE id=61;
            """)
            citation_repair.queue_quantity(
                db,
                dict(entry_id=31, page_id=21, surface="много", excerpt=self.equation),
            )
            if linked:
                db.execute(
                    "INSERT INTO lexeme_pages VALUES (32,21,'много',?,1)",
                    (self.equation,),
                )

    def test_old_machine_card_resolved_once(self):
        self._old_equation_review()
        self.assertEqual(self.run_audit()["quantity_citations"][0]["result"], "numeral")
        result = self.run_audit(True)
        self.assertEqual(result["repairs"]["resolve_quantity"], 1)
        with read_database(self.live) as db:
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT lexeme_id,start,original,method FROM _rx_book_attestations WHERE page_id=21"
                    ).fetchone()
                ),
                (32, self.equation.rindex("много"), "много", "grammar"),
            )
            self.assertEqual(
                db.execute(
                    "SELECT status FROM book_reference_review WHERE page_id=21"
                ).fetchone()[0],
                "stale",
            )
            self.assertEqual(
                db.execute(
                    "SELECT proof FROM lexeme_book_checks WHERE page_id=21"
                ).fetchone()[0],
                self.equation,
            )
        self.assertEqual(self.run_audit(True)["repairs"], {})

    def test_equation_does_not_duplicate_a_known_numeral(self):
        self._old_equation_review(linked=True)
        result = self.run_audit(True)
        self.assertEqual(
            result["quantity_citations"][0]["result"], "numeral_already_linked"
        )
        with read_database(self.live) as db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM _rx_book_attestations WHERE page_id=21"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                db.execute(
                    "SELECT status FROM book_reference_review WHERE page_id=21"
                ).fetchone()[0],
                "stale",
            )

    def test_manual_or_stale_card_is_untouched(self):
        self._old_equation_review()
        for sql in (
            "UPDATE book_reference_review SET status='deferred'",
            "UPDATE book_reference_review SET status='pending',snapshot='old'",
        ):
            with write_database(self.live) as db:
                db.execute(sql)
            self.assertNotIn("resolve_quantity", self.run_audit()["repairs"])

    def test_textbook_equation_in_future_book(self):
        from processing import book_attribution, quality
        from lexicon_core import reference_review

        self._old_equation_review()
        with write_database(self.live) as db:
            db.execute(
                "INSERT INTO pages VALUES(22,2,22,22,?,'fixture')", (self.equation,)
            )
            planned, *_ = book_attribution._scan(
                db, paradigms.analyzer(), 2, set(), {31, 32}
            )
            self.assertEqual(set(planned), {(32, 2)})
            self.assertEqual(planned[32, 2]["start"], self.equation.rindex("много"))
            item, *_ = reference_review.source(
                db, dict(lexeme_id=31, page_id=22, surface="много")
            )
            answer = dict(
                decision="present",
                confidence="high",
                excerpt=self.equation,
                reason="Name",
            )
            self.assertEqual(book_refs.check_row(item, answer, "model")[4], "uncertain")
            clipped = dict(answer, excerpt="много + ступеней")
            self.assertEqual(
                book_refs.check_row(item, clipped, "model")[4], "uncertain"
            )
            self.assertEqual(
                quality.validate(item, dict(answer, decision="keep"), "evidence")[
                    "decision"
                ],
                "uncertain",
            )
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(32,22,'много','old','remove','wrong identity','manual',1)"
            )
            self.assertFalse(
                book_attribution._scan(db, paradigms.analyzer(), 2, set(), {31, 32})[0]
            )
        for line in (
            "многоступенчатое",
            "много + ступеней",
            "многоэтажный = много + этаж",
            self.equation + "\nОн много читает.",
            "многократно = много + раз",
            "многоэтажный = много + этажей + школа",
        ):
            self.assertFalse(word_usage.quantity_decomposition("много", line))
        self.assertTrue(
            word_usage.quantity_decomposition("мало", "малоэтажный = ма́ло + этаже́й")
        )

    def test_recover_only_verbatim_adjacent_excerpts(self):
        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos) VALUES(31,'комната','NOUN');
                INSERT INTO pages VALUES
                (20,1,20,20,'Это моя большая ко́мната.','fixture'),
                (21,1,21,21,'Вот новая квартира. Комната пустая.','fixture'),
                (22,1,22,22,'Это моя большая комната. Комната светлая.','fixture'),
                (23,1,23,23,'Это моя большая комната.','fixture');
                INSERT INTO lexeme_pages VALUES
                (31,20,'комната','Это моя большая',1),
                (31,21,'комната','Вот новая квартира',1),
                (31,22,'комната','Это моя большая',2),
                (31,23,'комната','Это моя большая',1);
                INSERT INTO _rx_evidence VALUES (31,23,'комната','x','human_keep','','human');
            """)
        result = self.run_audit(True)
        self.assertEqual(result["repairs"]["extend_excerpt"], 1)
        self.assertEqual(result["held_after"]["surface_missing_from_excerpt"], 3)
        with read_database(self.live) as db:
            self.assertEqual(
                db.execute(
                    "SELECT context FROM lexeme_pages WHERE page_id=20"
                ).fetchone()[0],
                "Это моя большая ко́мната",
            )
        self.assertEqual(self.run_audit(True)["repairs"], {})

    def test_checkpoint_with_partial_word_is_held_without_deleting_evidence(self):
        import json
        from processing import quality

        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos) VALUES(31,'комната','NOUN');
                INSERT INTO pages VALUES(20,1,20,20,'Это некомната с видом на море. Это комната.','fixture');
                INSERT INTO lexeme_pages VALUES(31,20,'комната','Это комната.',1);
            """)
            item = next(
                i for i in quality.inputs(db, "evidence") if i["word"]["id"] == 31
            )
        work = self.root / "quality_old"
        work.mkdir()
        (work / "manifest.json").write_text(json.dumps(dict(kind="evidence")))
        path = work / "saved.json"
        path.write_text(
            json.dumps(
                dict(
                    input=item,
                    fingerprint=repair.fingerprint(item),
                    result=dict(
                        decision="keep",
                        confidence="high",
                        reason="earlier model",
                        excerpt="комната с видом на море.",
                    ),
                )
            )
        )
        original = path.read_bytes()
        self.assertEqual(
            quality.plan(self.live, work)["proposals"], {"unresolved_excerpt": 1}
        )
        self.assertIsNone(
            quality.apply(self.live, work, self.backups, confirmed=True)["backup"]
        )
        self.assertEqual(path.read_bytes(), original)
        with read_database(self.live) as db:
            self.assertIn((31, 20, "комната"), dictionary_audit._links(db))

    def test_complete_sentence_is_not_extended_into_the_next_one(self):
        from processing.citation_repair import extend_excerpt

        self.assertIsNone(
            extend_excerpt(
                "Вот наша квартира. Комната на юге.", "комната", "Вот наша квартира."
            )
        )

    def test_price_and_count_references_follow_the_quoted_use(self):
        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos) VALUES
                    (31,'много','ADVB'),(32,'много','NUMR'),
                    (34,'сколько','ADVB'),(35,'сколько','NUMR');
                INSERT INTO pages VALUES
                (109,1,109,109,'Сколько они стоят? — Сколько стоит эта книга?
— 140 рублей. Сколько они стоят?','fixture'),
                (525,2,525,525,'Студенты спросили преподавателя, сколько стоит проездной билет на все виды транспорта.','fixture'),
                (654,2,654,654,'Сколько стоит билет в разных видах транспорта?','fixture'),
                (658,2,658,658,'Хотя́ в Москве́ мно́го кинотеа́тров, ...
Хотя́ в метро́ всегда́ мно́го люде́й, ...','fixture'),
                (700,2,700,700,'Там было много медицинских инструментов и много разных лекарств.','fixture');
                INSERT INTO lexeme_pages VALUES
                (35,109,'сколько','— Сколько стоит эта книга? — 140 рублей.',3),
                (35,525,'сколько','Студенты спросили преподавателя, сколько стоит проездной билет на все виды транспорта.',1),
                (35,654,'сколько','Сколько стоит билет в разных видах транспорта?',1),
                (31,658,'много','Хотя́ в метро́ всегда́ мно́го люде́й, ...',2),
                (32,658,'много','Хотя́ в Москве́ мно́го кинотеа́тров, ...',2),
                (31,700,'много','Там было много медицинских инструментов и много разных лекарств.',2);
            """)
        report = dictionary_audit.run(self.live, self.backups)
        self.assertEqual(
            [
                line
                for line in report["grammar_changes"]
                if "сколько" in line or "много" in line
            ],
            [
                "page ID 109 · сколько · entry 35 → entry 34",
                "page ID 525 · сколько · entry 35 → entry 34",
                "page ID 654 · сколько · entry 35 → entry 34",
                "page ID 658 · много · entry 31 → already linked",
                "page ID 700 · много · entry 31 → entry 32",
            ],
        )
        self.assertEqual(report["grammar_sample"], ["9 печь (NOUN) · Они пекут хлеб."])
        result = self.run_audit(True)
        self.assertEqual(result["held_after"].get("reference_grammar", 0), 0)
        with read_database(self.live) as db:
            self.assertEqual(
                {(w, p) for w, p, s in dictionary_audit._links(db) if w >= 31},
                {(34, 109), (34, 525), (34, 654), (32, 658), (32, 700)},
            )
            start, original = db.execute(
                "SELECT start,original FROM _rx_book_attestations WHERE page_id=109"
            ).fetchone()
            self.assertEqual(
                (start, original), (len("Сколько они стоят? — "), "Сколько")
            )
            self.assertEqual(
                db.execute(
                    "SELECT context FROM lexeme_pages WHERE page_id=658"
                ).fetchone()[0],
                "Хотя́ в Москве́ мно́го кинотеа́тров, ...",
            )
        self.assertEqual(self.run_audit(True)["repairs"], {})

    def test_mixed_unanchored_and_curated_pages_stay_intact(self):
        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos) VALUES (31,'много','ADVB'),(32,'много','NUMR');
                INSERT INTO pages VALUES
                (21,1,21,21,'Он много читает. Здесь много книг.','fixture'),
                (22,1,22,22,'Здесь много книг. Там много книг.','fixture'),
                (23,1,23,23,'Здесь много книг. Там много книг.','fixture'),
                (24,1,24,24,'Здесь много книг. Там много книг.','fixture');
                INSERT INTO lexeme_pages VALUES
                (31,21,'много','Здесь много книг.',2),
                (31,22,'много','У Иры много книг.',2),
                (31,23,'много','много книг.',2),
                (31,24,'много','Здесь много книг.',2);
                INSERT INTO _rx_evidence VALUES (31,24,'много','x','human_keep','','human');
            """)
        self.assertEqual(self.run_audit(True)["held_after"]["reference_grammar"], 4)
        with read_database(self.live) as db:
            self.assertEqual(
                {(w, p) for w, p, s in dictionary_audit._links(db) if w >= 31},
                {(31, p) for p in range(21, 25)},
            )

    def test_example_transfers_keep_matching_pattern_and_origin(self):
        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos) VALUES (34,'сколько','ADVB'),(35,'сколько','NUMR');
                INSERT INTO senses(id,lexeme_id,meaning) VALUES
                  (44,34,'how much, how many'),(45,35,'how many; how much'),
                  (46,34,'so much, so many'),(47,35,'so many; so much');
                INSERT INTO patterns SELECT id+10,id,'сколько кого/чего? (род.)',1 FROM senses WHERE id>=44;
                INSERT INTO examples VALUES
                  (61,44,'Сколько книг ты взял в библиотеке?','How many books did you borrow from the library?',1),
                  (62,44,'Сколько гостей придёт и сколько воды нужно купить?','How many guests are coming, and how much water do we need to buy?',1),
                  (63,46,'Сколько здесь людей!','There are so many people here!',1),
                  (64,46,'Сколько снега выпало!','So much snow fell!',1),
                  (65,44,'Сколько книг ты прочитал?','How many books did you read?',1),
                  (66,44,'Сколько книг ты купил?','How many books did you buy?',1),
                  (67,44,'Сколько сейчас времени?','What time is it?',1);
            """)
            for e in repair.rows(db, "SELECT * FROM examples WHERE id>=61"):
                pattern = repair.rows(
                    db, "SELECT * FROM patterns WHERE sense_id=?", (e["sense_id"],)
                )[0]
                db.execute(
                    "INSERT INTO example_patterns VALUES(?,?,?,?,?)",
                    (
                        e["id"],
                        pattern["id"],
                        (
                            repair.fingerprint(repair.record_content("examples", e))
                            if e["id"] != 65
                            else "stale"
                        ),
                        repair.fingerprint(repair.record_content("patterns", pattern)),
                        "manual" if e["id"] == 66 else "model",
                    ),
                )
                repair.set_origin(db, "examples", e["id"], "ai")
        result = self.run_audit(True)
        self.assertEqual(result["repairs"]["example"], 4)
        with read_database(self.live) as db:
            self.assertEqual(
                dict(db.execute("SELECT id,sense_id FROM examples WHERE id>=61")),
                {61: 45, 62: 45, 63: 47, 64: 47, 65: 44, 66: 44, 67: 44},
            )
            self.assertEqual(
                dict(db.execute("SELECT example_id,pattern_id FROM example_patterns")),
                {61: 55, 62: 55, 63: 57, 64: 57, 65: 54, 66: 54, 67: 54},
            )
            for e in repair.rows(db, "SELECT * FROM examples WHERE id>=61"):
                self.assertEqual(repair.origin(db, "examples", e)["origin"], "ai")
        self.assertEqual(self.run_audit(True)["repairs"], {})

    def test_import_guard_validates_unanimous_uses_even_with_short_quote(self):
        conflict = word_usage.context_conflict
        self.assertTrue(
            conflict(
                "сколько",
                "NUMR",
                "Сколько",
                page="Сколько стоит билет? Сколько они стоят?",
            )
        )
        self.assertTrue(conflict("много", "ADVB", "много свободного времени"))
        self.assertTrue(conflict("много", "ADVB", "много улиц, много трамваев"))
        self.assertFalse(
            conflict(
                "много", "ADVB", "Я буду много работать, чтобы заработать много денег."
            )
        )
        self.assertFalse(conflict("сколько", "NUMR", "Сколько стоит книг на полке?"))
        self.assertFalse(conflict("сколько", "ADVB", "Сколько сейчас времени?"))
        self.assertFalse(conflict("много", "ADVB", "Я много раз бывал в Москве."))

    def test_future_book_associates_only_clear_unclaimed_uses(self):
        from processing import book_attribution

        with write_database(self.live) as db:
            db.executescript("""
              INSERT INTO lexemes(id,lemma,pos) VALUES
              (31,'много','ADVB'),(32,'много','NUMR'),(34,'сколько','ADVB'),(35,'сколько','NUMR');
              INSERT INTO pages VALUES
              (51,2,51,51,'У меня мно́го люде́й.','fixture'),
              (52,2,52,52,'Сколько стоит проездной билет?','fixture'),
              (53,2,53,53,'Сколько книг ты взял?','fixture'),
              (54,2,54,54,'Фильм «Он много читает».','fixture'),
              (55,2,55,55,'Он много работает. У него много книг.','fixture');
            """)

            def scan():
                return book_attribution._scan(
                    db, paradigms.analyzer(), 2, set(), {31, 32, 34, 35}
                )[0]

            self.assertEqual(
                {k: v["page_id"] for k, v in scan().items()},
                {(32, 2): 51, (34, 2): 52, (35, 2): 53},
            )
            db.executescript("""
              INSERT INTO lexeme_pages VALUES(31,51,'много','У меня мно́го люде́й.',1);
              INSERT INTO lexeme_book_prior VALUES(34,52,'сколько','v','remove','wrong identity','manual',1);
              UPDATE pages SET markdown='Сколько стои́т книг на полке?' WHERE id=53;
            """)
            self.assertFalse(scan())

    def test_unstressed_pronunciation_groups_survive_import_and_audit(self):
        from processing import ocr, validation
        from processing.morphology_references import matches

        raw = "мой_город моя_комната. Мой_друг моя_подруга. Моё_имя. Чьи_часы? Вот_наша_столица."
        reading = raw.replace("_", " ")
        self.assertEqual(book_refs.citation_text(raw), reading)
        self.assertEqual(ocr.tokenize(raw), ocr.tokenize(reading))
        self.assertTrue(validation.attested("моя комната", raw))
        self.assertEqual(
            book_refs.exact_proof(raw, "комната", "моя_комната"), "моя_комната"
        )
        found = matches(
            raw, {"комната": {("комната",): {31: {"комната": "headword"}}}}, {}
        )
        self.assertEqual(
            list(found[31, "комната"]),
            [(raw.index("комната"), raw.index("комната") + 7)],
        )
        with write_database(self.live) as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES (31,'комната','NOUN')")
            db.execute("INSERT INTO pages VALUES(21,1,21,21,?,'fixture')", (raw,))
            db.execute(
                "INSERT INTO lexeme_pages VALUES(31,21,'комната','мой_город моя_комната',1)"
            )
        audit = self.run_audit(True)
        self.assertNotIn("surface_missing_from_excerpt", audit["held_after"])
        with read_database(self.live) as db:
            self.assertEqual(
                db.execute(
                    "SELECT context FROM lexeme_pages WHERE page_id=21"
                ).fetchone()[0],
                "мой_город моя_комната",
            )
            self.assertEqual(
                db.execute("SELECT markdown FROM pages WHERE id=21").fetchone()[0], raw
            )

    def test_underscored_identifiers_and_disagreement_stay_intact(self):
        for raw in (
            "ток_макс",
            "пример_имя",
            "наш_код2",
            "x_мой_дом",
            "ш_к",
            "моя_город",
            "наше_газета",
            "МОЙ_ДОМ",
            "/мой_дом",
            "мой_дом.png",
            "наш__клуб",
            "_наша_школа_",
        ):
            self.assertEqual(book_refs.citation_text(raw), raw)

    def test_independent_exact_expression_preserves_book_and_import(self):
        with write_database(self.live) as db:
            db.executescript("""
              INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES (31,'дать возможность','VERB','expression');
              INSERT INTO pages VALUES
                (61,1,61,61,'давать — дать возможность кому? (3) что (с)делать?','fixture'),
                (62,1,62,62,'которая даёт возможность обычному человеку полететь в космос','fixture'),
                (63,2,63,63,'Он даёт возможность учиться.','fixture'),
                (64,1,64,64,'Это даёт возможность учиться.','fixture');
              INSERT INTO lexeme_pages SELECT 31,id,CASE WHEN id=61 THEN 'дать возможность'
                ELSE 'даёт возможность' END,markdown,1 FROM pages WHERE id>=61;
              INSERT INTO _rx_evidence VALUES (31,64,'даёт возможность','old','human_keep','','human');
            """)
        report = dictionary_audit.run(self.live, self.backups, confirmed=True)
        self.assertEqual(len(report["expression_changes"]), 1)
        self.assertIn("retained on page ID 61", report["expression_changes"][0])
        with read_database(self.live) as db:
            self.assertEqual(
                {p for w, p, s in dictionary_audit._links(db) if w == 31}, {61, 63, 64}
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM lexeme_book_refs WHERE lexeme_id=31"
                ).fetchone()[0],
                4,
            )
        self.assertEqual(self.run_audit(True)["repairs"], {})

    def test_repeated_expression_requires_a_unique_anchor(self):
        with write_database(self.live) as db:
            db.executescript("""
              INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
                (31,'как его зовут','OTHER','expression'),(32,'как её зовут','OTHER','expression');
              INSERT INTO pages VALUES
                (61,1,61,61,'Как её зовут? Анна. Как её зовут? Вера.','fixture');
              INSERT INTO lexeme_pages VALUES(31,61,'Как её зовут?','Как её зовут? Вера.',2);
            """)
        self.run_audit(True)
        with read_database(self.live) as db:
            self.assertEqual(
                db.execute(
                    "SELECT start FROM _rx_book_attestations WHERE lexeme_id=32"
                ).fetchone()[0],
                len("Как её зовут? Анна. "),
            )
        self.assertEqual(self.run_audit(True)["repairs"], {})

    def test_compact_review_uses_remaining_evidence(self):
        before = dictionary_audit.run(self.live, self.backups, compact=True)
        self.assertFalse(self.backups.exists())
        self.assertNotIn("review", before)
        self.assertIn("held", before)
        after = dictionary_audit.run(
            self.live, self.backups, compact=True, confirmed=True
        )
        self.assertIn("held_after", after)
        self.assertEqual(
            after["open_by_lemma"],
            dictionary_audit.run(self.live, self.backups, compact=True)[
                "open_by_lemma"
            ],
        )
        rows = [line for line in after["open_by_lemma"] if line.startswith("хорошо ")]
        self.assertEqual(len(rows), 1)
        self.assertIn("10-ADVB/11-PRED", rows[0])
        self.assertIn("shared well", rows[0])
        self.assertIn("page 5 Это хорошо.", rows[0])

    def expression_twins(self):
        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
                (31,'задавать вопрос','OTHER','expression'),
                (32,'задать вопрос','OTHER','expression'),
                (33,'задать вопрос','VERB','expression'),
                (34,'представлять себе','OTHER','expression'),
                (35,'представлять себе','VERB','expression'),
                (36,'представить себе','VERB','expression');
                INSERT INTO senses(id,lexeme_id,meaning) VALUES
                (40,32,'To ask a question'),(41,33,'to ask a question'),
                (42,34,'to imagine'),(43,35,'to imagine');
                INSERT INTO pages VALUES
                (31,1,31,31,'Задайте вопросы.','fixture'),
                (32,1,32,32,'Он представлял себе лето.','fixture'),
                (33,2,33,33,'Можно задать вопрос?','fixture');
                INSERT INTO lexeme_pages VALUES
                (31,31,'Задайте вопросы','Задайте вопросы.',1),
                (36,32,'представлял себе','Он представлял себе лето.',1),
                (32,33,'задать вопрос','Можно задать вопрос?',1),
                (33,33,'задать вопрос','Можно задать вопрос?',1);
            """)

    def test_reversible_twins_resolve_references_without_copying_other_pages(self):
        self.expression_twins()
        with write_database(self.live) as db:
            lexical.link(db, 34, 35, "duplicate", "earlier")
        preview = self.run_audit()
        self.assertEqual(preview["expression_groups"], ["задать вопрос · 32 → 33"])
        self.assertFalse(self.backups.exists())
        result = self.run_audit(True)
        self.assertEqual(result["expression_groups"], preview["expression_groups"])
        self.assertEqual(self.run_audit(True)["repairs"], {})
        with read_database(self.live) as db:
            self.assertEqual(
                lexical.active(db), {32: (33, "duplicate"), 34: (35, "duplicate")}
            )
            self.assertEqual(
                {
                    tuple(r)
                    for r in db.execute(
                        "SELECT lexeme_id,page_id FROM lexeme_book_occurrences WHERE lexeme_id>=31"
                    )
                },
                {(33, 31), (35, 32), (32, 33), (33, 33)},
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM senses WHERE id>=40").fetchone()[0], 4
            )
            self.assertFalse(
                any(
                    r["entry_id"] >= 31 and r["reason"].startswith("shared")
                    for r in result["review"]
                )
            )

    def test_expression_safeguards_and_import_screen(self):
        from processing import identity_cleanup, expression_identity

        self.expression_twins()
        with write_database(self.live) as db:
            self.assertNotIn(32, identity_cleanup.book_screen(db, 1))
            screen = identity_cleanup.book_screen(db, 2)
            self.assertEqual(screen[32], dict(role="duplicate", target=33))
            self.assertNotIn(34, screen)
            self.assertNotIn(
                32, expression_identity.proposals(db, lexical.entries(db), {33})
            )
            for sql in (
                "UPDATE lexemes SET notes='editor' WHERE id=32",
                "UPDATE lexemes SET human_status='kept' WHERE id=32",
                "UPDATE senses SET active=0 WHERE id=41",
                "UPDATE senses SET description=id WHERE id IN (40,41)",
                "INSERT INTO senses(lexeme_id,meaning) VALUES(33,'another reading')",
                "INSERT INTO lexemes(lemma,pos,entry_type) VALUES('задать вопрос','ADVB','expression')",
            ):
                db.execute("SAVEPOINT test")
                db.execute(sql)
                self.assertNotIn(32, identity_cleanup.book_screen(db, 2), sql)
                db.execute("ROLLBACK TO test")
                db.execute("RELEASE test")
            identity_cleanup.apply_screen(db, 2, screen)
            self.assertEqual(identity_cleanup.book_screen(db, 2), {})
            row = db.execute("SELECT * FROM lexemes WHERE id=32").fetchone()

            def owner(*values):
                senses = [dict(meaning=s) for s in values]
                return expression_identity.classified_owner(
                    db, "задать вопрос", senses, row, {32: 33}, set()
                )["id"]

            self.assertEqual(owner("to ask a question"), 33)
            self.assertEqual(owner("to ask a question", "another reading"), 32)

    def test_same_batch_prefers_classified_expression(self):
        import shutil
        from processing import enrichment_merge

        page = "Задайте вопросы."
        with write_database(self.live) as db:
            db.execute("INSERT INTO pages VALUES(31,1,31,31,?,'fixture')", (page,))
        shutil.copyfile(self.live, self.root / "candidate.db")
        shutil.copyfile(self.live, self.root / "baseline.db")
        phrase = dict(
            components=[],
            senses=[
                dict(meaning="to ask a question", tags={}, patterns=[], examples=[])
            ],
            attestations=[dict(page_id=31, surface="Задайте вопросы")],
        )
        batch = {("задать вопрос", pos): phrase for pos in ("OTHER", "VERB")}
        with (
            patch.object(enrichment_merge, "checked_workspace", return_value=self.live),
            patch.object(enrichment_merge, "_staged_lexemes", return_value=({}, {})),
            patch.object(
                enrichment_merge,
                "_staged_expressions",
                return_value=({31: page}, batch),
            ),
        ):
            report = enrichment_merge.apply_enrichment(self.root)
        self.assertEqual(report["new_expressions"], 1)
        self.assertEqual(report["expression_attestations"], 1)
        with read_database(self.root / "candidate.db") as db:
            self.assertEqual(
                db.execute(
                    "SELECT pos FROM lexemes WHERE lemma='задать вопрос'"
                ).fetchone()[0],
                "VERB",
            )

    def test_textbook_apposition_and_old_preposition(self):
        from processing import ocr

        for raw, target in (
            ("Вот_наша_столица_Москва.", "столица"),
            ("Хочу встрѣтиться съ тобой сѣгодня.", "с"),
        ):
            self.assertEqual(book_refs.exact_proof(raw, target, raw), raw)
            self.assertIn(target, [k for k, _ in ocr.tokenize(raw)])
            self.assertEqual(len(book_refs.citation_text(raw)), len(raw))
        for raw in (
            "наш_столица_Москва",
            "наша_столица_Москвы",
            "наша_столица_Файл",
            "съезд",
            "СЪ тобой",
            "съ файл",
        ):
            self.assertEqual(book_refs.citation_text(raw), raw)

    def test_specific_singleton_roles_and_ambiguous_counterexamples(self):
        self.assertTrue(
            word_usage.context_conflict("это", "NPRO", "Плёс — это мой родной город.")
        )
        self.assertTrue(
            word_usage.context_conflict("это", "NPRO", "Москва — это наша столица.")
        )
        self.assertFalse(
            word_usage.context_conflict("это", "NPRO", "Плёс — это моя родной город.")
        )
        self.assertFalse(
            word_usage.context_conflict("это", "PRCL", "Плёс — это мой родной город.")
        )
        self.assertFalse(
            word_usage.context_conflict(
                "это", "NPRO", "Что это? Плёс — это мой родной город."
            )
        )
        self.assertFalse(
            word_usage.context_conflict("это", "NPRO", "— Это мой родной город.")
        )
        cases = [
            ("много", "NUMR", "Что нового? — Работы, как всегда, много."),
            ("сколько", "NUMR", "д) Ско́лько? | 100 – сто | 800 – восемьсо́т |"),
            ("хорошо", "PRCL", "— Через полчаса. — Хорошо, жду вас."),
            ("хорошо", "PRCL", "— Хорошо. Я буду ждать тебя в 8.30."),
        ]
        with write_database(self.live) as db:
            db.executescript("""
              INSERT INTO lexemes(id,lemma,pos) VALUES
              (31,'много','ADVB'),(32,'много','NUMR'),(33,'сколько','ADVB'),
              (34,'сколько','NUMR'),(35,'хорошо','PRCL');
            """)
            for pid, ((lemma, pos, page), ids) in enumerate(
                zip(cases, [(31, 32), (33, 34), (10, 35), (10, 35)]), 40
            ):
                self.assertTrue(
                    word_usage.context_conflict(lemma, "ADVB", lemma, page=page)
                )
                self.assertFalse(word_usage.context_conflict(lemma, pos, page))
                db.execute(
                    "INSERT INTO pages VALUES(?,1,?,?,?,'fixture')",
                    (pid, pid, pid, page),
                )
                for wid in ids:
                    db.execute(
                        "INSERT INTO lexeme_pages VALUES(?,?,?,?,1)",
                        (wid, pid, lemma, page),
                    )
        self.run_audit(True)
        with read_database(self.live) as db:
            self.assertEqual(
                {
                    tuple(r)
                    for r in db.execute(
                        "SELECT lexeme_id,page_id FROM lexeme_book_occurrences WHERE page_id>=40"
                    )
                },
                {(32, 40), (34, 41), (35, 42), (35, 43)},
            )
        for quote in (
            "— Хорошо жду.",
            "Хорошо, буду ждать.",
            "— Хорошо. Я буду читать хорошо.",
            "— Хорошо, что ты пришёл.",
        ):
            self.assertFalse(word_usage.context_conflict("хорошо", "ADVB", quote))
        for lemma, text in (
            ("сколько", "Сколько?"),
            ("много", "Они работали, как всегда, много."),
            ("много", "Работы, как всегда, много. Он много читает."),
        ):
            self.assertIsNone(word_usage.quantity_reading(lemma, text))

    def test_existing_restored_proof_can_protect_book_membership(self):
        with write_database(self.live) as db:
            db.executescript("""
              INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES (31,'как его зовут','OTHER','expression');
              INSERT INTO pages VALUES
                (61,1,61,61,'Как его зовут?','fixture'),
                (62,1,62,62,'Как её зовут? Ирина.','fixture');
              INSERT INTO lexeme_pages VALUES(31,62,'Как её зовут?','Как её зовут? Ирина.',1);
              INSERT INTO _rx_book_attestations SELECT 31,61,1,'как его зовут','OTHER',
                'expression','как его зовут',markdown,0,'Как его зовут','expression' FROM pages WHERE id=61;
            """)
        result = dictionary_audit.run(self.live, self.backups, confirmed=True)
        self.assertIn("retained on page ID 61", result["expression_changes"][0])
        with read_database(self.live) as db:
            self.assertEqual(
                {p for w, p, s in dictionary_audit._links(db) if w == 31}, {61}
            )

    def test_replacement_search_sees_a_group_planned_in_the_same_transaction(self):
        with write_database(self.live) as db:
            db.executescript("""
              INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
                (31,'писать диктант','OTHER','expression'),
                (32,'писать диктант','VERB','expression'),
                (33,'написать диктант','VERB','expression');
              INSERT INTO senses(lexeme_id,meaning) VALUES
                (31,'to write a dictation'),(32,'to write a dictation');
              INSERT INTO pages VALUES
                (61,1,61,61,'Напишите диктант.','fixture'),
                (62,1,62,62,'Мы писали диктант.','fixture');
              INSERT INTO lexeme_pages VALUES(32,61,'напишите диктант','Напишите диктант.',1);
            """)
        preview = self.run_audit()
        self.assertEqual(preview["replacement_search"]["32"]["pages"], [62])
        result = self.run_audit(True)
        self.assertEqual(preview["repairs"], result["repairs"])
        self.assertNotIn(32, result["newly_unlinked_ids"])
        self.assertEqual(self.run_audit(True)["repairs"], {})

    def test_plant_gloss_repair_preserves_pending_and_deferred_cards(self):
        import json
        from lexicon_core import reference_review as review

        quote = 'На АЭС «Ванделгос» произошёл пожар.'
        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos) VALUES (31,'ванделгос','NOUN');
                INSERT INTO senses(id,lexeme_id,meaning) VALUES (41,31,'Vandellòs nuclear power plant');
                INSERT INTO examples VALUES (51,41,'АЭС «Вандельос».','Vandellòs NPP.',1);
            """)
            repair.set_origin(db, "senses", 41, "ai", model="earlier", run_id="saved")
            for pid, status in [(31,"pending"), (32,"deferred"), (33,"pending"), (34,"rejected")]:
                db.execute("INSERT INTO pages VALUES(?,1,?,?,?,'fixture')", (pid,pid,pid,quote))
                row = dict(lexeme_id=31,page_id=pid,surface="ванделгос")
                item, _, _, revision = review.source(db, row)
                snapshot = {31: revision, 32: review.editor_snapshot(revision, [quote])}.get(pid,"old")
                db.execute("""INSERT INTO book_reference_review
                    (lexeme_id,page_id,surface,snapshot,passages,status,reason,priority)
                    VALUES (31,?,'ванделгос',?,?,?,'original',1)""", (pid,snapshot,json.dumps([quote]),status))
        plan = self.run_audit()
        self.assertEqual(plan["repairs"]["place_gloss"], 1)
        self.assertEqual(self.run_audit(True)["verified_remaining_repairs"], 0)
        self.assertEqual(self.run_audit(True)["repairs"], {})
        with read_database(self.live) as db:
            sense = repair.rows(db, "SELECT * FROM senses WHERE id=41")[0]
            self.assertEqual(sense["meaning"], "Vandellòs")
            self.assertEqual(repair.origin(db, "senses", sense)["model"], "earlier")
            self.assertEqual(book_refs.name_kinds(db)[31], "geography")
            self.assertEqual(db.execute("SELECT sense_id FROM examples WHERE id=51").fetchone()[0], 41)
            self.assertFalse(db.execute("SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=31").fetchone())
            cards = repair.rows(db, "SELECT * FROM book_reference_review WHERE lexeme_id=31 ORDER BY page_id")
            self.assertEqual([r["status"] for r in cards], ["pending","deferred","pending","rejected"])
            for row in cards[:2]:
                item, _, prior, revision = review.source(db, row)
                self.assertTrue(review.current_card(row, prior, revision))
                self.assertEqual(json.loads(row["passages"]), [quote])
                decision = dict(decision="present",confidence="high",reason="plant",excerpt=quote)
                self.assertEqual(book_refs.check_row(item, decision, "AI")[4], "uncertain")
                from processing import quality
                result = quality.validate(item, dict(decision, decision="keep"), "evidence")
                self.assertEqual(result["decision"], "uncertain")
            self.assertEqual([r["snapshot"] for r in cards[2:]], ["old","old"])

    def test_facility_gloss_review_is_narrow_and_checks_old_imports(self):
        from processing import place_glosses
        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos) VALUES
                    (31,'ванделгос','NOUN'), (32,'пример','NOUN'), (33,'аэс','NOUN');
                INSERT INTO senses(id,lexeme_id,meaning) VALUES
                    (41,31,'Vandellos NPP'), (42,32,'Somewhere nuclear power station'),
                    (43,33,'nuclear power plant');
            """)
            repair.set_origin(db, "senses", 41, "human")
            change = (["id","lexeme_id","meaning"], {42:(42,32,"Somewhere nuclear power station")})
            with self.assertRaisesRegex(ValueError, "facility gloss"):
                occurrence_guard.validate_additions(db, {"senses":change})
            for gloss in ("Vandellòs", "nuclear power plant", "Nuclear power station", "Volga River", "Sheremetyevo Airport"):
                self.assertFalse(place_glosses.facility_gloss(lexical.entries(db)[31], gloss))
        self.assertNotIn("place_gloss", self.run_audit(True)["repairs"])
        self.assertEqual(self.run_audit()["held"]["facility_gloss"], 2)
        mixed = 'На АЭС «Ванделгос». Мы приехали в Ванделгос.'
        self.assertFalse(book_refs.plant_namesake("ванделгос", "Мы приехали в Ванделгос.", mixed))
        self.assertTrue(book_refs.plant_namesake("ванделгос", "АЭС «Ванделгос»", mixed))

    def test_paradigm_quote_requires_same_verb_and_respects_review(self):
        quote = "пожáлуйста, помогí мне решíть задáчу."
        table = "помог(-ла, -ли) Помоги(те)!"
        with write_database(self.live) as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos,human_status) VALUES(31,'помочь','VERB','kept')")
            for pid, text in [(31, table), (32, table), (33, "помог(-ла, -ли) Скажи(те)!")]:
                db.execute("INSERT INTO pages VALUES(?,1,?,?,?,'fixture')", (pid, pid, pid, text + " Пáпа, " + quote))
                db.execute("INSERT INTO lexeme_pages VALUES(31,?,'помог',?,1)", (pid, quote))
            db.execute("INSERT INTO _rx_evidence VALUES(31,32,'помог','abc','human_keep','','human')")
        self.run_audit(True)
        with read_database(self.live) as db:
            self.assertEqual(
                dict(db.execute("SELECT page_id,context FROM lexeme_pages WHERE lexeme_id=31 AND surface='помог'")),
                {31: table, 32: quote, 33: quote},
            )
        self.assertEqual(self.run_audit(True)["repairs"], {})

    def test_single_repetition_instruction_preserves_other_readings(self):
        with write_database(self.live) as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(31,'ещё','PRCL'),(32,'ещё','ADVB')")
            for pid, text in enumerate([
                "Прочитайте эту историю ещё раз и ответьте на вопросы.",
                "Я ещё не видел его.",
                "Прочитайте ещё раз. Ещё один вопрос.",
                "Послушайте ещё раз текст.",
            ], 31):
                db.execute("INSERT INTO pages VALUES(?,1,?,?,?,'fixture')", (pid, pid, pid, text))
                for wid in (31, 32):
                    db.execute("INSERT INTO lexeme_pages VALUES(?,?,'ещё',?,1)", (wid, pid, text))
            db.execute("INSERT INTO _rx_evidence VALUES(31,34,'ещё','abc','human_keep','','human')")
        self.run_audit(True)
        with read_database(self.live) as db:
            claims = {tuple(r) for r in db.execute("SELECT lexeme_id,page_id FROM lexeme_pages WHERE lexeme_id>=31")}
        self.assertEqual(claims, {(wid, pid) for wid in (31, 32) for pid in range(31, 35)} - {(31, 31)})
        self.assertEqual(self.run_audit(True)["repairs"], {})

    def test_comparative_component_cannot_establish_book_membership(self):
        phrase = "лучше поздно, чем никогда"
        self.assertFalse(word_usage.compatible("хорошо", "ADVB", "лучше"))
        self.assertEqual(word_usage.component_lemma(
            "хорошо", "ADVB", "лучше", expression=phrase, position=1
        ), "хорошо")
        self.assertIsNone(word_usage.component_lemma(
            "хорошо", "ADVB", "лучше", expression=phrase, position=2
        ))
        self.assertEqual(word_usage.quantity_reading(
            "сколько", "Сколько?\n| 100 – сто | 800 – восемьсот |"
        ), "NUMR")

    def test_fixed_expression_with_distinct_descriptions_is_reversible(self):
        from processing import expression_identity

        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
                    (31,'друг друга','OTHER','expression'), (32,'друг друга','NPRO','expression');
                INSERT INTO senses(id,lexeme_id,meaning,description) VALUES
                    (41,31,'each other','reciprocal'), (42,32,'each other','mutual action');
            """)
            db.execute("SAVEPOINT extra")
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(32,'another sense')")
            self.assertNotIn(31, expression_identity.proposals(db, lexical.entries(db), set()))
            db.execute("ROLLBACK TO extra")
            db.execute("RELEASE extra")
        self.run_audit(True)
        with read_database(self.live) as db:
            self.assertEqual(lexical.active(db)[31], (32, "duplicate"))
            self.assertEqual(
                dict(db.execute("SELECT id,description FROM senses WHERE id IN (41,42)")),
                {41: "reciprocal", 42: "mutual action"},
            )

    def test_rekey_uses_actual_inflection_in_excerpt_only(self):
        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos) VALUES(31,'помочь','VERB'),(32,'жених','NOUN');
                INSERT INTO pages VALUES
                (31,1,31,31,'помог(-ла, -ли) Помоги(те)! Пáпа, пожáлуйста, помогí мне решíть задáчу.','fixture'),
                (32,1,32,32,'Э́то тебé жени́х подари́л? — Нет, в подáрок от своегó женихá.','fixture'),
                (33,1,33,33,'Жених здесь. Вот подарок от жениха сестре жениха.','fixture'),
                (34,1,34,34,'Помог вчера. Пожалуйста, помоги мне!','fixture');
                INSERT INTO lexeme_pages VALUES
                 (31,31,'помог','пожáлуйста, помогí мне решíть задáчу.',1),
                 (32,32,'жених','в подáрок от своегó женихá.',1),
                 (32,33,'жених','Вот подарок от жениха сестре жениха.',1),
                 (31,34,'помог','Пожалуйста, помоги мне!',1);
                INSERT INTO _rx_evidence VALUES(31,34,'помог','abc','human_keep','','human');
            """)
        result = self.run_audit(True)
        self.assertEqual(result["repairs"].get("correct_surface"), 2)
        self.assertEqual(self.run_audit(True)["repairs"], {})
        with read_database(self.live) as db:
            self.assertEqual(
                {
                    tuple(r)
                    for r in db.execute(
                        "SELECT page_id,surface FROM lexeme_pages WHERE lexeme_id>=31"
                    )
                },
                {(31, "помоги"), (32, "жениха"), (33, "жених"), (34, "помог")},
            )
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM _rx_recovery WHERE reason='surface_missing_from_excerpt'"
                ).fetchone()[0],
                2,
            )

    def test_particle_grammar_can_add_an_independent_witness(self):
        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos) VALUES (31,'хорошо','PRCL');
                INSERT INTO pages VALUES(31,1,31,31,'— В субботу в 2 часа. — Хорошо, я согласна.','fixture');
                INSERT INTO lexeme_pages SELECT 10,31,'хорошо',markdown,1 FROM pages WHERE id=31;
            """)
        self.run_audit(True)
        with read_database(self.live) as db:
            self.assertEqual(
                {w for w, p, s in dictionary_audit._links(db) if p == 31}, {31}
            )

    def prepare_finish(self):
        from processing import dictionary_finish

        self.model = "openai/test-astra"
        self.work = self.root / "finish"
        with write_database(self.live) as db:
            db.executescript("""
              INSERT INTO lexemes(id,lemma,pos) VALUES (71,'ли','PRCL'),(72,'ли','CONJ'),
                (73,'пора','PRED'),(74,'пора','NOUN');
              INSERT INTO senses(lexeme_id,meaning) VALUES(71,'question particle'),(74,'season');
              INSERT INTO pages VALUES (71,1,71,71,'Он спросил, дома ли она.','fixture'),(72,1,72,72,'Нам пора идти.','fixture');
              INSERT INTO lexeme_pages SELECT 71,71,'ли',markdown,1 FROM pages WHERE id=71;
              INSERT INTO lexeme_pages SELECT 72,71,'ли',markdown,1 FROM pages WHERE id=71;
              INSERT INTO lexeme_pages SELECT 73,72,'пора',markdown,1 FROM pages WHERE id=72;
            """)
        dictionary_finish.prepare(self.live, self.backups)

    def review_provider(self, prompt, *args):
        import json

        case = json.loads(prompt.splitlines()[-1])
        if case["kind"] == "duplicate":
            return dict(
                choice=case["options"][0],
                confidence="high",
                reason="Equivalent explanations of the same verbal expression.",
            )
        if case["options"] == [71, 72]:
            return dict(
                choice=72,
                confidence="high",
                reason="Indirect question.",
                passage=0,
                quote="дома ли она.",
                meaning="whether",
            )
        if case["options"] == [73]:
            return dict(
                choice=73,
                confidence="high",
                reason="Impersonal predicate.",
                passage=0,
                quote="Нам пора идти.",
                meaning="it is time",
            )
        return dict(choice=0, reason="Ambiguous.")

    def test_finish_reuses_checks_and_separates_uncertain_readings(self):
        from processing import dictionary_finish as finish, dictionary_review as review

        self.expression_twins()
        with write_database(self.live) as db:
            db.execute("UPDATE senses SET description=id WHERE id IN (42,43)")
        self.prepare_finish()
        result = review.run(self.live, self.work, self.model, 2, self.review_provider)
        self.assertEqual(result["by_kind"], dict(owner=2, definition=1, duplicate=1))
        # An older server only has model-specific files and no reviewer index.
        (self.work / "reviewers.json").unlink()
        old = {p: p.read_bytes() for p in (self.work / "checks").glob("*.json")}
        other = "openrouter/another/large:free"
        self.assertEqual(
            review.run(self.live, self.work, other, 1, self.fail)["new_checks"], 0
        )
        self.assertEqual({p: p.read_bytes() for p in old}, old)
        report = finish.finish(self.live, self.backups, self.work, other)
        self.assertEqual(report["remaining_automatic_repairs"], 0)
        self.assertEqual(
            report["applied"], dict(add_gloss=2, retire_reference=2, group_expression=1)
        )
        self.assertTrue(Path(report["backup"]).is_file())
        self.assertTrue((self.work / "latest.json").is_file())
        with read_database(self.live) as db:
            self.assertEqual(
                {w for w, p, s in dictionary_audit._links(db) if p == 71 and s == "ли"},
                {72},
            )
            self.assertIn(
                (71, 71, "ли"), dictionary_audit.book_attribution.closed_forms(db)
            )
            self.assertEqual(lexical.active(db)[34], (35, "duplicate"))
            self.assertEqual(
                {
                    w
                    for w, p, s in dictionary_audit._links(db)
                    if p == 32 and s == "представлял себе"
                },
                {35},
            )
            self.assertEqual(
                db.execute(
                    "SELECT origin FROM content_origins WHERE model=? LIMIT 1",
                    (self.model,),
                ).fetchone()[0],
                "ai",
            )
        self.assertEqual(
            review.run(self.live, self.work, self.model, 1, self.fail)["new_checks"], 0
        )
        self.assertEqual(
            finish.finish(self.live, self.backups, self.work, self.model)["applied"], {}
        )

    def test_finish_stale_or_invalid_proof_does_not_retire_anything(self):
        from processing import dictionary_finish as finish, dictionary_review as review

        self.prepare_finish()
        review.run(self.live, self.work, self.model, 1, self.review_provider)
        with write_database(self.live) as db:
            db.execute(
                "UPDATE pages SET markdown=markdown || ' Другой урок.' WHERE id=71"
            )
        with self.assertRaisesRegex(RuntimeError, "changed"):
            finish.finish(self.live, self.backups, self.work, self.model)

        def invalid(*args):
            return dict(
                choice=72,
                confidence="high",
                passage=0,
                quote="invented phrase",
                reason="test",
                meaning="whether",
            )

        self.assertEqual(
            review.run(self.live, self.work, self.model, 1, invalid)["new_checks"], 1
        )
        report = finish.finish(self.live, self.backups, self.work, self.model)
        self.assertNotIn("retire_reference", report["applied"])
        with read_database(self.live) as db:
            self.assertEqual(
                {w for w, p, s in dictionary_audit._links(db) if p == 71}, {71, 72}
            )

    def test_finish_resumes_after_interruption_without_repeating_completed_checks(self):
        from processing import dictionary_review as review

        self.prepare_finish()
        seen = []

        def interrupted(prompt, *args):
            seen.append(prompt)
            if len(seen) == 2:
                raise RuntimeError("worker stopped")
            return self.review_provider(prompt, *args)

        with self.assertRaisesRegex(RuntimeError, "worker stopped"):
            review.run(self.live, self.work, self.model, 1, interrupted)
        with read_database(self.live) as db:
            self.assertEqual(
                {w for w, p, s in dictionary_audit._links(db) if p == 71}, {71, 72}
            )

        def resume(prompt, *args):
            self.assertNotEqual(prompt, seen[0])
            return self.review_provider(prompt, *args)

        result = review.run(self.live, self.work, self.model, 1, resume)
        self.assertEqual((result["reused"], result["new_checks"]), (1, 2))

    def test_finish_recovers_only_newly_lost_reading_from_independent_page(self):
        from processing import dictionary_finish as finish, dictionary_review as review
        import json

        self.prepare_finish()
        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO pages VALUES(73,1,73,73,'Здесь ли он живёт?','fixture'),
                  (74,1,74,74,'Он спросил, есть ли билет.','fixture');
                INSERT INTO lexeme_pages SELECT 72,74,'ли',markdown,1 FROM pages WHERE id=74;
            """)
        book = self.root / "future"
        review.run(self.live, self.work, self.model, 1, self.review_provider)
        result = finish.finish(
            self.live, self.backups, self.work, self.model, recovery_root=book
        )
        self.assertIn(71, result["newly_unlinked"])
        self.assertTrue(result["follow_up"])

        def recover(apply, provider):
            return finish.recover(
                self.live,
                self.backups,
                book,
                apply=apply,
                model=self.model,
                provider=provider,
            )

        def replacement(prompt, *args):
            case = json.loads(prompt.split("INPUT:\n")[-1])
            self.assertEqual(case["id"], 71)
            self.assertEqual([p["page_id"] for p in case["passages"]], [73])
            return dict(
                case=case["case"],
                decision="ordinary",
                confidence="high",
                passage=0,
                quote=case["passages"][0]["raw"],
                meaning="question particle",
                reason="Question particle in a direct question.",
                exclusive=False,
            )

        self.assertEqual(recover(False, replacement)["new_checks"], 1)
        self.assertEqual(recover(False, self.fail)["new_checks"], 0)
        self.assertEqual(recover(True, self.fail)["applied_pairs"], 1)
        self.assertIsNone(recover(True, self.fail))
        with read_database(self.live) as db:
            self.assertEqual(
                {p for w, p, s in dictionary_audit._links(db) if w == 71}, {73}
            )
        self.assertTrue((book / "dictionary-recovery" / "latest.json").exists())
