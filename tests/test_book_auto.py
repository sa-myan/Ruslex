"""Book automation: retrospective workspaces, relationship verification, review triage."""
from __future__ import annotations
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from processing.book_pipeline import retrospective, advance, finalize
from processing.relations_book import _validate, _key, scan, proposals
from processing.review_auto import auto_keep_new_words
from processing.pronunciation_review import plan as pronunciation_plan
from processing.pronunciations import initialize as init_pronunciation
from processing.storage import write_database

SCHEMA = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class BookAutoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.live = self.root / "live.db"
        with sqlite3.connect(self.live) as db:
            db.executescript(SCHEMA.read_text(encoding="utf-8"))
            db.execute("INSERT INTO books(id,title,edition) VALUES(1,'Existing Book','2026')")
            db.execute("INSERT INTO pages(id,book_id,pdf_page,printed_page,markdown,source) "
                       "VALUES(1,1,1,1,'Мама читает книгу.','ocr')")
            db.execute("INSERT INTO lexemes(id,lemma,pos,entry_type,human_status,notes) "
                       "VALUES(1,'читать','VERB','word','kept','Human note')")
            db.execute("INSERT INTO senses(id,lexeme_id,meaning) VALUES(1,1,'read')")
            db.execute("INSERT INTO lexeme_pages(lexeme_id,page_id,surface,context,count) "
                       "VALUES(1,1,'читает','Мама читает книгу.',1)")
            db.commit()

    def test_retro_is_isolated_and_retains_human_data(self):
        with open(self.live, "rb") as f:
            before = f.read()
        output = retrospective(self.live, self.root / "retro", book="Existing Book")
        self.assertTrue(output["no_ocr_reimport"])
        self.assertEqual(output["pages_reused"], 1)
        self.assertEqual(self.live.read_bytes(), before)
        with sqlite3.connect(self.root / "retro" / "candidate.db") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pages").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT notes FROM lexemes WHERE id=1").fetchone()[0], "Human note")

    def test_retro_finalization_can_resume_after_promotion_without_repeating_aftercare(self):
        from unittest.mock import patch
        import processing.book_pipeline as pipeline
        target = self.root / "resume_retro"
        retrospective(self.live, target, book="Existing Book")
        (target / "book-run-settings.json").write_text(json.dumps({
            "book": "Existing Book", "model": "fake", "verify_model": "second",
            "expressions": True,
        }), encoding="utf-8")
        (target / "book_completion.json").write_text(json.dumps({
            "book": "Existing Book", "expressions_scanned": True,
            "relationships_completed": True, "constructions_completed": True,
        }), encoding="utf-8")
        (target / "enrichment_review.json").write_text(json.dumps({
            "statistics": {"already_enriched": True},
        }), encoding="utf-8")
        def fake_aftercare(*args, **kwargs):
            (target / "book_aftercare_completion.json").write_text(json.dumps({
                "book": "Existing Book", "all_stages_completed": True,
                "completed_stages": ["forms", "participles", "form_stress"],
            }), encoding="utf-8")
            return {"book": "Existing Book", "stages": {}}
        with patch("processing.constructions.initialize", return_value={"changed": False}) as initialize, patch(
            "processing.constructions.stage", return_value={"staged": 0}) as stage, patch(
            "processing.book_aftercare.run", side_effect=fake_aftercare) as aftercare:
            first = pipeline.finalize(self.live, target, self.root / "backups",
                                      confirmed=True, complete=True)
            self.assertIn("aftercare", first)
            self.assertTrue((target / "promotion.json").exists())
            self.assertTrue((target / "book_construction_completion.json").exists())
            second = pipeline.finalize(self.live, target, self.root / "backups",
                                       confirmed=True, complete=True)
            self.assertTrue(second["aftercare"]["already_completed"])
            self.assertEqual(initialize.call_count, 1)
            self.assertEqual(stage.call_count, 1)
            self.assertEqual(aftercare.call_count, 1)
        with sqlite3.connect(self.live) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_media_permission_failure_reuses_saved_promotion(self):
        from lexicon_core.repair import VERSION, migrate

        with sqlite3.connect(self.live) as db:
            migrate(db)
        target = self.root / "resume_media"
        retrospective(self.live, target, book="Existing Book")
        source = self.root / "book.zip"
        source.touch()
        fixtures = {
            "book-run-settings.json": {"book": "Existing Book"},
            "book_completion.json": {
                "book": "Existing Book", "expressions_scanned": True,
                "relationships_completed": True, "constructions_completed": True,
            },
            "quality_completion.json": {"version": VERSION},
            "book-import.json": {"book": "Existing Book", "ocr_source": str(source)},
            "enrichment_review.json": {},
        }
        for name, value in fixtures.items():
            (target / name).write_text(json.dumps(value), encoding="utf-8")
        with patch("processing.book_pipeline.promote", return_value={"promoted": True}) as promote, patch(
            "processing.source_media.attach",
            side_effect=[PermissionError("/media/.stage-test"), {"assets": 1}],
        ) as attach, patch("processing.constructions.initialize"), patch(
            "processing.constructions.stage", return_value={}
        ), patch("processing.book_aftercare.run", return_value={}):
            with self.assertRaises(PermissionError):
                finalize(self.live, target, self.root / "backups", confirmed=True, complete=True)
            checkpoint = target / "promotion.json"
            saved = checkpoint.read_bytes()
            self.assertFalse((target / "book_media_completion.json").exists())
            result = finalize(self.live, target, self.root / "backups", confirmed=True, complete=True)
            self.assertTrue(result["promoted"])
            self.assertEqual(checkpoint.read_bytes(), saved)
            self.assertEqual(promote.call_count, 1)
            self.assertEqual(attach.call_count, 2)
            self.assertEqual(json.loads((target / "book_media_completion.json").read_text()), {"assets": 1})

    def test_status_distinguishes_extraction_aftercare_and_headword_ai(self):
        from processing.book_status import status
        target = self.root / "status_retro"
        retrospective(self.live, target, book="Existing Book")
        initial = status(target, "Existing Book")
        self.assertFalse(initial["all_automatic_stages_complete"])
        (target / "book_completion.json").write_text(json.dumps({
            "book": "Existing Book", "expressions_scanned": True,
            "relationships_completed": True, "constructions_completed": True,
        }), encoding="utf-8")
        extraction = status(target, "Existing Book")
        self.assertTrue(extraction["all_extraction_scans_complete"])
        self.assertFalse(extraction["aftercare_complete"])
        (target / "book_aftercare_completion.json").write_text(json.dumps({
            "book": "Existing Book", "all_stages_completed": True,
        }), encoding="utf-8")
        morph = status(target, "Existing Book")
        self.assertTrue(morph["aftercare_complete"])
        self.assertEqual(morph["stages"]["headword_stress_yo"], "awaiting_ai")
        (target / "headword_ai_completion.json").write_text(json.dumps({
            "book": "Existing Book", "source_backed_only": True,
        }), encoding="utf-8")
        finished = status(target, "Existing Book")
        self.assertFalse(finished["all_automatic_stages_complete"])
        self.assertEqual(finished["stages"]["paronyms"], "awaiting_post_promotion")
        from processing import book_finish
        for filename in (book_finish.STRESS_SUGGESTIONS, book_finish.PARONYMS):
            (target / filename).write_text(json.dumps({"book": "Existing Book", "completed": True}))
        finished = status(target, "Existing Book")
        self.assertFalse(finished["all_automatic_stages_complete"])
        (target / book_finish.REFERENCES).write_text(json.dumps({"book": "Existing Book", "completed": True}))
        finished = status(target, "Existing Book")
        self.assertEqual(finished["stages"]["book_references"], "complete")
        self.assertTrue(finished["all_automatic_stages_complete"])
        self.assertEqual(finished["stages"]["paronyms"], "complete")
        self.assertEqual(finished["stages"]["inflected_form_stress"], "complete")

    def test_relationship_invalid_sense_cannot_be_admitted(self):
        with sqlite3.connect(self.live) as db:
            db.row_factory = sqlite3.Row
            from processing.relations_book import _eligible
            entries, known = _eligible(db, "Existing Book")
            self.assertEqual(len(entries), 1)
            bad = {"results": [{"id": 1, "relations": [{
                "type": "related", "target_lemma": "читать", "target_pos": "VERB",
                "source_sense_id": 999, "target_sense_id": None,
                "confidence": "high", "reason": "No evidence"}]}]}
            # Self-links do not survive into suggestions, even if a model proposes one.
            self.assertEqual(_validate(bad, entries, known)[0]["relations"], [])

    def test_relationship_scan_resume_handles_saved_links_without_target_pos(self):
        # The previous scanner wrote normalized records without target_pos,
        # then tried to validate them using the raw model-output schema.
        from processing.relations_book import _eligible
        with sqlite3.connect(self.live) as db:
            db.execute(
                "INSERT INTO lexemes(id,lemma,pos,entry_type,human_status) "
                "VALUES(2,'писать','VERB','word','kept')"
            )
            db.execute("INSERT INTO senses(id,lexeme_id,meaning) VALUES(2,2,'write')")
            db.commit()
            db.row_factory = sqlite3.Row
            entries, known = _eligible(db, "Existing Book")
        payload = {"results": [{"id": 1, "relations": [
            {"type": "related", "target_lemma": "писать", "target_pos": "VERB",
             "source_sense_id": 1, "target_sense_id": 2,
             "confidence": "high", "reason": "Different written activities"},
            {"type": "related", "target_lemma": "с.а.", "target_pos": "NOUN",
             "source_sense_id": None, "target_sense_id": None,
             "confidence": "high", "reason": "Malformed AI suggestion"},
        ]}]}
        validated = _validate(payload, entries, known)
        self.assertEqual(len(validated[0]["relations"]), 1)
        self.assertEqual(validated[0]["relations"][0]["target_pos"], "VERB")
        self.assertEqual(_validate({"results": validated}, entries, known), validated)

        # Recheck actual older saved files, without the newly added target_pos.
        legacy = json.loads(json.dumps(validated))
        del legacy[0]["relations"][0]["target_pos"]
        self.assertEqual(_validate({"results": legacy}, entries, known), validated)
        work = self.root / "relationship_scan"
        with patch("processing.relations_book.opencode", return_value=payload) as api:
            first = scan(self.live, work, book="Existing Book", model="fake",
                         reference=self.root / "reference.db", max_batches=1)
            self.assertEqual(first["remaining_batches"], 0)
            self.assertEqual(api.call_count, 1)
        saved_file = work / "batches" / "000001.json"
        saved = json.loads(saved_file.read_text(encoding="utf-8"))
        self.assertEqual(len(saved["first"][0]["relations"]), 1)
        del saved["first"][0]["relations"][0]["target_pos"]
        saved_file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        with patch("processing.relations_book.opencode") as api:
            resumed = scan(self.live, work, book="Existing Book", model="fake",
                           reference=self.root / "reference.db", max_batches=1,
                           workers=2)
            self.assertEqual(resumed["remaining_batches"], 0)
            self.assertEqual(resumed["new_batches"], 0)
            api.assert_not_called()
        report = proposals(self.live, work, reference=self.root / "reference.db")
        self.assertEqual(len(report["needs_review"]), 0)
        self.assertEqual(len(report["deferred"]), 1)
        self.assertEqual(report["deferred"][0]["target_lemma"], "писать")
        self.assertEqual(report["deferred"][0]["deferred_reason"], "generic_related_link")

    def test_relationship_saved_links_reject_changed_dictionary_id(self):
        from processing.relations_book import _eligible
        with sqlite3.connect(self.live) as db:
            db.execute(
                "INSERT INTO lexemes(id,lemma,pos,entry_type,human_status) "
                "VALUES(2,'писать','VERB','word','kept')"
            )
            db.row_factory = sqlite3.Row
            entries, known = _eligible(db, "Existing Book")
        old = {"results": [{"id": 1, "relations": [{
            "type": "related", "source_id": 1, "source_lemma": "читать",
            "target_id": 999, "target_lemma": "писать",
            "source_sense_id": None, "target_sense_id": None,
            "confidence": "high", "reason": "Invalid saved target ID",
        }]}]}
        with self.assertRaisesRegex(ValueError, "conflicts with scan snapshot"):
            _validate(old, entries, known)

    def test_incomplete_full_workflow_cannot_promote(self):
        retro = self.root / "retro"
        retrospective(self.live, retro, book="Existing Book")
        (retro / "book-run-settings.json").write_text(json.dumps({
            "book": "Existing Book", "model": "dummy", "verify_model": None,
            "expressions": True
        }), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "Full book stages"):
            finalize(self.live, retro, self.root / "backups", confirmed=True, complete=True)

    def test_pronunciation_source_backed_not_sent_to_review(self):
        init_pronunciation(self.live, self.root / "backups")
        with write_database(self.live) as db:
            db.execute(
                "INSERT INTO lexeme_pronunciations(lexeme_id,stressed,source,verification,created_at) "
                "VALUES(1,'чита́ть','openrussian','source_backed','2026')")
        summary = pronunciation_plan(self.live)
        self.assertEqual(summary["unresolved"], 0)


if __name__ == "__main__":
    unittest.main()
