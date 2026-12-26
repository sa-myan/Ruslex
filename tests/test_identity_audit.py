import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from importlib.util import find_spec

from lexicon_core import book_refs, repair, russian_text
from processing import forms, identity_audit as audit, ocr, paradigms
from processing.storage import write_database

MODEL = "openai/fixture-astra"


def answer(prompt, *args):
    data = json.loads(prompt.split("INPUT:\n")[-1])
    assert "private" not in prompt and "actor" not in data
    kind = {
        "зенит": "organization",
        "ярославль": "geography",
        "анна": "person",
        "москва": "geography",
    }.get(data["lemma"], "ordinary")
    if data["rejection_check"]:
        kind = "reconsider"
    return {
        "case": data["case"],
        "decision": kind,
        "confidence": "high",
        "reason": "Attested in context",
        "exclusive": True,
        "passage": 0,
        "quote": data["passages"][0]["raw"],
        "meaning": "Yaroslavl" if data["lemma"] == "ярославль" else "Moscow",
    }


@unittest.skipUnless(find_spec("pymorphy3"), "Russian morphology dependencies required")
class IdentityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "live.db"
        with sqlite3.connect(self.path) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            db.executescript(paradigms.SCHEMA)
            repair.migrate(db)
            db.executescript("""
            INSERT INTO books VALUES(1,'A','');
            INSERT INTO pages VALUES(1,1,1,255,'В магазине «Зенит» продают фотоаппараты.','test'),
            (2,1,2,192,'В Ярослáвле создали театр.','test'),
            (3,1,3,15,'Анна едет в Москву.','test');
            INSERT INTO lexemes(id,lemma,pos) VALUES(1,'зенит','NOUN'),(2,'ярославль','NOUN'),(3,'анна','NOUN');
            INSERT INTO lexeme_book_refs VALUES(1,1,'зенит','import'),(2,2,'ярославле','import'),(3,3,'анна','import');
            INSERT INTO reviews(id,book_id,surface,status,model,reason) VALUES
            (7,1,'москву','excluded','fixture','old'||char(10)||'Manual exclude: private'),
            (8,1,'анна','excluded','manual','private');
            """)

    def task(self, action="plan", **kw):
        if action == "run":
            kw.setdefault("model", MODEL)
            kw.setdefault("provider", answer)
        return audit.execute(
            self.path, self.root / "gaps_v1", self.root / "backups", action=action, **kw
        )

    def test_gap_reuses_previous_identities_and_reports_first_links_separately(self):
        self.task("run")
        before = self.path.read_bytes()
        self.assertEqual(self.task("run", scope="gaps", provider=None)["new_checks"], 0)
        plan = self.task(scope="gaps")
        self.assertEqual(plan["reused"], {"identity": 2})
        self.assertEqual(plan["set_aside_ready"], {"organization": 1, "person": 1})
        self.assertEqual(plan["first_links_ready"], 1)
        self.assertEqual(before, self.path.read_bytes())
        report = self.task("apply", scope="gaps", confirmed=True)
        self.assertEqual(report["filter_after"], 0)
        self.assertTrue(Path(report["backup"]).exists())
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute(
                    "SELECT lexeme_id,page_id FROM lexeme_book_occurrences"
                ).fetchall(),
                [(2, 2)],
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM senses").fetchone()[0], 0)
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexemes").fetchone()[0], 3
            )
        self.assertEqual(
            self.task("apply", scope="gaps", confirmed=True)["live_mutation"], "none"
        )

    def test_gap_only_ambiguous_remainder_and_resume(self):
        with write_database(self.path) as db:
            db.executescript("""
                INSERT INTO pages VALUES (4,1,4,4,'В Индии много рек. Мне нравится сатира на чиновников.','test');
                INSERT INTO lexemes(id,lemma,pos) VALUES
                    (4,'индия','NOUN'),(5,'сатира','NOUN'),(6,'волшебство','NOUN'),
                    (7,'река','NOUN');
                INSERT INTO lexeme_names VALUES(4,'индия','NOUN','word','geography','fixture','old');
                INSERT INTO lexeme_book_refs VALUES(4,4,'индии','import'),(5,4,'сатира','import'),(6,4,'волшебство','derived');
                INSERT INTO lexeme_book_prior VALUES(5,4,'сатира','fp','remove','Only a list.','manual',1);
            """)
        options = dict(
            scope="gaps", selected=["entry-4", "entry-5", "entry-6", "entry-7"]
        )
        plan = self.task(details=True, **options)
        self.assertEqual(plan["pending"], ["сатира"])
        self.assertEqual(plan["first_links_ready"], 1)
        self.assertEqual(plan["held"], {"no_hit": 1})
        self.assertEqual(plan["outside_review"], 1)

        def classify(prompt, *args):
            d = json.loads(prompt.split("INPUT:\n")[-1])
            self.assertTrue(d["gap_review"])
            self.assertEqual(d["lemma"], "сатира")
            return dict(
                answer(prompt, *args),
                meaning="satire",
                quote="Мне нравится сатира на чиновников.",
            )

        self.assertEqual(
            self.task("run", provider=classify, **options)["new_checks"], 1
        )
        self.assertEqual(self.task("run", provider=None, **options)["new_checks"], 0)
        result = self.task("apply", confirmed=True, **options)
        self.assertEqual(result["applied_pairs"], 2)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT blocks FROM lexeme_book_prior").fetchone()[0], 1
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 0
            )
            self.assertEqual(
                set(
                    db.execute("SELECT lexeme_id,surface FROM lexeme_book_occurrences")
                ),
                {(4, "индии"), (5, "сатира")},
            )

    def test_gap_rejects_title_as_ordinary_and_ignores_closed_passages(self):
        with write_database(self.path) as db:
            db.execute(
                """INSERT INTO lexeme_book_checks VALUES
                (3,3,'анна','old','uncertain','анна','NOUN','word','[]','','','held','old')"""
            )

        def mistaken(prompt, *args):
            return dict(answer(prompt, *args), decision="ordinary", meaning="zenith")

        self.assertEqual(
            self.task("run", scope="gaps", provider=mistaken)["new_checks"], 1
        )
        result = self.task(scope="gaps")
        self.assertEqual(
            result["held"],
            {"witness_or_identity_conflict": 1, "already_decided_or_no_context": 1},
        )
        self.assertEqual(result["references_ready"], 1)
        with write_database(self.path) as db:
            db.execute(
                "UPDATE pages SET markdown='В магазине «Зенит» продают книги.' WHERE id=1"
            )
        self.assertEqual(self.task(scope="gaps")["remaining_ai_entries"], 1)

    def test_inconclusive_identity_is_not_a_completed_membership_check(self):
        def inconclusive(prompt, *args):
            return dict(answer(prompt, *args), decision="uncertain", reason="Mixed names")

        only = {"selected": ["entry-3"]}
        self.task("run", provider=inconclusive, **only)
        options = dict(only, scope="gaps")
        plan = self.task(**options)
        self.assertEqual(plan["prior_reviews_needing_membership"], {"uncertain": 1})
        self.assertEqual(plan["new_editor_cards"], 0)

        def classify(prompt, *args):
            d = json.loads(prompt.split("INPUT:\n")[-1])
            self.assertEqual(d["previous_identity"]["reason"], "Mixed names")
            self.assertTrue(d["gap_review"])
            return answer(prompt, *args)

        self.assertEqual(self.task("run", provider=classify, **options)["new_checks"], 1)
        self.assertEqual(self.task("run", provider=None, **options)["new_checks"], 0)
        self.assertEqual(self.task(**options)["set_aside_ready"], {"person": 1})
        self.assertEqual(self.task("run", provider=None, **only)["new_checks"], 0)

    def test_ambiguous_first_link_can_be_decided_in_the_app(self):
        from lexicon_core import reference_review as review
        from processing import morphology_references

        with write_database(self.path) as db:
            db.executescript("""
                INSERT INTO pages VALUES(4,1,4,4,'На столе лежит том стихов.','test');
                INSERT INTO lexemes(id,lemma,pos) VALUES(4,'том','NOUN');
                INSERT INTO lexeme_book_refs VALUES(4,4,'том','import');
                INSERT INTO lexeme_book_prior VALUES(4,4,'том','old','remove','Possibly a name.','manual',1);
            """)

        def abstain(prompt, *args):
            return dict(answer(prompt, *args), decision="uncertain", reason="Which reading?")

        opts = dict(scope="gaps", selected=["entry-4"])
        self.task("run", provider=abstain, **opts)
        plan = self.task(details=True, **opts)
        self.assertEqual(plan["editor_entries"], [4])
        self.assertEqual(plan["unresolved"]["entry-4"]["explanation"], "Which reading?")
        applied = self.task("apply", confirmed=True, **opts)
        self.assertEqual(applied["new_editor_cards"], 1)
        self.assertEqual(applied["filter_after"], applied["filter_before"])
        self.assertEqual(self.task("apply", confirmed=True, **opts)["live_mutation"], "none")
        self.assertEqual(self.task("run", provider=None, **opts)["new_checks"], 0)
        morphology_references.reconcile(
            self.path, self.root / "backups", confirmed=True, entry_ids=[4]
        )
        with write_database(self.path) as db:
            item = review.next_item(db, "pending", 0)
            self.assertFalse(item["stale"])
            self.assertEqual(item["prior"], ["Possibly a name."])
            self.assertEqual(item["passages"], ["На столе лежит том стихов."])
            self.assertEqual(db.execute("SELECT blocks FROM lexeme_book_prior").fetchone()[0], 1)
            payload = dict(action="approve", snapshot=item["snapshot"], status="pending", passage=0)
            db.execute("UPDATE pages SET markdown='Изменено.' WHERE id=4")
            with self.assertRaises(ValueError):
                review.decide(db, item["id"], payload, "editor")
            db.execute("UPDATE pages SET markdown='На столе лежит том стихов.' WHERE id=4")
            review.decide(db, item["id"], payload, "editor")
            self.assertEqual(review.counts(db), {})
            self.assertEqual(db.execute("SELECT blocks FROM lexeme_book_prior").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM lexeme_pages").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT lexeme_id FROM lexeme_book_occurrences").fetchone()[0], 4)

    def test_uncertain_membership_goes_to_editor_without_a_second_worker_call(self):
        from lexicon_core import reference_review as review

        with write_database(self.path) as db:
            db.executescript("""
                INSERT INTO lexeme_book_checks VALUES
                (3,3,'анна','old','uncertain','анна','NOUN','word','[]','','','held','old'),
                (1,1,'зенит','old','rejected','зенит','NOUN','word','[]','','','held','old');
            """)
        opts = dict(scope="gaps", selected=["entry-1", "entry-3"])
        self.assertEqual(self.task("run", provider=None, **opts)["new_checks"], 0)
        self.assertEqual(self.task("apply", confirmed=True, **opts)["new_editor_cards"], 1)
        with write_database(self.path) as db:
            item = review.next_item(db, "pending", 0)
            self.assertEqual(item["lexeme_id"], 3)
            payload = dict(action="reject", snapshot=item["snapshot"], status="pending")
            review.decide(db, item["id"], payload, "editor")
        self.assertEqual(self.task(**opts)["new_editor_cards"], 0)

    def test_import_gap_review_never_reopens_old_workspaces(self):
        from unittest.mock import patch
        from processing import book_finish

        root = self.root / "gaps_v1"
        root.mkdir()
        receipt = root / book_finish.REFERENCES
        with patch("processing.book_stress._context", return_value={"book": "A"}):
            data = dict(book="A", completed=True)
            receipt.write_text(json.dumps(data))
            self.assertEqual(
                self.task("run", scope="imported-gaps", provider=None)["new_checks"], 0
            )
            receipt.write_text(json.dumps(dict(data, gap_ids=[3])))
            self.assertEqual(self.task("run", scope="imported-gaps")["new_checks"], 1)
            result = self.task("apply", scope="imported-gaps", confirmed=True)
            self.assertEqual(result["applied_labels"], 1)
            self.assertEqual(result["filter_after"], 2)
            self.assertEqual(
                self.task("run", scope="imported-gaps", provider=None)["new_checks"], 0
            )

    def test_resume_with_another_model_keeps_prior_identity_sources(self):
        self.assertEqual(self.task("run", selected=["entry-2"])["new_checks"], 1)
        other = "other/catalog/flash"
        self.assertEqual(self.task("run", model=other)["new_checks"], 2)
        self.assertEqual(self.task("run", model=MODEL, provider=self.fail)["new_checks"], 0)
        self.assertEqual(self.task("run", scope="gaps", model=other, provider=self.fail)["new_checks"], 0)
        self.task("apply", selected=["entry-1","entry-2"],confirmed=True)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(dict(db.execute("SELECT lexeme_id,model FROM lexeme_names")), {1:other,2:MODEL})
            self.assertEqual(db.execute("SELECT model FROM lexeme_book_checks WHERE lexeme_id=2").fetchone()[0],MODEL)

    def test_place_and_organization(self):
        before = self.path.read_bytes()
        self.assertEqual(self.task("run", scope="geography")["new_checks"], 1)
        self.assertEqual(self.task("run", workers=2)["new_checks"], 2)
        self.assertEqual(self.task("run", provider=None)["new_checks"], 0)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(self.task()["ready"], 2)
        with self.assertRaises(ValueError):
            self.task("apply", confirmed=True)
        result = self.task("apply", selected=["entry-1", "entry-2"], confirmed=True)
        self.assertTrue(Path(result["backup"]).exists())
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute(
                    "SELECT lexeme_id,kind FROM lexeme_names ORDER BY 1"
                ).fetchall(),
                [(1, "organization"), (2, "geography")],
            )
            self.assertEqual(
                db.execute("SELECT lexeme_id,meaning FROM senses").fetchall(),
                [(2, "Yaroslavl")],
            )
            self.assertEqual(
                db.execute(
                    "SELECT lexeme_id,page_id FROM lexeme_book_occurrences"
                ).fetchall(),
                [(2, 2)],
            )
        self.task("clear", selected=["entry-1"], confirmed=True)
        self.assertEqual(self.task()["remaining"], 0)

    def test_usage_reuses_review_without_editing_curated_geography(self):
        with write_database(self.path) as db:
            db.execute(
                "UPDATE lexemes SET notes='private',human_status='kept' WHERE id=2"
            )
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(2,'Yaroslavl')")
        self.task("run")
        preview = self.task(scope="usage", details=True)
        self.assertEqual(preview["reused_identity_checks"], 3)
        self.assertEqual(preview["remaining_ai_entries"], 0)
        self.assertEqual(preview["ready"], 3, preview)
        result = self.task("apply", scope="usage", confirmed=True)
        self.assertEqual(result["applied"], 3)
        self.assertEqual(self.task(scope="usage")["ready"], 0)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                book_refs.name_kinds(db),
                {1: "organization", 2: "geography", 3: "person"},
            )
            self.assertEqual(book_refs.set_aside(db), {1, 3})
            self.assertEqual(
                db.execute("SELECT notes FROM lexemes WHERE id=2").fetchone()[0],
                "private",
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_book_occurrences").fetchone()[
                    0
                ],
                0,
            )
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(1,'zenith')")
            self.assertEqual(book_refs.set_aside(db), {3})
        self.task("clear", scope="usage", selected=["entry-3"], confirmed=True)
        self.assertEqual(self.task(scope="usage")["outcomes"]["manually_cleared"], 1)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(book_refs.set_aside(db), set())

    def test_old_geography_without_a_gloss_only_rechecks_the_missing_link(self):
        with write_database(self.path) as db:
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(2,'Yaroslavl')")

        def no_gloss(prompt, *args):
            result = answer(prompt)
            result.pop("meaning")
            return result

        self.task("run", provider=no_gloss)
        self.assertEqual(self.task("run", scope="usage")["new_checks"], 1)
        self.assertEqual(
            self.task("run", scope="usage", provider=None)["new_checks"], 0
        )
        self.assertEqual(self.task(scope="usage")["outcomes"]["geography"], 1)

    def test_title_only_is_reversible_and_other_uses_are_protected(self):
        with write_database(self.path) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos) VALUES(4,'огонёк','NOUN'),(5,'марс','NOUN');
                INSERT INTO pages VALUES(4,1,4,4,'Читаю журнал «Огонёк».','test'),
                    (5,1,5,5,'Виден Марс.','test');
                INSERT INTO senses(lexeme_id,meaning) VALUES(4,'light');
                UPDATE lexemes SET human_status='kept' WHERE id=3;
            """)

        def classify(prompt, *args):
            r = answer(prompt)
            self.assertNotEqual(r["case"], "entry-5")
            if r["case"] == "entry-4":
                r["decision"] = "title"
            if r["case"] == "entry-1":
                r["exclusive"] = False
            return r

        self.task("run", scope="usage", provider=classify)
        report = self.task("apply", scope="usage", confirmed=True)
        self.assertEqual(report["outcomes"]["mixed_or_sampled"], 1)
        self.assertEqual(report["outcomes"]["curated"], 1)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(book_refs.set_aside(db), {4})
            db.execute("INSERT INTO lexeme_pages VALUES(4,2,'огонёк','new',1)")
            self.assertEqual(book_refs.set_aside(db), set())

    def test_manual_is_read_only(self):
        with write_database(self.path) as db:
            repair.remove(
                db,
                "lexemes",
                "id=?",
                (1,),
                actor="private",
                reason="private",
                identity={"id": 1, "lemma": "зенит", "pos": "NOUN"},
            )
            db.execute(
                "INSERT INTO book_reference_review(lexeme_id,page_id,surface,snapshot,passages,reason,priority,status) VALUES(2,2,'ярославле','old','[]','private',1,'rejected')"
            )
        before = self.path.read_bytes()
        self.assertEqual(self.task("run", scope="rejects")["new_checks"], 4)
        report = self.task(scope="rejects")
        self.assertEqual(report["by_decision"], {"reconsider": 4})
        self.assertEqual(report["ready"], 0)
        self.assertNotIn("private", str(report))
        with self.assertRaises(ValueError):
            self.task("apply", scope="rejects", confirmed=True, selected=["ocr-7"])
        self.assertEqual(before, self.path.read_bytes())

    def test_invalid_quote_stale_and_protected(self):
        def bad(*args):
            return {
                **answer(*args),
                "quote": "В Ярославле совершенно другое предложение.",
            }

        self.task("run", provider=bad, selected=["entry-2"])
        self.assertEqual(
            self.task(selected=["entry-2"])["by_decision"], {"uncertain": 1}
        )
        self.assertEqual(self.task(selected=["entry-2"])["ready"], 0)
        self.task("run")
        with write_database(self.path) as db:
            db.execute("UPDATE pages SET markdown=markdown||'!' WHERE id=2")
            db.execute("UPDATE lexemes SET notes='private' WHERE id=1")
        self.assertEqual(self.task()["remaining"], 2)
        with self.assertRaises(ValueError):
            self.task("apply", confirmed=True, selected=["entry-2"])
        self.task("run")
        self.assertEqual(self.task(selected=["entry-1"])["ready"], 0)

    def test_separate_ai_exclusion_and_preserve_history(self):
        with write_database(self.path) as db:
            db.execute("UPDATE reviews SET reason='excluded by prior AI' WHERE id=7")
        self.task("run", selected=["place-7"])
        self.task("apply", selected=["place-7"], confirmed=True)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT status FROM reviews WHERE id=7").fetchone()[0],
                "excluded",
            )
            self.assertEqual(
                db.execute("SELECT lemma FROM lexeme_names").fetchone()[0], "москва"
            )

    def test_new_import(self):
        morph = russian_text.analyzer()
        self.assertIn("деньги", [r["lemma"] for r in ocr.parse_forms("денег", morph)])
        with write_database(self.path) as db:
            db.execute(
                "INSERT INTO reviews(id,book_id,surface,analyses_json) VALUES(9,1,'москва',?)",
                (json.dumps(ocr.parse_forms("москва", morph)),),
            )
            batch = forms.review_batch(db, "A")
            forms.apply_decisions(
                db,
                batch,
                {
                    "results": [
                        {
                            "id": 9,
                            "decision": "admit",
                            "confidence": "high",
                            "entries": [
                                {"lemma": "москва", "pos": "NOUN", "usage": "geography"}
                            ],
                        }
                    ]
                },
                MODEL,
            )
            self.assertEqual(
                db.execute("SELECT kind FROM lexeme_names").fetchone()[0], "geography"
            )

    def test_labels_token_excludes_meanings_and_new_admissions(self):
        with write_database(self.path) as db:
            db.execute("DELETE FROM reviews WHERE id=8")
        self.task("run")
        plan = self.task()
        self.assertEqual(plan["labels_only"], 2)
        self.assertEqual(plan["ready"], 3)
        with self.assertRaises(ValueError):
            self.task("apply", labels_token="no", confirmed=True)
        self.task("apply", labels_token=plan["labels_token"], confirmed=True)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM senses").fetchone()[0], 0)
            self.assertEqual(audit.book_refs.set_aside(db), {1, 3})
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(1,'zenith')")
            self.assertEqual(audit.book_refs.set_aside(db), {3})
        with self.assertRaises(ValueError):
            self.task("apply", labels_token=plan["labels_token"], confirmed=True)

    def test_manual_undo_sense_cannot_be_recreated(self):
        with write_database(self.path) as db:
            db.execute(
                "INSERT INTO senses(id,lexeme_id,meaning) VALUES(17,2,'Yaroslavl')"
            )
            repair.remove(
                db, "senses", "id=?", (17,), actor="private", reason="private"
            )
        self.task("run", scope="geography")
        self.assertEqual(self.task(scope="geography")["ready"], 0)
        self.assertEqual(self.task("run", scope="rejects")["new_checks"], 3)

    def test_alternative_does_not_move_the_original(self):
        with write_database(self.path) as db:
            db.executescript("""
            INSERT INTO lexemes(id,lemma,pos) VALUES(4,'деньга','NOUN'),(5,'деньги','NOUN');
            INSERT INTO senses(lexeme_id,meaning) VALUES(5,'money');
            INSERT INTO pages VALUES(4,1,4,166,'Деньги можно поменять в банке.','test');
            INSERT INTO lexeme_book_refs VALUES(4,4,'деньги','import');
            """)

        def provider(*args):
            return {**answer(*args), "decision": "wrong_lemma", "target_id": 5}

        self.task("run", selected=["entry-4"], provider=provider)
        self.task("apply", selected=["entry-4"], confirmed=True)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT lexeme_id FROM lexeme_book_occurrences").fetchall(),
                [(5,)],
            )
            self.assertEqual(
                db.execute("SELECT lemma FROM lexemes WHERE id=4").fetchone()[0],
                "деньга",
            )

    def test_v6_upgrade_is_additive(self):
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TABLE lexeme_names")
            db.execute("DELETE FROM _rx_versions WHERE version>=7")
            db.commit()
            before = list(db.execute("SELECT * FROM reviews"))
            self.assertTrue(repair.migrate(db)["changed"])
            self.assertFalse(repair.migrate(db)["changed"])
            self.assertEqual(before, list(db.execute("SELECT * FROM reviews")))

    def cleanup(self, action="plan", **kw):
        from processing import identity_cleanup

        directory = self.root / "gaps_v1"
        directory.mkdir(exist_ok=True)
        return identity_cleanup.execute(
            self.path, directory, self.root / "backups", action=action, **kw
        )

    def test_cleanup_saved_and_stale(self):
        self.task("run")
        before = self.path.read_bytes()
        plan = self.cleanup()
        self.assertEqual(plan["actions"], {"organization_review": 1, "geography": 1})
        self.assertEqual(before, self.path.read_bytes())
        with write_database(self.path) as db:
            db.execute("UPDATE pages SET markdown=markdown||'!' WHERE id=2")
        with self.assertRaises(ValueError):
            self.cleanup("apply", token=plan["automatic_token"], confirmed=True)
        plan = self.cleanup()
        self.assertEqual(plan["held"]["stale_identity"], 1)
        result = self.cleanup("apply", confirmed=True, token=plan["automatic_token"])
        self.assertTrue(Path(result["backup"]).exists())
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT human_status FROM lexemes WHERE id=1").fetchone()[0],
                "followup",
            )
            self.assertFalse(db.execute("SELECT 1 FROM lexeme_names").fetchall())
        self.assertFalse(self.cleanup()["automatic_token"])

    def test_manual_needs_selection_and_quarantine(self):
        with write_database(self.path) as db:
            db.execute("INSERT INTO lexeme_pages VALUES(2,2,'ярославле','old',1)")
            repair.remove(
                db,
                "lexemes",
                "id=?",
                (2,),
                actor="editor",
                reason="private",
                identity={"id": 2, "lemma": "ярославль", "pos": "NOUN"},
            )
        self.task("run", scope="rejects")
        plan = self.cleanup()
        self.assertEqual(len(plan["explicit_only"]), 1)
        self.assertIsNone(plan["automatic_token"])
        with self.assertRaises(ValueError):
            self.cleanup("apply", confirmed=True)
        case = plan["explicit_only"][0].split()[0]
        before = self.path.read_bytes()
        preview = self.cleanup(selected=[case])["proposals"][0]
        self.assertEqual(
            preview["original"],
            {
                "original_id": 2,
                "pos": "NOUN",
                "entry_type": "word",
                "meanings": [],
                "has_notes": False,
                "human_status": "unreviewed",
                "conflicting_ids": [],
            },
        )
        self.assertIn("Ярослáвле", preview["quote"])
        self.assertEqual(before, self.path.read_bytes())
        self.cleanup("apply", confirmed=True, selected=[case])
        with sqlite3.connect(self.path) as db:
            self.assertTrue(db.execute("SELECT 1 FROM lexemes WHERE id=2").fetchone())
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=2"
                ).fetchone()
            )
            self.assertFalse(
                db.execute(
                    "SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=2"
                ).fetchone()
            )
            self.assertIn(
                "old",
                db.execute(
                    "SELECT snapshot FROM _rx_recovery WHERE status='restored'"
                ).fetchone()[0],
            )
        with self.assertRaises(ValueError):
            self.cleanup("apply", confirmed=True, selected=[case])

    def _restored_place(
        self, lemma="ярославль", text="В Ярослáвле создали театр.", gloss="Yaroslavl"
    ):
        with write_database(self.path) as db:
            db.execute("UPDATE lexemes SET lemma=? WHERE id=2", (lemma,))
            db.execute("UPDATE pages SET markdown=? WHERE id=2", (text,))
            db.execute(
                "UPDATE lexeme_book_refs SET surface=? WHERE lexeme_id=2", (lemma,)
            )
            repair.remove(
                db,
                "lexemes",
                "id=?",
                (2,),
                actor="editor",
                reason="private",
                identity={"id": 2, "lemma": lemma, "pos": "NOUN"},
            )
        self.task("run", scope="rejects")
        case = self.cleanup()["explicit_only"][0].split()[0]
        self.cleanup("apply", confirmed=True, selected=[case])
        return [f"{case[5:]}:{lemma}:{gloss}"]

    def test_reviewed_place_reuses_only_one_quote_and_protects_other_books(self):
        args = self._restored_place("нева", "Город на Неве́.", "Neva River")
        with write_database(self.path) as db:
            db.executescript("""
            INSERT INTO books VALUES(2,'B','');
            INSERT INTO pages VALUES(4,2,1,1,'Статья в журнале «Нева».','test');
            """)
        before = self.path.read_bytes()
        plan = self.cleanup(restored_places=args)
        self.assertEqual(plan["actions"], {"restored_place": 1}, plan)
        self.assertEqual(plan["ai_calls"], 0)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertIn("на Неве́", plan["proposals"][0]["quote"])
        self.assertNotIn("automatic_token", plan)
        with self.assertRaises(ValueError):
            self.cleanup("apply", restored_places=args, confirmed=True)
        with self.assertRaises(ValueError):
            self.cleanup(
                "apply",
                restored_places=[args[0] + " City"],
                confirmed=True,
                token=plan["review_token"],
            )
        result = self.cleanup(
            "apply", restored_places=args, confirmed=True, token=plan["review_token"]
        )
        self.assertTrue(Path(result["backup"]).is_file())
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT lexeme_id,meaning FROM senses").fetchall(),
                [(2, "Neva River")],
            )
            self.assertEqual(
                db.execute(
                    "SELECT lexeme_id,page_id FROM lexeme_book_occurrences"
                ).fetchall(),
                [(2, 2)],
            )
            self.assertFalse(db.execute("SELECT 1 FROM lexeme_names").fetchone())
            self.assertEqual(
                db.execute(book_refs.REVIEWED_PLACES).fetchall(), [(2, "geography")]
            )
            db.execute("UPDATE senses SET meaning='magazine' WHERE lexeme_id=2")
            self.assertFalse(db.execute(book_refs.REVIEWED_PLACES).fetchall())
            db.rollback()
        self.assertFalse(self.cleanup(restored_places=args)["actions"])

    def test_place_with_multiple_cases_in_one_witness(self):
        args = self._restored_place(
            "владимир", "Владимир — старый город. Я был во Владимире.", "Vladimir"
        )
        plan = self.cleanup(restored_places=args)
        self.assertEqual(plan["actions"], {"restored_place": 1}, plan)
        self.cleanup(
            "apply", restored_places=args, token=plan["review_token"], confirmed=True
        )
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT surface FROM lexeme_book_occurrences").fetchall(),
                [("владимир",)],
            )

    def test_place_requires_current_evidence_and_no_veto(self):
        args = self._restored_place()
        token = self.cleanup(restored_places=args)["review_token"]
        self.assertTrue(token)
        with write_database(self.path) as db:
            db.execute("UPDATE pages SET markdown='В Москве создали театр.' WHERE id=2")
        self.assertFalse(self.cleanup(restored_places=args)["actions"])
        with self.assertRaises(ValueError):
            self.cleanup("apply", restored_places=args, token=token, confirmed=True)
        with write_database(self.path) as db:
            db.execute(
                "UPDATE pages SET markdown='В Ярослáвле создали театр.' WHERE id=2"
            )
            db.execute(
                "INSERT INTO reviews(id,book_id,surface,status,model,reason) VALUES(9,1,'ярославле','excluded','manual','private')"
            )
        self.assertFalse(self.cleanup(restored_places=args)["actions"])

    def test_place_only_unknown_with_explicit_descriptor(self):
        args = self._restored_place(
            "тяньаньмэнь", "Площадь Тяньаньмэнь | Пекин", "Tiananmen Square"
        )
        self.assertEqual(
            self.cleanup(restored_places=args)["actions"], {"restored_place": 1}
        )

    def test_restore_preview_shows_old_meaning_and_id_conflict_without_notes(self):
        with write_database(self.path) as db:
            db.execute("UPDATE lexemes SET notes='private' WHERE id=2")
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(2,'Yaroslavl')")
            repair.remove(
                db,
                "lexemes",
                "id=?",
                (2,),
                actor="editor",
                reason="private",
                identity={"id": 2, "lemma": "ярославль", "pos": "NOUN"},
            )
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(2,'друг','NOUN')")
        self.task("run", scope="rejects")
        plan = self.cleanup(details=True)
        self.assertEqual(plan["ai_calls"], 0)
        self.assertNotIn("private", json.dumps(plan))
        original = plan["proposals"][0]["original"]
        self.assertTrue(original["has_notes"])
        self.assertEqual(original["meanings"], ["Yaroslavl"])
        self.assertEqual(original["conflicting_ids"], [2])

    def test_group_and_clear_preserve_entries_and_evidence(self):
        from lexicon_core import lexical
        from types import SimpleNamespace

        with write_database(self.path) as db:
            db.executescript(
                """INSERT INTO lexemes(id,lemma,pos) VALUES (6,'учёбник','NOUN'),(7,'учебник','NOUN');
            INSERT INTO lexeme_pages VALUES(7,3,'учебник','original',1);"""
            )
        self.cleanup("apply", confirmed=True, selected=["entry-6"])
        with write_database(self.path) as db:
            words = [SimpleNamespace(id=i) for i in (6, 7)]
            self.assertEqual(lexical.fold(db, words), words[1:])
            self.assertEqual(lexical.fold(db, words[:1]), words[:1])
            self.assertEqual(lexical.connected(db, 6)[0]["id"], 7)
            self.assertFalse(self.cleanup()["actions"])
            db.execute("UPDATE lexemes SET pos='ADJF' WHERE id=6")
            self.assertEqual(lexical.fold(db, words), words)
        self.cleanup("clear", confirmed=True, selected=["entry-6"])
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM lexemes").fetchone()[0], 5
            )
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM lexeme_pages WHERE context='original'"
                ).fetchone()
            )

    def _grammar_checkpoint(self, *, derived=False):
        from processing import context_meanings

        with write_database(self.path) as db:
            db.executescript(
                """INSERT INTO lexemes(id,lemma,pos) VALUES(5,'что','OTHER');
            INSERT INTO pages VALUES(4,1,4,4,'Спросите, что они будут делать завтра.','test'),
            (5,1,5,5,'Я узнал, что попугаи живут 200 лет.','test');
            INSERT INTO lexeme_book_refs VALUES(5,4,'что','import'),(5,5,'что','import');"""
            )

            if derived:
                db.executescript("""
                DELETE FROM lexeme_book_refs WHERE lexeme_id=5;
                INSERT INTO lexeme_book_refs VALUES(5,1,'что','derived');
                INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES(6,'что делать','OTHER','expression');
                INSERT INTO expression_components(expression_id,word_id,position,surface)
                    VALUES(6,5,1,'что');
                INSERT INTO lexemes(id,lemma,pos) VALUES(7,'что','NPRO');
                INSERT INTO senses(lexeme_id,meaning) VALUES(7,'what');
                INSERT INTO lexeme_pages VALUES(7,4,'что','Спросите, что они будут делать завтра.',1);
                """)

        def respond(prompt, *args):
            payload = json.loads(prompt.split("INPUT:\n")[-1])
            return dict(
                id=5,
                decision="supported",
                confidence="high",
                reason="Distinct uses",
                senses=[
                    dict(
                        meaning="what" if "Спросите" in p["raw"] else "that",
                        membership="present",
                        passage=i,
                        quote=p["raw"],
                    )
                    for i, p in enumerate(payload["passages"])
                ],
            )

        context_meanings.execute(
            self.path,
            self.root / "gaps_v1" / "context-meanings",
            self.root / "backups",
            action="run",
            entry_ids=[5],
            model=MODEL,
            provider=respond,
        )

    def test_existing_grammar_target_does_not_suppress_other_reading(self):
        self._grammar_checkpoint(derived=True)
        with write_database(self.path) as db:
            db.execute(
                "UPDATE lexemes SET human_status='kept', notes='preserve' WHERE id=7"
            )
        plan = self.cleanup()
        self.assertEqual(plan["actions"], {"grammar": 1})
        targets = {t["pos"]: t["action"] for t in plan["proposals"][0]["targets"]}
        self.assertEqual(targets, {"NPRO": "reuse", "CONJ": "add_meaning"})
        self.cleanup("apply", confirmed=True, token=plan["automatic_token"])
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute(
                    "SELECT notes,human_status FROM lexemes WHERE id=7"
                ).fetchone(),
                ("preserve", "kept"),
            )
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM lexeme_book_checks WHERE lexeme_id=7"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM lexeme_book_occurrences WHERE lexeme_id=7"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM lexical_links WHERE source_id=5 AND role='grammar'"
                ).fetchone()[0],
                2,
            )

    def test_blocked_grammar_never_falls_back_to_component(self):
        from processing import identity_cleanup

        self._grammar_checkpoint(derived=True)
        with write_database(self.path) as db:
            db.execute("UPDATE senses SET meaning='why' WHERE lexeme_id=7")
            self.assertNotIn(5, identity_cleanup.book_screen(db, 1))
        plan = self.cleanup()
        self.assertFalse(plan["actions"])
        self.assertIn("NPRO entry-7", plan["context_holds"]["entry-5"]["reason"])
        with self.assertRaises(ValueError):
            self.cleanup("apply", confirmed=True, selected=["entry-5"])

    def test_price_reading_requires_matching_adverb_and_never_uses_numeral(self):
        from processing import identity_cleanup as cleanup
        from unittest.mock import Mock

        analyses = ocr.parse_forms("сколько", Mock(**{"parse.return_value": []}))
        self.assertEqual({a["pos"] for a in analyses}, {"ADVB", "NUMR"})
        item = dict(
            entry=dict(lemma="сколько", pos="OTHER"),
            passages=[dict(surface="сколько", page_id=1, book_id=1)],
        )
        sense = dict(
            quote="Ско́лько стоит эта книга?",
            meaning="how much",
            membership="present",
            passage=0,
        )
        value = dict(senses=[sense])
        with write_database(self.path) as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(5,'сколько','NUMR')")
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(5,'how much')")
            with self.assertRaises(cleanup._Held):
                cleanup._grammatical(db, item, value)
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(6,'сколько','ADVB')")
            with self.assertRaises(cleanup._Held):
                cleanup._grammatical(db, item, value)
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(6,'how much')")
            self.assertEqual(
                cleanup._grammatical(db, item, value),
                [("ADVB", 6, sense, "add_reference")],
            )
            for quote in (
                "Сколько книг?",
                "Сколько стоит и сколько книг?",
                "Насколько стоит доверять?",
                "Сколько стоитесь?",
            ):
                with self.subTest(quote=quote), self.assertRaises(cleanup._Held):
                    cleanup._grammatical(
                        db, item, dict(senses=[dict(sense, quote=quote)])
                    )

    def test_grammar_checkpoint_reuse(self):
        self._grammar_checkpoint()
        plan = self.cleanup()
        self.assertEqual(plan["actions"], {"grammar": 1})
        self.cleanup("apply", confirmed=True, token=plan["automatic_token"])
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute(
                    """SELECT pos,meaning,page_id FROM lexemes l JOIN senses s ON s.lexeme_id=l.id
                JOIN lexeme_book_occurrences o ON o.lexeme_id=l.id ORDER BY page_id"""
                ).fetchall(),
                [("NPRO", "what", 4), ("CONJ", "that", 5)],
            )
            self.assertEqual(
                db.execute("SELECT pos FROM lexemes WHERE id=5").fetchone()[0], "OTHER"
            )
        from lexicon_core import lexical

        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                {w["pos"] for w in lexical.connected(db, 5)}, {"NPRO", "CONJ"}
            )
            self.assertIn(5, lexical.dependent_only(db))
        self.assertFalse(self.cleanup()["actions"])

    def test_prevent_homographs_and_unsupported_usage(self):
        from processing import quality, workflow, identity_cleanup
        from lexicon_core import lexical

        morph = russian_text.analyzer()
        for form, lemma, pos in [
            ("парадъ", "парад", "NOUN"),
            ("мультифильм", "мультфильм", "NOUN"),
            ("что", "что", "CONJ"),
            ("легко", "легко", "PRED"),
            ("легко", "легко", "ADVB"),
        ]:
            self.assertIn(
                (lemma, pos),
                [(a["lemma"], a["pos"]) for a in ocr.parse_forms(form, morph)],
            )
        result = quality.validate(
            {},
            dict(
                usage="organization",
                decision="keep",
                confidence="high",
                membership={"decision": "present"},
                reason="shop",
            ),
            "evidence",
        )
        self.assertEqual(result["decision"], "uncertain")
        self.assertNotIn("membership", result)
        with write_database(self.path) as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(10,'давай','PRCL')")
            wid = workflow.find_or_add_word(db, "давай", "VERB", set())
            self.assertNotEqual(wid, 10)
            self.assertEqual(
                db.execute("SELECT lemma FROM lexemes WHERE id=?", (wid,)).fetchone()[
                    0
                ],
                "давать",
            )
            db.execute(
                "INSERT INTO expression_components(expression_id,word_id,position,surface) VALUES(?,?,1,'давай')",
                (1, wid),
            )
            db.execute(
                "INSERT INTO lexeme_book_refs VALUES(?,1,'давай','derived')", (wid,)
            )
            changes = identity_cleanup.book_screen(db, 1)
            self.assertEqual(changes, {wid: {"role": "component", "target": None}})
            identity_cleanup.apply_screen(db, 1, changes)
            self.assertIn(wid, lexical.dependent_only(db))
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(?,'give')", (wid,))
            self.assertNotIn(wid, lexical.dependent_only(db))

    def test_staged_facility_gloss_cannot_replace_place_or_repeat_processing(self):
        from processing import storage, enrichment_merge

        stage = self.root / "enrichment"
        storage.snapshot(self.path, self.root / "baseline.db")
        candidate = self.root / "candidate.db"
        storage.snapshot(self.path, candidate)
        with write_database(candidate) as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(11,'ванделгос','NOUN')")
        storage.atomic_json(stage / "new_lexemes.json", [11])
        storage.prepare(candidate, stage)
        batch = stage / "batches" / "lexemes" / "1.json"
        sense = dict(
            meaning="Vandellòs nuclear power plant", description="",
            tags=dict(grammatical=[], semantic=[], usage=[]), patterns=[],
            examples=[dict(russian="Это АЭС «Ванделгос».", english="This is Vandellòs NPP.")],
        )
        storage.atomic_json(batch, dict(input_ids=[11], entries=[
            dict(id=11, senses=[sense], relations=[], animacy=None, aspect=None)
        ]))
        saved = batch.read_bytes()
        result = enrichment_merge.apply_enrichment(self.root)
        self.assertEqual(result["held_facility_glosses"], 1)
        self.assertEqual(batch.read_bytes(), saved)
        with sqlite3.connect(candidate) as db:
            self.assertFalse(db.execute("SELECT 1 FROM senses WHERE lexeme_id=11").fetchone())
            self.assertEqual(db.execute("SELECT human_status FROM lexemes WHERE id=11").fetchone()[0], "followup")

    def test_preview_uses_original_context_and_can_abstain(self):
        from processing import storage, enrichment_merge

        stage = self.root / "enrichment"
        storage.snapshot(self.path, self.root / "baseline.db")
        candidate = self.root / "candidate.db"
        storage.snapshot(self.path, candidate)
        with write_database(candidate) as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(11,'том','NOUN')")
            db.execute(
                "INSERT INTO _rx_evidence_candidates VALUES(11,1,'том','Том и Анна идут в кино.',1)"
            )
            item = next(storage.inputs(db, "lexemes", book="A", allow_new_ids={11}))
            self.assertIn("Анна", item["contexts"][0]["text"])
        storage.atomic_json(stage / "new_lexemes.json", [11])
        storage.prepare(candidate, stage)
        storage.atomic_json(
            stage / "batches" / "lexemes" / "1.json",
            {
                "input_ids": [11],
                "entries": [
                    dict(
                        id=11,
                        hold="Only a personal name",
                        senses=[],
                        relations=[],
                        animacy=None,
                        aspect=None,
                    )
                ],
            },
        )
        result = enrichment_merge.apply_enrichment(self.root)
        self.assertEqual(result["held_for_review"], 1)
        with sqlite3.connect(candidate) as db:
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=11"
                ).fetchone()
            )
            for table in (
                "lexeme_book_occurrences",
                "senses",
                "_rx_evidence_candidates",
            ):
                self.assertFalse(
                    db.execute(f"SELECT 1 FROM {table} WHERE lexeme_id=11").fetchone()
                )
            self.assertEqual(
                db.execute("SELECT human_status FROM lexemes WHERE id=11").fetchone()[
                    0
                ],
                "followup",
            )

    def test_mixed_geography_is_one_witness_not_a_global_label(self):
        with write_database(self.path) as db:
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(2,'Yaroslavl')")

        def mixed(*args):
            return dict(answer(*args), exclusive=False)

        self.task("run", provider=mixed, selected=["entry-2"])
        self.assertEqual(self.cleanup()["actions"], {"place_reference": 1})
        self.cleanup("apply", selected=["entry-2"], confirmed=True)
        with sqlite3.connect(self.path) as db:
            self.assertFalse(db.execute("SELECT 1 FROM lexeme_names").fetchone())
            self.assertEqual(
                db.execute(
                    "SELECT lexeme_id,page_id FROM lexeme_book_occurrences"
                ).fetchall(),
                [(2, 2)],
            )

    def test_duplicate_retains_source_data_and_unrelated_word_is_skipped(self):
        from lexicon_core import lexical

        with write_database(self.path) as db:
            db.executescript(
                """INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
            (11,'друг с другом','OTHER','expression'),(12,'друг с другом','NPRO','expression');
            INSERT INTO pages VALUES(4,1,4,5,'Они разговаривают друг с другом.','test');
            INSERT INTO senses(lexeme_id,meaning) VALUES(12,'with one another');
            INSERT INTO lexeme_book_refs VALUES(11,4,'друг с другом','import');
            INSERT INTO expression_components(expression_id,word_id,position,surface) VALUES(11,3,1,'друг');"""
            )

        def duplicate(*args):
            return dict(answer(*args), decision="duplicate", target_id=12)

        self.task("run", provider=duplicate, selected=["entry-11"])
        self.assertEqual(self.cleanup()["actions"], {"duplicate": 1})
        self.cleanup("apply", selected=["entry-11"], confirmed=True)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(lexical.active(db), {11: (12, "duplicate")})
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM expression_components WHERE expression_id=11"
                ).fetchone()
            )
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=11"
                ).fetchone()
            )
            self.assertFalse(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=12"
                ).fetchone()
            )

    def test_v7_additive_and_duplicate_upgrade(self):
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TABLE lexical_links")
            db.execute("DELETE FROM _rx_versions WHERE version>=8")
            db.commit()
            prior = list(db.execute("SELECT * FROM lexeme_book_refs"))
            self.assertTrue(repair.migrate(db)["changed"])
            self.assertFalse(repair.migrate(db)["changed"])
            self.assertEqual(prior, list(db.execute("SELECT * FROM lexeme_book_refs")))

    def test_ocr_routes_organizations_and_protects_planets(self):
        fixtures = [
            ("зенит", "organization"),
            ("марс", "geography"),
            ("деньга", "ordinary"),
        ]
        for lemma, usage in fixtures:
            surface = "деньги" if lemma == "деньга" else lemma
            entry = dict(lemma=lemma, pos="NOUN", usage=usage, name_hints=["Geox"])
            batch = [dict(id=1, surface=surface, analyses=[entry])]
            response = dict(
                results=[
                    dict(
                        id=1,
                        usage=usage,
                        decision="admit",
                        confidence="high",
                        entries=[entry],
                    )
                ]
            )
            self.assertEqual(forms.validate_decisions(batch, response)[0][1], "review")
