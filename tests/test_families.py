"""Word-family lifecycle and paid-output reuse on disposable dictionaries."""

import errno
import json
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
from lexicon_core import repair, families as core
from processing import families
from processing.relation_schema import extended_sql


class FamilyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "lexicon.db"
        self.work = self.root / "audit"
        with sqlite3.connect(self.source) as db:
            db.executescript(
                extended_sql(
                    (
                        Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                    ).read_text()
                )
            )
            db.executescript(
                """INSERT INTO lexemes(id,lemma,pos,human_status) VALUES(1,'писать','VERB','kept'),(2,'писатель','NOUN','kept'),(3,'записать','VERB','kept'),(4,'запись','NOUN','kept');
              INSERT INTO senses(id,lexeme_id,meaning) VALUES(1,1,'write'),(2,2,'writer'),(3,3,'record'),(4,4,'recording');
              INSERT INTO books VALUES(1,'Book','');INSERT INTO pages VALUES(1,1,1,1,'Он записал рассказ.','fixture');
              INSERT INTO lexeme_pages VALUES(3,1,'записал','Он записал рассказ.',1);"""
            )
            repair.migrate(db)
        self.calls = []

    def provider(self, prompt, model, executable, timeout):
        self.calls.append(prompt)
        if prompt.startswith(families.CRITIC):
            return {
                "accept": True,
                "confidence": "high",
                "reason": "Modern shared root and the proposed direct relation are plausible.",
            }
        data = json.loads(prompt.split("INPUT:\n")[1])
        wid = data["word"]["id"]
        return {
            "family_key": "писать",
            "label": "писать",
            "description": "Writing and recording",
            "branch": "записать" if wid in (3, 4) else "",
            "prefix": "за-" if wid in (3, 4) else "",
            "usage_note": "Write down or record" if wid in (3, 4) else "",
            "parent_id": 1 if wid in (2, 3) else 3 if wid == 4 else None,
            "reason": "Modern derivational family, checked against supplied meanings.",
            "confidence": "high",
        }

    def run_audit(self, **kwargs):
        return families.run(
            self.source,
            self.work,
            model="fixture-model",
            provider=self.provider,
            batch_size=1,
            **kwargs
        )

    def test_resume_checks_each_word_and_critic_once_without_live_writes(self):
        before = self.source.read_bytes()
        self.assertEqual(self.run_audit(max_items=2)["remaining"], 2)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.source.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "Finish"):
            families.apply(
                self.source, self.work, self.root / "backups", confirmed=True
            )
        self.assertEqual(self.run_audit()["remaining"], 0)
        self.assertEqual(len(self.calls), 8)
        self.assertEqual(self.run_audit()["new_items"], 0)
        self.assertEqual(len(self.calls), 8)
        with self.assertRaisesRegex(ValueError, "settings changed"):
            families.run(
                self.source, self.work, model="different", provider=self.provider
            )

    def test_automatic_membership_prefix_branches_and_direct_derivation_are_separate(
        self,
    ):
        self.run_audit()
        result = families.apply(
            self.source, self.work, self.root / "backups", confirmed=True
        )
        self.assertEqual(result["decisions"], {"auto_applied": 4})
        with sqlite3.connect(self.source) as db:
            detail = core.detail(db, 1)
            self.assertEqual(len(detail["members"]), 4)
            self.assertEqual({m["branch"] for m in detail["members"]}, {"", "записать"})
            self.assertTrue(
                all(
                    m["origin"] == "ai" and m["reviewed"] == 0
                    for m in detail["members"]
                )
            )
            self.assertEqual(len(detail["relations"]), 3)
            self.assertEqual(
                {r["relation_type"] for r in detail["relations"]}, {"derivation"}
            )
            event = repair.rows(
                db, "SELECT * FROM family_review_items WHERE lexeme_id=4"
            )[0]
            with db:
                core.undo_proposal(db, event)
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM family_members").fetchone()[0], 3
            )
        # Unchanged saved decisions cannot be applied again or overwrite history.
        with self.assertRaisesRegex(ValueError, "Finish"):
            families.apply(
                self.source, self.work, self.root / "backups", confirmed=True
            )

    def test_human_edit_guard_and_recoverable_membership_removal(self):
        self.run_audit()
        families.apply(self.source, self.work, self.root / "backups", confirmed=True)
        with sqlite3.connect(self.source) as db:
            event = repair.rows(
                db, "SELECT * FROM family_review_items WHERE lexeme_id=2"
            )[0]
            m = next(m for m in core.detail(db, 1)["members"] if m["lexeme_id"] == 2)
            with db:
                core.save_member(
                    db,
                    1,
                    {
                        "lexeme_id": 2,
                        "branch": "",
                        "prefix": "",
                        "usage_note": "Human clarification",
                        "revision": m["revision"],
                    },
                    m["id"],
                )
            with self.assertRaisesRegex(ValueError, "edited"), db:
                core.undo_proposal(db, event)
            with db:
                undo = repair.remove(
                    db,
                    "family_members",
                    "id=?",
                    (m["id"],),
                    actor="owner",
                    reason="wrong family",
                )
            self.assertFalse(core.memberships(db, 2))
            with db:
                repair.undo(db, undo, "owner")
            self.assertEqual(
                core.memberships(db, 2)[0]["usage_note"], "Human clarification"
            )
            with self.assertRaisesRegex(ValueError, "changed"), db:
                core.save_member(
                    db, 1, {"lexeme_id": 2, "revision": m["revision"]}, m["id"]
                )

    def test_uncertain_or_critic_rejected_suggestions_wait_for_review(self):
        provider = self.provider

        def doubtful(*args):
            out = provider(*args)
            if args[0].startswith(families.CRITIC):
                out["accept"] = False
            return out

        families.run(
            self.source,
            self.work,
            model="fixture-model",
            provider=doubtful,
            batch_size=1,
        )
        result = families.apply(
            self.source, self.work, self.root / "backups", confirmed=True
        )
        self.assertEqual(result["decisions"], {"pending": 4})
        with sqlite3.connect(self.source) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM family_members").fetchone()[0], 0
            )

    def test_changed_word_invalidates_saved_analysis(self):
        self.run_audit()
        with sqlite3.connect(self.source) as db:
            db.execute("UPDATE senses SET meaning='Human change' WHERE id=2")
        plan = families.plan(self.source, self.work)
        self.assertGreater(plan["remaining"], 0)
        with self.assertRaisesRegex(ValueError, "Finish"):
            families.apply(
                self.source, self.work, self.root / "backups", confirmed=True
            )

    def test_deleted_words_remove_memberships_and_restore_with_undo(self):
        self.run_audit()
        families.apply(self.source, self.work, self.root / "backups", confirmed=True)
        with sqlite3.connect(self.source) as db:
            with db:
                event = repair.remove(
                    db,
                    "lexemes",
                    "id=?",
                    (2,),
                    actor="owner",
                    reason="bad entry",
                    identity={"lemma": "писатель", "pos": "NOUN"},
                )
            self.assertEqual(len(core.detail(db, 1)["members"]), 3)
            with db:
                repair.undo(db, event, "owner")
            self.assertEqual(len(core.detail(db, 1)["members"]), 4)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_fake_parent_and_derivation_cycle_are_rejected(self):
        with sqlite3.connect(self.source) as db:
            source = families.inputs(db)[1]
        proposal = self.provider(
            families.PROMPT + json.dumps(source), "test", "opencode", 1
        )
        with self.assertRaisesRegex(ValueError, "candidate"):
            core.validate_proposal(source, {**proposal, "parent_id": 99999})
        with sqlite3.connect(self.source) as db:
            db.execute(
                "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type) VALUES(2,1,'derivation')"
            )
            with self.assertRaisesRegex(ValueError, "cycle"), db:
                core.apply_proposal(db, source, proposal, "fixture")
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM family_members").fetchone()[0], 0
            )

    def test_book_scope_uses_dictionary_peers_and_saved_model(self):
        work = self.root / "book"
        work.mkdir()
        (work / "book-run-settings.json").write_text(
            json.dumps({"book": "Book", "model": "fixture-model"})
        )
        (work / "book_completion.json").write_text(
            json.dumps(
                {
                    "book": "Book",
                    "expressions_scanned": True,
                    "relationships_completed": True,
                    "constructions_completed": True,
                }
            )
        )
        (work / "promotion.json").write_text('{"promoted":true}')
        result = families.book_run(self.source, work, provider=self.provider)
        self.assertEqual(result["total"], 1)
        families.book_apply(self.source, work, self.root / "backups", confirmed=True)
        marker = json.loads((work / "family_completion.json").read_text())
        self.assertEqual(marker["model"], "fixture-model")
        self.assertTrue(marker["completed"])
        with sqlite3.connect(self.source) as db:
            self.assertEqual(core.memberships(db, 3)[0]["label"], "писать")
            self.assertEqual(
                db.execute(
                    "SELECT source_lexeme_id FROM lexeme_relations WHERE relation_type='derivation'"
                ).fetchone()[0],
                1,
            )

    def batch_provider(self, prompt, model, executable, timeout):
        payload = json.loads(prompt.split("INPUT:\n")[1])
        critic = prompt.startswith("Check the proposed")
        if "items" not in payload:
            return self.provider(prompt, model, executable, timeout)
        if critic:
            return {
                "results": [
                    {
                        "id": item["id"],
                        "critic": {
                            "accept": True,
                            "confidence": "high",
                            "reason": "Plausible modern derivation",
                        },
                    }
                    for item in payload["items"]
                ]
            }
        return {
            "results": [
                {
                    "id": item["word"]["id"],
                    "proposal": self.provider(
                        families.PROMPT + json.dumps(item), model, executable, timeout
                    ),
                }
                for item in payload["items"]
            ]
        }

    def test_batched_calls_reduce_overhead_and_keep_each_word_checkpoint(self):
        calls = []

        def provider(*args):
            calls.append(args[0])
            return self.batch_provider(*args)

        result = families.run(
            self.source, self.work, model="fixture-model", provider=provider
        )
        self.assertEqual(result["completed"], 4)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(list(self.work.glob("*-*.json"))), 4)

    def test_interrupted_critic_reuses_paid_first_pass(self):
        calls = []

        def interrupted(*args):
            calls.append(args[0])
            if args[0].startswith("Check the proposed"):
                raise RuntimeError("Connection lost")
            return self.batch_provider(*args)

        with self.assertRaisesRegex(RuntimeError, "Connection lost"):
            families.run(
                self.source, self.work, model="fixture-model", provider=interrupted
            )
        self.assertEqual(len(list((self.work / "drafts").glob("*.json"))), 4)
        self.assertEqual(len(list(self.work.glob("*-*.json"))), 0)

        def resumed(*args):
            calls.append(args[0])
            return self.batch_provider(*args)

        self.assertEqual(
            families.run(
                self.source, self.work, model="fixture-model", provider=resumed
            )["remaining"],
            0,
        )
        self.assertEqual(len(calls), 3)
        self.assertTrue(calls[-1].startswith("Check the proposed"))

    def test_context_limit_splits_batch_without_losing_completed_words(self):
        from processing.provider import ContextLimit

        def small_context(*args):
            payload = json.loads(args[0].split("INPUT:\n")[1])
            if len(payload.get("items", [])) > 1:
                raise ContextLimit("Small context")
            return self.batch_provider(*args)

        self.assertEqual(
            families.run(
                self.source, self.work, model="fixture-model", provider=small_context
            )["completed"],
            4,
        )
        self.assertEqual(families.plan(self.source, self.work)["remaining"], 0)

    def test_resume_preserves_completed_files_after_os_argument_limit(self):
        from processing import provider
        families.run(
            self.source, self.work, model="fixture-model", provider=self.batch_provider,
            max_items=1,
        )
        previous = {f: f.read_bytes() for f in self.work.glob("*-*.json")}
        self.assertEqual(len(previous), 1)
        saved_id = json.loads(next(iter(previous.values())))["input"]["word"]["id"]
        delivered = []
        def fake_cli(args, **kwargs):
            if "input" not in kwargs:
                raise OSError(errno.E2BIG, "Argument list too long")
            prompt = kwargs["input"]
            data = json.loads(prompt.split("INPUT:\n")[1])
            for item in data["items"]:
                wid = item["id"] if prompt.startswith("Check the proposed") else item["word"]["id"]
                self.assertNotEqual(wid, saved_id)
            delivered.append(prompt)
            response = self.batch_provider(prompt, "fixture-model", "opencode", 30)
            return SimpleNamespace(returncode=0, stdout=json.dumps(response), stderr="")
        with patch.object(provider.subprocess, "run", side_effect=fake_cli):
            result = families.run(self.source, self.work, model="fixture-model")
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(len(delivered), 2)  # one discovery and one critic batch
        for path, original in previous.items():
            self.assertEqual(path.read_bytes(), original)
        self.assertEqual(len(list(self.work.glob("*-*.json"))), 4)

    def test_book_status_requires_post_promotion_families(self):
        from processing.promotion import create_workspace
        from processing.book_status import status

        book = self.root / "book-status"
        create_workspace(self.source, book)
        for name, record in {
            "book_completion.json": {
                "book": "Book",
                "expressions_scanned": True,
                "relationships_completed": True,
                "constructions_completed": True,
            },
            "book_aftercare_completion.json": {
                "book": "Book",
                "all_stages_completed": True,
            },
            "headword_ai_completion.json": {"book": "Book"},
        }.items():
            (book / name).write_text(json.dumps(record))
        report = status(book, "Book")
        self.assertFalse(report["all_automatic_stages_complete"])
        self.assertEqual(report["stages"]["word_families"], "awaiting_post_promotion")
        (book / "family_completion.json").write_text(
            json.dumps({"book": "Book", "completed": True})
        )
        self.assertTrue(status(book, "Book")["all_automatic_stages_complete"])

    def test_v2_upgrade_is_additive_and_does_not_repeat_old_cleanup(self):
        with sqlite3.connect(self.source) as db:
            repair.set_origin(db, "senses", 1, "ai", "original-model")
            origins = repair.rows(db, "SELECT * FROM content_origins")
            for table in ("family_review_items", "family_members", "word_families"):
                db.execute("DROP TABLE " + table)
            db.execute("DELETE FROM _rx_versions WHERE version=3")
            db.commit()
            self.assertTrue(repair.migrate(db)["changed"])
            self.assertEqual(repair.rows(db, "SELECT * FROM content_origins"), origins)
            self.assertTrue(core.installed(db))
            self.assertFalse(repair.migrate(db)["changed"])
