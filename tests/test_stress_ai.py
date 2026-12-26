"""Offline, synthetic tests of AI pronunciation exception workflow.

No network calls; AI responses are patched and every database is disposable.
"""
from __future__ import annotations

import sqlite3
import tempfile
import io
from contextlib import redirect_stderr
import unittest
from pathlib import Path
from unittest.mock import patch

from processing.pronunciations import initialize
from processing.stress_ai import analyze, plan, apply, automatic_reasons, validate, evidence, parse_approval_ids, preview_approvals


class StressAITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.live = self.root / "lexicon.db"
        self.reference = self.root / "reference.db"
        self.work = self.root / "work"
        self.backups = self.root / "backups"
        self.work.mkdir()
        with sqlite3.connect(self.live) as db:
            db.executescript("""
                PRAGMA foreign_keys=ON;
                CREATE TABLE lexemes(
                    id INTEGER PRIMARY KEY, lemma TEXT, pos TEXT,
                    entry_type TEXT, human_status TEXT
                );
                CREATE TABLE senses(
                    id INTEGER PRIMARY KEY, lexeme_id INTEGER REFERENCES lexemes(id),
                    meaning TEXT, active INTEGER DEFAULT 1
                );
                INSERT INTO lexemes VALUES(1,'писать','VERB','word','kept');
                INSERT INTO senses VALUES(4,1,'to write',1);
                INSERT INTO lexemes VALUES(2,'пропуск','NOUN','word','hidden');
                INSERT INTO senses VALUES(5,2,'pass',1);
                INSERT INTO lexemes VALUES(3,'лекарство','NOUN','word','kept');
                INSERT INTO senses VALUES(6,3,'medicine',1);
                CREATE TABLE books(id INTEGER PRIMARY KEY,title TEXT,edition TEXT);
                CREATE TABLE pages(id INTEGER PRIMARY KEY,book_id INTEGER);
                CREATE TABLE lexeme_pages(
                    lexeme_id INTEGER, page_id INTEGER, context TEXT,
                    count INTEGER
                );
                INSERT INTO books VALUES(7,'Test Book','2026');
                INSERT INTO pages VALUES(8,7);
                INSERT INTO lexeme_pages VALUES(
                    1,8,'Я хочу писать письмо своему старому другу.',2
                );
            """)
        with sqlite3.connect(self.reference) as db:
            db.executescript("""
                CREATE TABLE words(id TEXT,bare TEXT,accented TEXT,type TEXT,rank TEXT,level TEXT);
                CREATE TABLE translations(id TEXT,lang TEXT,word_id TEXT,tl TEXT);
                INSERT INTO words VALUES('10','писать','писа''ть','verb','','');
                INSERT INTO words VALUES('20','писать','пи''сать','verb','','');
                INSERT INTO words VALUES('30','пропуск','про''пуск','noun','','');
                INSERT INTO words VALUES('40','лекарство','ле''карство','noun','','');
                INSERT INTO words VALUES('50','лекарство','лека''рство','noun','','');
                INSERT INTO translations VALUES('1','en','10','write');
                INSERT INTO translations VALUES('2','en','20','urinate');
                INSERT INTO translations VALUES('3','en','40','medicine');
                INSERT INTO translations VALUES('4','en','50','medicine');
            """)
            # SQLite concatenation above uses adjacent SQL string literals,
            # but spelling of source accents is set explicitly for clarity.
            db.execute("UPDATE words SET accented=? WHERE id='10'", ("писа'ть",))
            db.execute("UPDATE words SET accented=? WHERE id='20'", ("пи'сать",))
            db.execute("UPDATE words SET accented=? WHERE id='30'", ("про'пуск",))
            db.execute("UPDATE words SET accented=? WHERE id='40'", ("ле'карство",))
            db.execute("UPDATE words SET accented=? WHERE id='50'", ("лека'рство",))
        initialize(self.live, self.backups)

    def vote(self, word_id, reading, reference_id, senses, *, action="select", confidence="high"):
        return {"results": [{"id": word_id, "action": action,
                            "reading": reading, "reference_id": reference_id,
                            "sense_ids": senses, "confidence": confidence,
                            "reason": "Reference gloss supports existing sense"}]}

    def test_parallel_stress_batches_keep_primary_and_verifier_scopes_separate(self):
        import json
        import threading
        gate = threading.Barrier(2, timeout=5)
        votes = {1: self.vote(1, "писа́ть", "10", [4]),
                 3: self.vote(3, "лека́рство", "50", [6])}
        seen = []
        before = self.live.read_bytes()
        def provider(prompt, model, *args):
            batch, _ = json.JSONDecoder().raw_decode(prompt.split("INPUT:\n", 1)[1])
            wid = batch[0]["id"]
            if model == "primary/model":
                gate.wait()
            seen.append((wid, model))
            return votes[wid]
        with patch("processing.stress_ai.opencode", side_effect=provider):
            res = analyze(self.live, self.reference, self.work, name="parallel", model="primary/model",
                          verify_model="verifier/model", batch_size=1, workers=2)
        self.assertEqual(res["pending"], 0)
        self.assertEqual(sorted(seen), [(1,"primary/model"), (1,"verifier/model"),
                                        (3,"primary/model"), (3,"verifier/model")])
        self.assertEqual(self.live.read_bytes(), before)
        with patch("processing.stress_ai.opencode", side_effect=AssertionError("Replayed paid batch")):
            self.assertEqual(analyze(self.live, self.reference, self.work, name="parallel",
                model="primary/model", verify_model="verifier/model", batch_size=1, workers=3)["new_batches"], 0)

    def test_auto_apply_one_meaning_distinct_homograph(self):
        before_headwords = self.live.read_bytes()
        first = self.vote(1, "писа́ть", "10", [4])
        with patch("processing.stress_ai.opencode", side_effect=[first, first]) as model:
            output = analyze(self.live, self.reference, self.work, name="trial",
                             model="provider/model-a", verify_model="provider/model-b",
                             batch_size=1, max_batches=1)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(output["completed"], 1)
        self.assertEqual(output["auto_eligible"], 1)
        plan_result = plan(self.live, self.reference, self.work, "trial")
        self.assertEqual(plan_result["auto_eligible"], 1)
        result = apply(self.live, self.reference, self.work, self.backups, "trial")
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(result["data_mutation"], "pronunciations_inserted")
        with sqlite3.connect(self.live) as db:
            self.assertEqual(db.execute(
                "SELECT stressed,reference_id FROM lexeme_pronunciations"
            ).fetchall(), [("писа́ть", "10")])
            self.assertEqual(db.execute(
                "SELECT sense_id FROM sense_pronunciations"
            ).fetchone()[0], 4)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM lexemes").fetchone()[0], 3)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertNotEqual(before_headwords, self.live.read_bytes())
        self.assertTrue(list(self.backups.glob("before-stress-ai-headwords-*.db")))

    def test_book_finish_stages_unresolved_before_verified_readings_change_evidence(self):
        from processing import book_finish, book_stress, book_stress_suggestions
        from processing.storage import atomic_json
        with sqlite3.connect(self.live) as db:
            db.execute("""INSERT INTO lexeme_pages VALUES(
                3,8,'Мне нужно лекарство для моего друга.',1)""")
        for filename, record in {
            "book-run-settings.json": {"book": "Test Book", "model": "provider/model-a",
                                        "verify_model": "provider/model-b"},
            "book_completion.json": {"book": "Test Book", "expressions_scanned": True,
                                     "relationships_completed": True, "constructions_completed": True},
            "promotion.json": {"promoted": True},
            "book_aftercare_completion.json": {"book": "Test Book", "all_stages_completed": True},
        }.items():
            atomic_json(self.work / filename, record)
        book_finish.enroll(self.work, "Test Book")
        first = self.vote(1, "писа́ть", "10", [4])
        second = self.vote(3, "лека́рство", "50", [6])
        response = {"results": first["results"] + second["results"]}
        with patch("processing.stress_ai.opencode", return_value=response) as provider:
            book_stress.run(self.live, self.reference, self.work)
            self.assertEqual(provider.call_count, 2)
        batches = {p: p.read_bytes() for p in (self.work / "stress_ai" / "headwords" / "batches").glob("*.json")}
        def verified_apply(*args, **kwargs):
            # Advisory suggestions must be staged *before* any verified readings.
            with sqlite3.connect(self.live) as db:
                self.assertEqual(db.execute("SELECT lexeme_id FROM pronunciation_ai_suggestions").fetchall(), [(3,)])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM lexeme_pronunciations").fetchone()[0], 0)
            return apply(*args, **kwargs)
        with patch("processing.book_stress.stress_ai.apply", side_effect=verified_apply) as ai_apply, patch(
                "processing.book_stress.apply_form_stress", side_effect=[RuntimeError("interrupted"), {"inserted": 0}]), patch(
                "processing.stress_ai.opencode", side_effect=AssertionError("Unexpected new model call")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                book_stress.apply(self.live, self.reference, self.work, self.backups, confirmed=True)
            self.assertTrue((self.work / book_finish.STRESS_SUGGESTIONS).is_file())
            result = book_stress.apply(self.live, self.reference, self.work, self.backups, confirmed=True)
            self.assertEqual(result["pronunciations_inserted"], 1)
            self.assertEqual(ai_apply.call_count, 1)
            self.assertTrue(book_stress_suggestions.preview(
                self.live, self.reference, self.work)["already_staged"])
        self.assertEqual({p: p.read_bytes() for p in batches}, batches)
        with sqlite3.connect(self.live) as db:
            self.assertEqual(db.execute("SELECT lexeme_id FROM lexeme_pronunciations").fetchall(), [(1,)])
            self.assertEqual(db.execute("SELECT lexeme_id FROM pronunciation_ai_suggestions").fetchall(), [(3,)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_invalid_model_json_is_retried_without_losing_work(self):
        good = self.vote(1, "писа́ть", "10", [4])
        malformed = {"results": [{"id": 1, "action": "select"}]}
        with patch("processing.stress_ai.opencode", side_effect=[malformed, good]) as model:
            outcome = analyze(self.live, self.reference, self.work, name="repair",
                              model="provider/model-a", batch_size=1, max_batches=1)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(outcome["completed"], 1)
        self.assertEqual(outcome["auto_eligible"], 0)
        review = plan(self.live, self.reference, self.work, "repair")["review_preview"]
        self.assertEqual(len(review), 1)
        self.assertEqual(review[0]["evidence_hash"], evidence(
            self.live, self.reference, self.work)[0][0]["evidence_hash"])
        rejected = list((self.work / "stress_ai" / "repair" / "rejected").glob("*.json"))
        self.assertEqual(len(rejected), 1)
        self.assertEqual(apply(self.live, self.reference, self.work,
                               self.backups, "repair")["inserted"], 0)

    def test_failed_provider_run_can_switch_model_when_no_batches_exist(self):
        with patch("processing.stress_ai.opencode",
                   side_effect=RuntimeError("Model unavailable")):
            with self.assertRaisesRegex(RuntimeError, "Model unavailable"):
                analyze(self.live, self.reference, self.work, name="no_route",
                        model="provider/not-available", batch_size=1,
                        max_batches=1)
        root = self.work / "stress_ai" / "no_route"
        self.assertTrue((root / "manifest.json").exists())
        self.assertFalse(list((root / "batches").glob("*.json")))
        correct = self.vote(1, "писа́ть", "10", [4])
        with patch("processing.stress_ai.opencode", return_value=correct):
            result = analyze(self.live, self.reference, self.work,
                             name="no_route", model="provider/available",
                             batch_size=1, max_batches=1)
        self.assertEqual(result["completed"], 1)
        self.assertEqual(result["auto_eligible"], 0)
        import json
        self.assertEqual(json.loads(
            (root / "manifest.json").read_text(encoding="utf-8")
        )["model"], "provider/available")

    def test_conflicting_run_reports_exact_setting_without_deleting_batches(self):
        first = self.vote(1, "писа́ть", "10", [4])
        with patch("processing.stress_ai.opencode", return_value=first):
            analyze(self.live, self.reference, self.work, name="settings",
                    model="provider/model-a", batch_size=1, max_batches=1)
        batch_files = list((self.work / "stress_ai" / "settings" / "batches").glob("*.json"))
        self.assertEqual(len(batch_files), 1)
        original = batch_files[0].read_bytes()
        with self.assertRaisesRegex(RuntimeError, "batch_size: saved=1, requested=4"):
            analyze(self.live, self.reference, self.work, name="settings",
                    model="provider/model-a", batch_size=4, dry_run=True)
        self.assertEqual(batch_files[0].read_bytes(), original)

    def test_stress_progress_tracks_new_batch_and_resumption(self):
        first = self.vote(1, "писа́ть", "10", [4])
        logs = io.StringIO()
        with patch("processing.stress_ai.opencode", return_value=first):
            with redirect_stderr(logs):
                part = analyze(self.live, self.reference, self.work,
                               name="progress", model="provider/model-a",
                               batch_size=1, max_batches=1)
        self.assertEqual(part["completed"], 1)
        self.assertIn("start: 0/2", logs.getvalue())
        self.assertIn("saved: 1/2", logs.getvalue())
        self.assertIn("paused: 1/2", logs.getvalue())
        logs = io.StringIO()
        second = self.vote(3, "лека́рство", "50", [6])
        with patch("processing.stress_ai.opencode", return_value=second):
            with redirect_stderr(logs):
                resumed = analyze(self.live, self.reference, self.work,
                                  name="progress", model="provider/model-a",
                                  batch_size=1, max_batches=1)
        self.assertEqual(resumed["completed"], 2)
        self.assertIn("resuming 1 completed", logs.getvalue())
        self.assertIn("complete: 2/2", logs.getvalue())

    def test_read_only_approval_preflight_is_exact_and_rejects_invalid_ids(self):
        vote = self.vote(1, "писа́ть", "10", [4])
        with patch("processing.stress_ai.opencode", return_value=vote):
            analyze(self.live, self.reference, self.work,
                    name="preflight", book="Test Book",
                    model="provider/model-a", batch_size=1)
        before = self.live.read_bytes()
        preview = preview_approvals(self.live, self.reference, self.work,
                                    "preflight", {1})
        self.assertEqual(preview["selected_count"], 1)
        self.assertEqual(preview["source_backed_count"], 1)
        self.assertEqual(preview["unsourced_human_approval_count"], 0)
        self.assertEqual(preview["selected"][0]["id"], 1)
        self.assertEqual(preview["data_mutation"], "none")
        self.assertEqual(self.live.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "not actionable"):
            preview_approvals(self.live, self.reference, self.work,
                              "preflight", {999})

    def test_explicit_approval_of_validated_single_model_reference_choice(self):
        first = self.vote(1, "писа́ть", "10", [4])
        with patch("processing.stress_ai.opencode", return_value=first):
            analyze(self.live, self.reference, self.work, name="approve_source",
                    model="provider/model-a", batch_size=1, max_batches=1,
                    book="Test Book")
        result = plan(self.live, self.reference, self.work, "approve_source")
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(result["manual_approvable"][0]["id"], 1)
        done = apply(self.live, self.reference, self.work, self.backups,
                     "approve_source", approved_ids={1})
        self.assertEqual(done["inserted"], 1)
        self.assertEqual(done["manually_approved"], 1)
        with sqlite3.connect(self.live) as db:
            self.assertEqual(db.execute(
                "SELECT stressed,source,reference_id,verification "
                "FROM lexeme_pronunciations"
            ).fetchone(), ("писа́ть", "openrussian", "10", "verified"))

    def test_unreferenced_suggestion_requires_explicit_approval(self):
        with sqlite3.connect(self.live) as db:
            db.execute("INSERT INTO lexemes VALUES(4,'фонетика','NOUN','word','kept')")
            db.execute("INSERT INTO senses VALUES(7,4,'phonetics',1)")
        votes = [
            self.vote(1, "писа́ть", "10", [4]),
            self.vote(3, "лека́рство", "50", [6], action="select"),
            self.vote(4, "фонети́ка", "", [7], action="suggest"),
        ]
        with patch("processing.stress_ai.opencode", side_effect=votes):
            analyze(self.live, self.reference, self.work, name="suggestion",
                    model="provider/model-a", batch_size=1)
        preview = plan(self.live, self.reference, self.work, "suggestion")
        self.assertEqual(preview["remaining"], 0)
        self.assertEqual(preview["auto_eligible"], 0)
        self.assertEqual(apply(self.live, self.reference, self.work,
                               self.backups, "suggestion")["inserted"], 0)
        with self.assertRaisesRegex(ValueError, "not actionable"):
            apply(self.live, self.reference, self.work, self.backups,
                  "suggestion", approved_ids={999})
        result = apply(self.live, self.reference, self.work, self.backups,
                       "suggestion", approved_ids={4})
        self.assertEqual(result["inserted"], 1)
        with sqlite3.connect(self.live) as db:
            self.assertEqual(db.execute(
                "SELECT stressed,source,reference_id,verification "
                "FROM lexeme_pronunciations WHERE lexeme_id=4"
            ).fetchone(), ("фонети́ка", "manual", "", "verified"))
            self.assertEqual(db.execute(
                "SELECT sense_id FROM sense_pronunciations"
            ).fetchone()[0], 7)

    def test_reject_partial_run_manual_approvals(self):
        first = self.vote(1, "писа́ть", "10", [4])
        with patch("processing.stress_ai.opencode", return_value=first):
            analyze(self.live, self.reference, self.work, name="partial",
                    model="provider/model-a", batch_size=1, max_batches=1)
        with self.assertRaisesRegex(RuntimeError, "Finish the AI analysis"):
            apply(self.live, self.reference, self.work, self.backups,
                  "partial", approved_ids={1})
        self.assertEqual(list(self.backups.glob("before-stress-ai-headwords-*.db")), [])

    def test_approval_id_parser_is_strict(self):
        self.assertEqual(parse_approval_ids(" 1, 23 "), {1, 23})
        self.assertEqual(parse_approval_ids(""), set())
        for invalid in ("0", "1,1", "a", "1,abc", "1,,2", "-1"):
            with self.subTest(value=invalid):
                with self.assertRaises(ValueError):
                    parse_approval_ids(invalid)

    def test_missing_verifier_never_auto_applies(self):
        first = self.vote(1, "писа́ть", "10", [4])
        with patch("processing.stress_ai.opencode", return_value=first):
            result = analyze(self.live, self.reference, self.work, name="solo",
                             model="provider/model-a", max_batches=1, batch_size=1)
        self.assertEqual(result["auto_eligible"], 0)
        self.assertEqual(apply(self.live, self.reference, self.work,
                               self.backups, "solo")["inserted"], 0)

    def test_altered_or_invented_readings_are_rejected(self):
        cases, _ = evidence(self.live, self.reference, self.work)
        case = next(c for c in cases if c["lemma"] == "писать")
        with self.assertRaises(ValueError):
            validate(self.vote(1, "пи́сать", "10", [4]), [case])
        with self.assertRaises(ValueError):
            validate(self.vote(1, "писа́ть", "404", [4]), [case])
        with self.assertRaises(ValueError):
            validate(self.vote(1, "писа́ть", "10", [9999]), [case])

    def test_shared_meaning_variants_are_never_auto_applied(self):
        cases, _ = evidence(self.live, self.reference, self.work)
        case = next(c for c in cases if c["lemma"] == "лекарство")
        vote = {"action": "select", "confidence": "high",
                "reading": "ле́карство", "reference_id": "40", "sense_ids": [6]}
        self.assertIn("overlapping_meanings_or_pronunciation_variants",
                      automatic_reasons(case, vote, vote))

    def test_book_scope_only_sends_attested_unresolved_words(self):
        cases, _ = evidence(self.live, self.reference, self.work,
                            book="Test Book")
        self.assertEqual([c["id"] for c in cases], [1])
        self.assertTrue(cases[0]["contexts"])
        with patch("processing.stress_ai.opencode") as model:
            output = analyze(self.live, self.reference, self.work, name="book",
                             book="Test Book", model="provider/model-a",
                             dry_run=True)
        model.assert_not_called()
        self.assertEqual(output["cases"], 1)
        self.assertEqual(output["next_batch"], [1])

    def test_new_book_scope_includes_import_refs_and_old_checkpoint_keeps_its_scope(self):
        first = self.vote(1, "писа́ть", "10", [4])
        with patch("processing.stress_ai.opencode", return_value=first):
            analyze(self.live, self.reference, self.work, name="original-book",
                    book="Test Book", model="provider/model-a", batch_size=1)
        original = (self.work / "stress_ai/original-book/manifest.json").read_bytes()
        with sqlite3.connect(self.live) as db:
            db.executescript("""CREATE TABLE lexeme_book_refs(lexeme_id INTEGER,page_id INTEGER);
                INSERT INTO lexeme_book_refs VALUES(1,8),(3,8);""")
        cases, _ = evidence(self.live, self.reference, self.work, book="Test Book")
        self.assertEqual([case["id"] for case in cases], [1, 3])
        self.assertEqual(cases[1]["contexts"], [])
        with patch("processing.stress_ai.opencode") as model:
            resumed = analyze(self.live, self.reference, self.work, name="original-book",
                              book="Test Book", model="provider/model-a", batch_size=1)
        model.assert_not_called()
        self.assertEqual(resumed["cases"], 1)
        self.assertEqual(plan(self.live, self.reference, self.work, "original-book")["total_cases"], 1)
        self.assertEqual((self.work / "stress_ai/original-book/manifest.json").read_bytes(), original)

    def test_evidence_excludes_hidden_entries(self):
        cases, _ = evidence(self.live, self.reference, self.work)
        self.assertEqual({c["id"] for c in cases}, {1, 3})

    def test_stale_run_rejected_after_manual_edit(self):
        first = self.vote(1, "писа́ть", "10", [4])
        with patch("processing.stress_ai.opencode", side_effect=[first, first]):
            analyze(self.live, self.reference, self.work, name="stale",
                    model="provider/model-a", verify_model="provider/model-b",
                    batch_size=1, max_batches=1)
        with sqlite3.connect(self.live) as db:
            db.execute("UPDATE senses SET meaning='to paint' WHERE id=4")
        with self.assertRaises(RuntimeError):
            plan(self.live, self.reference, self.work, "stale")


if __name__ == "__main__":
    unittest.main()
