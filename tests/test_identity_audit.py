import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from importlib.util import find_spec

from lexicon_core import repair, russian_text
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
            db.execute("DELETE FROM _rx_versions WHERE version=7")
            db.commit()
            before = list(db.execute("SELECT * FROM reviews"))
            self.assertTrue(repair.migrate(db)["changed"])
            self.assertFalse(repair.migrate(db)["changed"])
            self.assertEqual(before, list(db.execute("SELECT * FROM reviews")))
