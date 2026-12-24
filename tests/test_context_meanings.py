import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lexicon_core import book_refs, repair
from processing import context_meanings as cm, paradigms
from processing.storage import write_database, read_database

MODEL = "openai/fixture-astra"


def respond(prompt, model, executable, timeout):
    data = json.loads(prompt.split("INPUT:\n")[-1])
    assert "notes" not in data["entry"] and model == MODEL
    return {
        "id": data["entry"]["id"],
        "decision": "supported",
        "confidence": "high",
        "reason": "A plural object is being fed",
        "senses": [
            {
                "meaning": "cat",
                "membership": "present",
                "passage": 0,
                "quote": "Мы кормим кошек.",
            }
        ],
    }


class ContextMeaningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.live = root / "lexicon.db"
        self.work = root / "audit" / "context-meanings"
        self.backups = root / "backups"
        morph = patch.object(
            cm.russian_text,
            "analyzer",
            return_value=unittest.mock.Mock(parse=lambda _: []),
        )
        morph.start()
        self.addCleanup(morph.stop)
        with sqlite3.connect(self.live) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            db.executescript(paradigms.SCHEMA)
            repair.migrate(db)
            db.executescript("""
            INSERT INTO books VALUES(1,'A',''),(2,'B','');
            INSERT INTO pages VALUES
            (1,1,1,1,'Неизвестно.','test'),
            (2,2,5,3,'Мы кормим кошек. Они голодны.','test');
            INSERT INTO lexemes(id,lemma,pos,notes) VALUES(1,'кошка','NOUN','private note');
            INSERT INTO lexeme_book_refs VALUES(1,1,'кошка','derived');
            INSERT INTO lexeme_forms(lexeme_id,lemma_at_generation,pos_at_generation,form,form_key,grammemes,created_at)
              VALUES(1,'кошка','NOUN','кошек','кошек','plur,gent','now');
            """)

    def command(self, action="plan", **kw):
        if action == "run":
            kw.setdefault("model", MODEL)
            kw.setdefault("provider", respond)
        return cm.execute(self.live, self.work, self.backups, action=action, **kw)

    def prior(self, reason, actor="old"):
        with write_database(self.live) as db:
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                book_refs.prior_row((1, 2, "кошек"), "fp", "remove", reason, actor),
            )

    def test_recover_inflection_in_another_book_and_resume(self):
        before = self.live.read_bytes()
        self.assertEqual(self.command()["remaining_ai_entries"], 1)
        self.assertEqual(self.command("run", workers=3)["new_checks"], 1)
        self.assertEqual(self.command("run", provider=None)["new_checks"], 0)
        self.assertEqual(self.live.read_bytes(), before)
        self.assertEqual(self.command()["proposals"][0]["senses"][0]["page_id"], 2)
        with self.assertRaises(ValueError):
            self.command("apply")
        report = self.command("apply", confirmed=True)
        self.assertEqual(report["applied"], {"senses": 1, "references": 1})
        self.assertTrue(Path(report["backup"]).is_file())
        with read_database(self.live) as db:
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT meaning,origin,model FROM senses JOIN content_origins ON record_id=senses.id WHERE record_type='senses'"
                    ).fetchone()
                ),
                ("cat", "ai", MODEL),
            )
            self.assertEqual(
                tuple(db.execute("SELECT notes,human_status FROM lexemes").fetchone()),
                ("private note", "unreviewed"),
            )
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT lexeme_id,page_id,surface FROM lexeme_book_occurrences"
                    ).fetchone()
                ),
                (1, 2, "кошек"),
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM lexeme_pages").fetchone()[0], 0
            )
        self.assertIsNone(self.command("apply", confirmed=True)["backup"])

    def test_membership_needs_separate_support_and_all_senses_need_quotes(self):
        def only_meaning(*args):
            result = respond(*args)
            result["senses"][0]["membership"] = "uncertain"
            return result

        result = self.command("run", provider=only_meaning)
        self.assertEqual(result["references_ready"], 0)
        self.assertEqual(
            self.command("apply", confirmed=True)["applied"],
            {"senses": 1, "references": 0},
        )

    def test_glossary_cannot_truncate_a_translation(self):
        with write_database(self.live) as db:
            db.execute(
                "UPDATE pages SET markdown='бежать – to run'||char(10)||'бежать – to flee' WHERE id=2"
            )
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(2,'бежать','VERB')")
            db.execute("INSERT INTO lexeme_book_refs VALUES(2,2,'бежать','import')")
        self.assertEqual(self.command()["remaining_ai_entries"], 1)
        self.assertEqual(self.command()["entries_ready"], 0)

    def test_missing_definition_objection_does_not_restore_removed_reference(self):
        self.prior("No listed meanings for the word.")
        self.command("run")
        self.assertEqual(
            self.command("apply", confirmed=True)["applied"],
            {"senses": 1, "references": 0},
        )
        with read_database(self.live) as db:
            self.assertEqual(
                db.execute("SELECT blocks FROM lexeme_book_prior").fetchone()[0], 1
            )

    def test_lexical_rejections_and_human_decisions_are_protected(self):
        self.prior("A person's name, not a cat. No meanings listed.")
        self.assertEqual(
            self.command("run", provider=None)["by_state"], {"protected": 1}
        )
        self.assertEqual(self.command("apply", confirmed=True)["applied"], {})
        with write_database(self.live) as db:
            db.execute(
                "UPDATE lexeme_book_prior SET reason='No listed meanings.',model='human'"
            )
        self.assertEqual(self.command("run", provider=None)["new_checks"], 0)

    def test_uncertain_and_bad_evidence_do_not_publish(self):
        for n, change in enumerate(
            (
                {"confidence": "medium"},
                {"id": 3},
                {
                    "senses": [
                        {"meaning": "cat", "passage": 0, "quote": "Я вижу кошек."}
                    ]
                },
                {"senses": [{"meaning": "cat", "passage": 0, "quote": "кошек"}]},
                {
                    "senses": [
                        {"meaning": "кошка", "passage": 0, "quote": "Мы кормим кошек."}
                    ]
                },
            )
        ):
            self.work = self.work.parent / str(n)

            def bad(*args):
                return {**respond(*args), **change}

            self.assertEqual(
                self.command("run", provider=bad)["by_state"], {"abstained": 1}
            )
            self.assertEqual(self.command("apply", confirmed=True)["applied"], {})

    def test_existing_senses_inactive_or_manual_and_stale_inputs(self):
        self.command("run")
        with write_database(self.live) as db:
            db.execute("UPDATE pages SET markdown=markdown||' Новый текст.' WHERE id=2")
        self.assertEqual(self.command("apply", confirmed=True)["applied"], {})
        self.assertEqual(self.command("run")["new_checks"], 1)
        with write_database(self.live) as db:
            db.execute("INSERT INTO senses(lexeme_id,meaning,active) VALUES(1,'cat',0)")
        self.assertEqual(self.command()["entries_scanned"], 0)

    def test_no_text_and_strict_glossary(self):
        with write_database(self.live) as db:
            db.execute(
                "UPDATE pages SET markdown='Глаголы'||char(10)||'бежать – to run'||char(10)||'Задание' WHERE id=2"
            )
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(2,'бежать','VERB')")
            db.execute("INSERT INTO lexeme_book_refs VALUES(2,2,'бежать','import')")
        summary = self.command("run", provider=None)
        self.assertEqual(
            summary["by_state"], {"no_usable_context": 1, "explicit_glossary": 1}
        )
        self.assertEqual(
            self.command("apply", confirmed=True, entry_ids=[1])["applied"], {}
        )
        self.assertEqual(
            self.command("apply", confirmed=True)["applied"],
            {"senses": 1, "references": 1},
        )

    def test_concurrent_edit_during_backup_and_model_restriction(self):
        with self.assertRaises(ValueError):
            self.command("run", model="openai/other")
        self.command("run")

        def change(*args):
            with write_database(self.live) as db:
                db.execute("UPDATE lexemes SET notes='edited'")
            return "unused"

        with patch.object(cm, "_backup", side_effect=change), self.assertRaises(
            RuntimeError
        ):
            self.command("apply", confirmed=True)
        self.assertEqual(self.command()["entries_ready"], 0)

    def test_checkpoint_after_failure_uses_remaining_entries_only(self):
        with write_database(self.live) as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(2,'кормим','VERB')")
            db.execute("INSERT INTO lexeme_book_refs VALUES(2,2,'кормим','import')")

        def fail(*args):
            result = respond(*args)
            if result["id"] == 2:
                raise RuntimeError("stopped")
            return result

        with self.assertRaisesRegex(RuntimeError, "stopped"):
            self.command("run", provider=fail)
        self.assertEqual(self.command()["remaining_ai_entries"], 1)
        self.assertEqual(self.command("run", max_items=1)["new_checks"], 1)
