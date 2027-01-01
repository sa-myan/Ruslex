"""Read-only relation triage, backed-up apply, and evidence-gated review tests."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from processing.book_relation_triage import preview, apply
from processing.book_pipeline import retrospective
from processing.relations_book import scan
from processing.storage import atomic_json

SCHEMA = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class BookRelationTriageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.live = self.root / "live.db"
        self.reference = self.root / "missing_reference.db"
        with sqlite3.connect(self.live) as db:
            db.executescript(SCHEMA.read_text(encoding="utf-8"))
            db.execute("INSERT INTO books(id,title,edition) VALUES(1,'Book Two','')")
            db.execute("INSERT INTO pages(id,book_id,pdf_page,printed_page,markdown,source) "
                       "VALUES(1,1,3,3,'Читать и писать.','ocr')")
            db.execute("INSERT INTO lexemes(id,lemma,pos,entry_type,human_status) "
                       "VALUES(1,'читать','VERB','word','kept')")
            db.execute("INSERT INTO lexemes(id,lemma,pos,entry_type,human_status) "
                       "VALUES(2,'писать','VERB','word','kept')")
            db.execute("INSERT INTO senses(id,lexeme_id,meaning) VALUES(1,1,'read')")
            db.execute("INSERT INTO senses(id,lexeme_id,meaning) VALUES(2,2,'write')")
            db.execute("INSERT INTO lexeme_pages(lexeme_id,page_id,surface,context,count) "
                       "VALUES(1,1,'читать','Читать и писать.',1)")
        self.work = self.root / "book2_retro"
        retrospective(self.live, self.work, book="Book Two")
        fake = {"results": [{"id": 1, "relations": [
            {"type": "related", "target_lemma": "писать", "target_pos": "VERB",
             "source_sense_id": None, "target_sense_id": None,
             "confidence": "high", "reason": "Both use written language"},
            {"type": "synonym", "target_lemma": "писать", "target_pos": "VERB",
             "source_sense_id": None, "target_sense_id": None,
             "confidence": "high", "reason": "Not actually synonymous"},
            {"type": "antonym", "target_lemma": "писать", "target_pos": "VERB",
             "source_sense_id": 1, "target_sense_id": 2,
             "confidence": "high", "reason": "Potential opposition in a context"},
        ]}]}
        with patch("processing.relations_book.opencode", return_value=fake):
            scan(self.work / "candidate.db", self.work / "relationships",
                 book="Book Two", model="mock", reference=self.reference)
        atomic_json(self.work / "book_completion.json", {
            "book": "Book Two", "expressions_scanned": True,
            "relationships_completed": True, "constructions_completed": True,
            "relationship_review": 3, "relationship_auto": 0,
        })
        atomic_json(self.work / "book_relationships_review.json", {
            "book": "Book Two", "auto": [],
            "needs_review": [{"legacy": index} for index in range(3)],
        })

    def test_preview_read_only_and_preserves_all_ai_results(self):
        before = {p.name: p.read_bytes() for p in (
            self.work / "candidate.db",
            self.work / "book_relationships_review.json",
            self.work / "book_completion.json",
        )}
        with patch("processing.relations_book.opencode") as model:
            result = preview(self.work, self.reference)
            model.assert_not_called()
        self.assertEqual(result["previous"]["manual_review"], 3)
        self.assertEqual(result["proposed"]["manual_review"], 1)
        self.assertEqual(result["proposed"]["deferred_for_audit"], 2)
        for name, original in before.items():
            self.assertEqual((self.work / name).read_bytes(), original)

    def test_apply_preserves_originals_updates_counts_without_live_write(self):
        self.assertRaises(ValueError, apply, self.work, self.reference, confirmed=False)
        live_before = self.live.read_bytes()
        preview(self.work, self.reference)
        with patch("processing.relations_book.opencode") as model:
            result = apply(self.work, self.reference, confirmed=True)
            model.assert_not_called()
        self.assertTrue(result["applied"])
        self.assertEqual(self.live.read_bytes(), live_before)
        revised = json.loads((self.work / "book_relationships_review.json").read_text())
        self.assertEqual(len(revised["needs_review"]), 1)
        self.assertEqual(len(revised["deferred"]), 2)
        old = json.loads((self.work / "relationship_triage_original" /
                          "book_relationships_review.json").read_text())
        self.assertEqual(len(old["needs_review"]), 3)
        status = json.loads((self.work / "book_completion.json").read_text())
        self.assertEqual(status["relationship_review"], 1)
        self.assertEqual(status["relationship_deferred"], 2)
        with self.assertRaisesRegex(RuntimeError, "backup already exists"):
            apply(self.work, self.reference, confirmed=True)

    def test_cannot_mutate_after_promotion(self):
        atomic_json(self.work / "promotion.json", {"promoted": True})
        with self.assertRaisesRegex(RuntimeError, "promoted workspace"):
            preview(self.work, self.reference)


if __name__ == "__main__":
    unittest.main()
