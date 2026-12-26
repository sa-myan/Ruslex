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
            ("принимать решение", "принимаются решения", None),
        ]:
            with self.subTest(surface=surface):
                self.assertFalse(word_usage.compatible(lemma, "VERB", surface))
                self.assertEqual(expression_owner(lemma, surface), owner)
        self.assertFalse(word_usage.compatible("если бы", "OTHER", "бы если"))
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
            clipped = dict(answer,excerpt="много + ступеней")
            self.assertEqual(book_refs.check_row(item, clipped, "model")[4], "uncertain")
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
