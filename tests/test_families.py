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

    def test_parallel_family_batches_keep_prior_results_and_distinct_critic_inputs(self):
        import threading
        self.run_audit(max_items=1)
        saved = {p: p.read_bytes() for p in self.work.glob("*-*.json")}
        before = self.source.read_bytes()
        gate = threading.Barrier(3, timeout=5)
        def provider(prompt, *args):
            if prompt.startswith(families.PROMPT):
                gate.wait()
            return self.provider(prompt, *args)
        result = families.run(self.source, self.work, model="fixture-model",
                              provider=provider, batch_size=1, workers=3)
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(len(self.calls), 8)
        self.assertEqual({p: p.read_bytes() for p in saved}, saved)
        self.assertEqual(self.source.read_bytes(), before)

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
        # An already-applied audit is an idempotent no-op, even after human undo.
        before = self.source.read_bytes()
        repeated = families.apply(
            self.source, self.work, self.root / "backups", confirmed=True
        )
        self.assertEqual(repeated["live_mutation"], "none")
        self.assertEqual(self.source.read_bytes(), before)

    def test_applied_legacy_audit_recovers_completion_without_ai_or_db_changes(self):
        self.run_audit()
        saved = {f: f.read_bytes() for f in self.work.glob("*-*.json")}
        families.apply(self.source, self.work, self.root / "backups", confirmed=True)
        # Simulate the pre-receipt release that produced the reported bug.
        (self.work / "application.json").unlink()
        before = self.source.read_bytes()
        historical = families.status(self.source, self.work)
        self.assertEqual((historical["total"], historical["completed"], historical["remaining"]), (4, 4, 0))
        self.assertEqual(historical["stale_results"], 0)
        self.assertTrue(historical["application_recovered"])
        self.assertEqual(historical["decisions"], {"auto_applied": 4})
        self.assertEqual(families.plan(self.source, self.work)["suggestions"], [])
        self.assertEqual(self.run_audit()["new_items"], 0)
        self.assertEqual(len(self.calls), 8)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual({f: f.read_bytes() for f in saved}, saved)

    def test_old_application_with_pending_and_abstained_decisions_stays_complete(self):
        def mixed(prompt, model, executable, timeout):
            result = self.provider(prompt, model, executable, timeout)
            if prompt.startswith(families.CRITIC):
                return result
            wid = json.loads(prompt.split("INPUT:\n")[1])["word"]["id"]
            if wid == 3:
                result["confidence"] = "medium"
            elif wid == 4:
                result.update(family_key=None, label="", description="", branch="", prefix="",
                              usage_note="", parent_id=None, confidence="low")
            return result
        families.run(self.source, self.work, model="fixture-model", provider=mixed, batch_size=1)
        families.apply(self.source, self.work, self.root / "backups", confirmed=True)
        (self.work / "application.json").unlink()
        result = families.status(self.source, self.work)
        self.assertEqual(result["decisions"], {"auto_applied": 2, "pending": 1, "abstained": 1})
        self.assertEqual((result["total"], result["completed"], result["remaining"]), (4, 4, 0))

    def test_legacy_audit_with_later_import_uses_completed_progress_snapshot(self):
        self.run_audit()
        families.apply(self.source, self.work, self.root / "backups", confirmed=True)
        (self.work / "application.json").unlink()
        with sqlite3.connect(self.source) as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos,human_status) VALUES(5,'читать','VERB','kept')")
        status_root = self.root / "status"
        status_root.mkdir()
        (status_root / "old-run.json").write_text(json.dumps({
            "task": "Word-family / prefix audit", "workspace": self.work.parent.name,
            "stage": "word-families", "state": "completed", "completed": 4, "total": 4
        }))
        with patch.dict("os.environ", {"RUSLEX_STATUS_DIR": str(status_root)}):
            self.assertEqual(families.status(self.source, self.work)["total"], 4)
            self.assertFalse((self.work / "application.json").exists())
            before = self.source.read_bytes()
            result = families.apply(self.source, self.work, self.root / "backups", confirmed=True)
            self.assertEqual(result["live_mutation"], "none")
            self.assertTrue((self.work / "application.json").exists())
            self.assertEqual(self.source.read_bytes(), before)

    def test_application_receipt_preserves_historical_total_after_new_words(self):
        self.run_audit()
        families.apply(self.source, self.work, self.root / "backups", confirmed=True)
        with sqlite3.connect(self.source) as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos,human_status) VALUES(5,'читать','VERB','kept')")
        self.assertEqual(families.status(self.source, self.work)["total"], 4)
        self.assertEqual(self.run_audit()["remaining"], 0)
        self.assertEqual(len(self.calls), 8)
        fresh = families.run(self.source, self.root / "new-audit", model="fixture-model",
                             provider=self.provider, batch_size=1)
        self.assertEqual(fresh["total"], 1)

    def test_fallback_resume_keeps_paid_files_and_actual_family_provenance(self):
        from processing import provider
        from unittest.mock import patch
        import os
        primary = "openai/primary"
        fallback = "antigravity/fallback"
        env = {"RUSLEX_AI_PRIMARY_MODEL": primary, "RUSLEX_AI_FALLBACK_MODEL": fallback,
               "RUSLEX_AI_STATE_DIR": str(self.root / "cooldowns"),
               "RUSLEX_AI_RECEIPTS_DIR": str(self.root / "receipts")}
        def answer(prompt, model, *args):
            return self.provider(prompt, model, "fixture", 1)
        provider._deadlines.clear()
        try:
            with patch.dict(os.environ, env), patch.object(provider, "_opencode_once", side_effect=answer):
                families.run(self.source, self.work, model=primary, batch_size=1, max_items=1)
            paid = {f: f.read_bytes() for f in self.work.glob("*-*.json")}
            self.assertEqual(len(paid), 1)
            with patch.dict(os.environ, env), patch.object(provider, "_opencode_once",
                    side_effect=provider.ProviderLimit(120)), patch.object(provider, "_antigravity_once",
                    side_effect=answer):
                done = families.run(self.source, self.work, model=primary, batch_size=1)
            self.assertEqual(done["remaining"], 0)
            self.assertEqual({f: f.read_bytes() for f in paid}, paid)
            self.assertEqual(len(self.calls), 8)
            models = [json.loads(f.read_text())["actual_model"] for f in self.work.glob("*-*.json")]
            self.assertEqual(models.count(primary), 1)
            self.assertEqual(models.count(fallback), 3)
            families.apply(self.source, self.work, self.root / "backups", confirmed=True)
            with sqlite3.connect(self.source) as db:
                actual = dict(db.execute("SELECT model,count(*) FROM family_review_items GROUP BY model"))
                self.assertEqual(actual, {primary: 1, fallback: 3})
        finally:
            provider._deadlines.clear()

    def test_partial_audit_is_not_historical_application(self):
        self.run_audit(max_items=2)
        report = families.status(self.source, self.work)
        self.assertFalse(report["applied"])
        self.assertEqual(report["remaining"], 2)

    def test_bulk_family_inputs_are_identical_to_individual_word_reads(self):
        from processing.storage import read_database
        with read_database(self.source) as db:
            items = families.inputs(db)
            for item in items:
                original = core.word(db, item["word"]["id"])
                self.assertEqual(item["word"], {**original, "memberships": []})
                for candidate in item["candidates"]:
                    self.assertEqual(candidate, core.word(db, candidate["id"]))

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

    def test_ambiguous_prefixes_wait_for_review_without_discarding_checks(self):
        def provider(prompt, *args):
            result = self.provider(prompt, *args)
            if not prompt.startswith(families.CRITIC):
                wid = json.loads(prompt.split("INPUT:\n")[1])["word"]["id"]
                if wid == 1:
                    result["prefix"] = "при-"
                if wid == 4:
                    result["prefix"] = "под-"
            return result

        families.run(self.source, self.work, model="fixture-model", provider=provider, batch_size=1)
        result = families.apply(self.source, self.work, self.root / "backups", confirmed=True)
        self.assertEqual(result["decisions"], {"auto_applied": 2, "pending": 2})
        with sqlite3.connect(self.source) as db:
            rows = repair.rows(db, "SELECT * FROM family_review_items WHERE status='pending' ORDER BY lexeme_id")
            self.assertIn("without a family branch", rows[0]["reason"])
            self.assertIn("different prefixes", rows[1]["reason"])
            self.assertEqual(db.execute("SELECT count(*) FROM family_members").fetchone()[0], 2)
            self.assertEqual(core.prefix_key("за-"), core.prefix_key("За"))
            self.assertEqual(core.prefix_key("пре-по-"), core.prefix_key("пре- + по-"))
            self.assertNotEqual(core.prefix_key("с-"), core.prefix_key("со-"))
            self.assertNotEqual(core.prefix_key("о- + по-"), core.prefix_key("о-"))
            first = rows[0]
            core.apply_proposal(db, json.loads(first["source_snapshot"]), json.loads(first["payload"]),
                                first["model"], reviewed=True)
        self.assertEqual(len(self.calls), 8)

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
            db.execute("DELETE FROM _rx_versions WHERE version>=3")
            db.commit()
            self.assertTrue(repair.migrate(db)["changed"])
            self.assertEqual(repair.rows(db, "SELECT * FROM content_origins"), origins)
            self.assertTrue(core.installed(db))
            self.assertFalse(repair.migrate(db)["changed"])

    def test_new_book_skips_current_reviews_but_rechecks_changed_meanings(self):
        with sqlite3.connect(self.source) as db:
            original = families.inputs(db, book="Book")[0]
            db.execute(
                """INSERT INTO family_review_items
                (proposal_key,lexeme_id,source_snapshot,payload,model,status,created_at)
                VALUES('paid',3,?,'{}','fixture','pending','today')""",
                (json.dumps(original),),
            )
            for status in ["pending", "deferred", "rejected"]:
                db.execute("UPDATE family_review_items SET status=?", (status,))
                self.assertEqual(families.inputs(db, book="Book", skip_open=True), [])
            self.assertEqual(families.inputs(db, book="Book"), [original])
        result = self.run_audit(book="Book")
        self.assertEqual(result["total"], 0)
        self.assertFalse(self.calls)
        with sqlite3.connect(self.source) as db:
            db.execute("UPDATE senses SET meaning='take notes' WHERE id=3")
            self.assertEqual(len(families.inputs(db, book="Book", skip_open=True)), 1)

    def test_both_sides_of_new_cycle_and_wrong_prefix_stay_in_review(self):
        def provider(prompt, *args):
            result = self.provider(prompt, *args)
            if prompt.startswith(families.PROMPT):
                wid = json.loads(prompt.split("INPUT:\n")[1])["word"]["id"]
                if wid == 1:
                    result["parent_id"] = 2
                if wid == 4:
                    result.update(prefix="по-", branch="пописать")
            return result

        families.run(
            self.source,
            self.work,
            model="fixture-model",
            provider=provider,
            batch_size=1,
        )
        result = families.apply(
            self.source, self.work, self.root / "backups", confirmed=True
        )
        self.assertEqual(result["decisions"], {"pending": 3, "auto_applied": 1})
        with sqlite3.connect(self.source) as db:
            held = dict(
                db.execute(
                    "SELECT lexeme_id,reason FROM family_review_items WHERE status='pending'"
                )
            )
            self.assertIn("cycle", held[1])
            self.assertIn("cycle", held[2])
            self.assertIn("prefix", held[4])
            self.assertEqual(
                db.execute("SELECT lexeme_id FROM family_members").fetchall(), [(3,)]
            )
