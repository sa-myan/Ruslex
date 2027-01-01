"""Post-book stress pipeline guards, using disposable workspaces and no AI network."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from processing.book_stress import run, plan, apply

SCHEMA = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class BookStressTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = self.root / "lexicon.db"
        self.reference = self.root / "openrussian.db"
        self.reference.write_bytes(b"reference placeholder")
        self.backups = self.root / "backups"
        self.work = self.root / "workspace"
        self.work.mkdir()
        with sqlite3.connect(self.live) as db:
            db.executescript(SCHEMA.read_text(encoding="utf-8"))
            db.execute("INSERT INTO books(title,edition) VALUES('Test Book','')")
        (self.work / "book-run-settings.json").write_text(json.dumps({
            "book": "Test Book", "model": "provider/model-a",
            "verify_model": "provider/model-b", "expressions": True,
        }))
        (self.work / "book_completion.json").write_text(json.dumps({
            "book": "Test Book", "expressions_scanned": True,
            "relationships_completed": True, "constructions_completed": True,
        }))
        (self.work / "promotion.json").write_text(json.dumps({
            "promoted": True
        }))
        (self.work / "book_aftercare_completion.json").write_text(json.dumps({
            "book": "Test Book", "all_stages_completed": True,
        }))

    def test_preconditions_and_no_network_run_mutation(self):
        with self.assertRaisesRegex(RuntimeError, "aftercare"):
            run(self.live, self.reference, self.work)
        with patch("processing.book_stress.pronunciation_installed", return_value=True):
            with patch("processing.book_stress.stress_ai.analyze",
                       return_value={"pending": 1, "completed": 0}) as analyze:
                before = self.live.read_bytes()
                outcome = run(self.live, self.reference, self.work,
                              max_batches=2, timeout=99, executable="mock")
                self.assertEqual(self.live.read_bytes(), before)
                self.assertEqual(outcome["live_mutation"], "none")
                self.assertEqual(outcome["next_step"], "Resume book-stress-run")
                self.assertEqual(analyze.call_args.kwargs["book"], "Test Book")
                self.assertEqual(analyze.call_args.kwargs["verify_model"], "provider/model-b")
                self.assertEqual(analyze.call_args.kwargs["max_batches"], 2)
        self.assertFalse((self.work / "headword_ai_completion.json").exists())

    def test_partial_analysis_is_not_applied(self):
        with patch("processing.book_stress.pronunciation_installed", return_value=True):
            with patch("processing.book_stress.stress_ai.plan", return_value={
                "book": "Test Book", "remaining": 1,
            }):
                with self.assertRaisesRegex(RuntimeError, "Finish all"):
                    apply(self.live, self.reference, self.work, self.backups,
                          confirmed=True)
        self.assertFalse((self.work / "headword_ai_completion.json").exists())

    def test_full_application_is_recorded_and_idempotent(self):
        with patch("processing.book_stress.pronunciation_installed", return_value=True):
            with patch("processing.book_stress.stress_ai.plan", return_value={
                "book": "Test Book", "remaining": 0, "total_cases": 3,
                "auto_eligible": 2, "review_required": 1,
            }), patch("processing.book_stress.stress_ai.apply",
                      return_value={"inserted": 2}) as ai_apply, patch(
                          "processing.book_stress.apply_form_stress",
                          return_value={"inserted": 5}) as forms:
                result = apply(self.live, self.reference, self.work, self.backups,
                               confirmed=True)
                self.assertEqual(result["pronunciations_inserted"], 2)
                self.assertEqual(result["inflected_readings_added"], 5)
                self.assertEqual(result["manual_exceptions"], 1)
                again = apply(self.live, self.reference, self.work, self.backups,
                              confirmed=True)
                self.assertTrue(again["already_completed"])
                ai_apply.assert_called_once()
                forms.assert_called_once()
        with patch("processing.book_stress.pronunciation_installed", return_value=True):
            self.assertTrue(plan(self.live, self.reference, self.work)["already_completed"])

    def test_crash_after_headwords_retries_only_form_stress(self):
        with patch("processing.book_stress.pronunciation_installed", return_value=True):
            with patch("processing.book_stress.stress_ai.plan", return_value={
                "book": "Test Book", "remaining": 0, "total_cases": 1,
                "auto_eligible": 1, "review_required": 0,
            }), patch("processing.book_stress.stress_ai.apply",
                      return_value={"inserted": 1}) as ai_apply, patch(
                          "processing.book_stress.apply_form_stress",
                          side_effect=[RuntimeError("Interrupted form stress"),
                                       {"inserted": 7}]) as forms:
                with self.assertRaisesRegex(RuntimeError, "Interrupted"):
                    apply(self.live, self.reference, self.work, self.backups,
                          confirmed=True)
                self.assertTrue((self.work / "headword_ai_applied.json").exists())
                self.assertFalse((self.work / "headword_ai_completion.json").exists())
                self.assertTrue(plan(self.live, self.reference, self.work)["headwords_applied"])
                self.assertTrue(run(self.live, self.reference, self.work)["headwords_applied"])
                result = apply(self.live, self.reference, self.work, self.backups,
                               confirmed=True)
                self.assertEqual(result["pronunciations_inserted"], 1)
                self.assertEqual(result["inflected_readings_added"], 7)
                ai_apply.assert_called_once()
                self.assertEqual(forms.call_count, 2)

    def test_missing_verifier_is_flagged_not_auto_approved(self):
        settings = self.work / "book-run-settings.json"
        value = json.loads(settings.read_text())
        value["verify_model"] = None
        settings.write_text(json.dumps(value))
        with patch("processing.book_stress.pronunciation_installed", return_value=True):
            with patch("processing.book_stress.stress_ai.analyze",
                       return_value={"pending": 0}):
                answer = run(self.live, self.reference, self.work)
        self.assertTrue(answer["requires_independent_verifier_for_automatic_approval"])

    def test_requires_explicit_confirmation(self):
        with self.assertRaisesRegex(ValueError, "confirm"):
            apply(self.live, self.reference, self.work, self.backups,
                  confirmed=False)


if __name__ == "__main__":
    unittest.main()
