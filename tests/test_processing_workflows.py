"""Safety tests for the new VPS-only OCR and append-only promotion workflow."""
from __future__ import annotations

import json
import io
import sqlite3
import tempfile
import zipfile
from contextlib import closing, redirect_stderr
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

from processing.forms import apply_decisions, review_batch
from processing.book_status import status as book_status
from processing.book_pipeline import start as start_book, advance as advance_book, finalize as finalize_book
from processing.ocr import import_book, input_pages, inspect, tokenize, parse_forms
from processing.lexical_pos import canonical_pos, suspicious_identity
from processing.forms import reopen_excluded, review_batch
from processing.promotion import create_workspace, plan, promote
from processing.storage import write_database

SCHEMA = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class FakeMorph:
    def parse(self, form):
        lemma = {"книги": "книга", "дом": "дом", "мама": "мама"}.get(form, form)
        return [SimpleNamespace(normal_form=lemma, tag=SimpleNamespace(POS="NOUN"),
                                is_known=True)]


class ProcessingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.live = self.root / "live.db"
        db = sqlite3.connect(self.live)
        db.executescript(SCHEMA.read_text())
        db.execute("INSERT INTO lexemes(lemma,pos,human_status,notes) VALUES('дом','NOUN','kept','manual note')")
        db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(1,'house')")
        db.commit()
        db.close()
        self.workspace = self.root / "new_book"
        create_workspace(self.live, self.workspace)
        self.ocr = self.root / "page-1.md"
        self.ocr.write_text("Мама читает книги. Дом большой. Мама любит книги.", encoding="utf-8")

    def import_page(self):
        with write_database(self.workspace / "candidate.db") as db:
            return import_book(db, title="Book Two", edition="2026", source=self.ocr,
                               first=1, last=1, analyzer=FakeMorph())

    def test_lexical_pos_separates_source_form_from_headword(self):
        from types import SimpleNamespace as NS

        def parse(lemma, pos):
            return NS(normal_form=lemma, tag=NS(POS=pos), is_known=True)

        class Morph:
            def parse(self, text):
                options = {
                    "отработанный": [parse("отработать", "PRTF")],
                    "отработано": [parse("отработать", "PRTS")],
                    "отработав": [parse("отработать", "GRND")],
                    "отработать": [parse("отработать", "INFN")],
                    "рад": [parse("рад", "ADJS")],
                    "рада": [parse("рад", "ADJS")],
                    "готов": [parse("готовый", "ADJS")],
                    "готовый": [parse("готовый", "ADJF")],
                    "неизученное": [parse("неизученный", "PRTF")],
                    "неизученный": [parse("неизученный", "PRTF")],
                }
                return options[text]

        morph = Morph()
        for surface, observed in (
            ("отработанный", "PRTF"), ("отработано", "PRTS"),
            ("отработав", "GRND"),
        ):
            with self.subTest(surface=surface):
                candidates = parse_forms(surface, morph)
                self.assertIn(
                    ("отработать", "VERB", observed),
                    {(c["lemma"], c["pos"], c["form_pos"]) for c in candidates}
                )
                self.assertFalse(any(
                    c["lemma"] == "отработать" and c["pos"] in {"PRTF","PRTS","GRND"}
                    for c in candidates
                ))
        self.assertEqual(
            [(c["lemma"], c["pos"]) for c in parse_forms("рад", morph)],
            [("рад", "ADJS")])
        self.assertEqual(
            [(c["lemma"], c["pos"]) for c in parse_forms("рада", morph)],
            [("рад", "ADJS")])
        self.assertEqual(
            [(c["lemma"], c["pos"]) for c in parse_forms("готов", morph)],
            [("готовый", "ADJF")])
        # Never fabricate an infinitive for an unknown participial word.
        self.assertEqual(
            [(c["lemma"], c["pos"]) for c in parse_forms("неизученное", morph)],
            [("неизученный", "PRTF")])
        self.assertTrue(suspicious_identity("отработать", "PRTF"))
        self.assertTrue(suspicious_identity("рад", "ADJF"))
        self.assertFalse(suspicious_identity("отработать", "VERB"))
        from processing.lexical_pos import unverified_form_headword
        self.assertTrue(unverified_form_headword("PRTF"))
        self.assertTrue(unverified_form_headword("PRTS"))
        self.assertFalse(unverified_form_headword("VERB"))

    def test_old_form_choices_cannot_admit_participial_pos_for_an_infinitive(self):
        from processing.forms import apply_decisions
        with write_database(self.workspace / "candidate.db") as db:
            db.execute("INSERT INTO books(title,edition) VALUES('Wrong POS','')")
            book_id = db.execute(
                "SELECT id FROM books WHERE title='Wrong POS'").fetchone()[0]
            db.execute(
                "INSERT INTO reviews(book_id,surface,analyses_json) VALUES(?,?,?)",
                (book_id, "отработано", "[]"))
            record_id = db.execute("SELECT id FROM reviews WHERE surface='отработано'").fetchone()[0]
            candidate = {"id": record_id, "analyses": [
                {"lemma": "отработать", "pos": "PRTF", "entry_type": "word"}
            ]}
            result = apply_decisions(db, [candidate], {"results": [
                {"id": record_id, "decision": "admit", "confidence": "high",
                 "entries": [{"lemma": "отработать", "pos": "PRTF"}]}
            ]}, "fake")
            self.assertEqual(result, {"needs_review": 1})
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM lexemes WHERE lemma='отработать'").fetchone()[0], 0)

    def test_pos_audit_is_read_only_and_detects_verb_and_short_adjective(self):
        from processing.pos_audit import audit as pos_audit
        with write_database(self.live) as db:
            db.execute(
                "INSERT INTO lexemes(lemma,pos,human_status) VALUES('отработать','PRTF','kept')")
            db.execute(
                "INSERT INTO lexemes(lemma,pos,human_status) VALUES('рад','ADJF','kept')")
            db.execute(
                "INSERT INTO lexemes(lemma,pos,human_status) VALUES('отработать','VERB','kept')")
            db.execute(
                "INSERT INTO lexemes(lemma,pos,human_status) VALUES('прочитанный','PRTF','followup')")
        before = self.live.read_bytes()
        result = pos_audit(self.live)
        self.assertTrue(result["no_rows_modified"])
        self.assertEqual(self.live.read_bytes(), before)
        kinds = {item["lemma"] + "/" + item["pos"]: item for item in result["issues"]}
        self.assertEqual(
            kinds["отработать/PRTF"]["suggested_pos"], "VERB")
        self.assertIn("target_pos_entry_already_exists",
                      kinds["отработать/PRTF"]["blockers"])
        self.assertEqual(kinds["рад/ADJF"]["suggested_pos"], "ADJS")
        self.assertEqual(
            kinds["прочитанный/PRTF"]["reason"],
            "participial_headword_needs_lexical_verification")

    def test_parallel_ocr_uses_multiple_ai_calls_but_serial_db_updates(self):
        import threading
        self.import_page()
        live_bytes = self.live.read_bytes()
        gate = threading.Barrier(2, timeout=5)

        def model(prompt, name, executable, timeout):
            batch = json.loads(prompt.split("INPUT:\n", 1)[1])
            gate.wait()
            return {"results": [
                {"id": item["id"], "decision": "review",
                 "confidence": "low", "entries": [],
                 "reason": "Synthetic ambiguous input"}
                for item in batch
            ]}

        with patch("processing.forms.opencode", side_effect=model) as mock:
            from processing.forms import resolve as resolve_forms
            with write_database(self.workspace / "candidate.db") as db:
                result = resolve_forms(
                    db, workspace=self.workspace, book="Book Two",
                    model="fake", batch_size=1, max_batches=2, workers=2,
                )
                self.assertEqual(result["batches"], 2)
                self.assertEqual(db.execute(
                    "SELECT COUNT(*) FROM reviews WHERE status='needs_review'"
                ).fetchone()[0], 2)
            self.assertEqual(mock.call_count, 2)
        self.assertEqual(self.live.read_bytes(), live_bytes)
        self.assertEqual(len(list((self.workspace / "form_reviews").glob("*.json"))), 2)

    def test_ocr_retries_invalid_ids_and_splits_without_reopening_completed_forms(self):
        from processing.forms import resolve
        self.import_page()
        before = self.live.read_bytes()
        calls = []
        def model(prompt, *args):
            batch, _ = json.JSONDecoder().raw_decode(prompt.split("INPUT:\n", 1)[1])
            ids = [item["id"] for item in batch]
            calls.append(ids)
            if len(ids) > 1:
                # Deliberately repeat an ID while keeping the result count valid.
                ids = [ids[0]] * len(ids)
            return {"results": [{"id": wid, "decision": "review", "confidence": "low",
                                 "entries": [], "reason": "Synthetic ambiguous input"} for wid in ids]}
        with patch("processing.forms.opencode", side_effect=model):
            with write_database(self.workspace / "candidate.db") as db:
                first = resolve(db, workspace=self.workspace, book="Book Two",
                                model="fake", batch_size=2, max_batches=1)
                self.assertEqual(first["results"], {"needs_review": 2})
                self.assertEqual(len(calls), 5)  # three invalid full responses, two singletons
                initial = set(calls[0])
                saved = {p: p.read_bytes() for p in (self.workspace/"form_reviews").glob("*.json")}
            with write_database(self.workspace / "candidate.db") as db:
                resolve(db, workspace=self.workspace, book="Book Two",
                        model="fake", batch_size=1, workers=2)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM reviews WHERE status='pending'").fetchone()[0], 0)
            self.assertTrue(all(not initial.intersection(batch) for batch in calls[5:]))
        self.assertEqual({p: p.read_bytes() for p in saved}, saved)
        self.assertEqual(len(list((self.workspace/"form_reviews"/"rejected").glob("*.json"))), 3)
        self.assertEqual(self.live.read_bytes(), before)

    def test_ocr_retries_before_splitting_and_preserves_partial_split(self):
        from processing.forms import resolve
        self.import_page()
        candidate = self.workspace/"candidate.db"
        expected = []
        def bad(prompt, *args):
            batch, _ = json.JSONDecoder().raw_decode(prompt.split("INPUT:\n", 1)[1])
            ids = [row["id"] for row in batch]
            if not expected:
                expected.extend(ids)
            if ids == expected[:1]:
                return {"results": [{"id": ids[0], "decision": "review", "reason": "Ambiguous"}]}
            return {"results": [{"id": -1, "decision": "review"} for _ in ids]}
        with patch("processing.forms.opencode", side_effect=bad):
            with self.assertRaisesRegex(RuntimeError, "Unable to validate OCR review ID"):
                with write_database(candidate) as db:
                    resolve(db, workspace=self.workspace, book="Book Two", model="fake",
                            batch_size=2, max_batches=1)
        with sqlite3.connect(candidate) as db:
            self.assertEqual(db.execute("SELECT status FROM reviews WHERE id=?", (expected[0],)).fetchone()[0], "needs_review")
            self.assertEqual(db.execute("SELECT status FROM reviews WHERE id=?", (expected[1],)).fetchone()[0], "pending")

    def test_book_status_summarizes_pending_forms_without_writing(self):
        self.import_page()
        candidate = self.workspace / "candidate.db"
        before = candidate.read_bytes()
        result = book_status(self.workspace, "Book Two")
        self.assertEqual(result["pages_imported"], 1)
        self.assertGreater(result["pending_forms"], 0)
        self.assertFalse(result["ready_to_plan"])
        self.assertEqual(result["data_mutation"], "none")
        self.assertEqual(before, candidate.read_bytes())

    def test_book_start_page_shift_imports_entire_ocr_range(self):
        """ZIP starting at OCR page 1 but PDF page 3 must not lose trailing pages."""
        text = self.root / "partial-book.md"
        text.write_text(
            "<!-- page: 1 -->\nМама дома.\n"
            "<!-- page: 2 -->\nДом большой.\n"
            "<!-- page: 3 -->\nКниги здесь.\n", encoding="utf-8")
        workspace = self.root / "partial_book"
        outcome = start_book(
            self.live, workspace, text, book="technical_book2", edition="",
            first=None, last=None, page_shift=2, analyzer=FakeMorph())
        self.assertEqual(outcome["ocr"]["pages_added"], 3)
        with sqlite3.connect(workspace / "candidate.db") as db:
            pages = db.execute(
                "SELECT pdf_page,printed_page FROM pages ORDER BY pdf_page").fetchall()
            self.assertEqual(pages, [(3, 3), (4, 4), (5, 5)])
            self.assertEqual(db.execute("SELECT edition FROM books").fetchone()[0], "")
        manifest = json.loads(
            (workspace / "book-import.json").read_text(encoding="utf-8"))
        self.assertEqual((manifest["first"], manifest["last"]), (3, 5))
        self.assertEqual(manifest["page_shift"], 2)

        # Explicit physical bounds still select a subset after shifting.
        subset = self.root / "partial_subset"
        selected = start_book(
            self.live, subset, text, book="technical_book2", edition="",
            first=4, last=5, page_shift=2, analyzer=FakeMorph())
        self.assertEqual(selected["ocr"]["pages_added"], 2)
        with sqlite3.connect(subset / "candidate.db") as db:
            self.assertEqual(
                db.execute("SELECT pdf_page FROM pages ORDER BY pdf_page").fetchall(),
                [(4,), (5,)],
            )

    def test_book_start_does_not_shift_already_physical_numbered_pages(self):
        text = self.root / "physical-book.md"
        text.write_text(
            "<!-- page: 3 -->\nМама дома.\n"
            "<!-- page: 4 -->\nКниги здесь.\n",
            encoding="utf-8",
        )
        workspace = self.root / "physical_book"
        outcome = start_book(
            self.live, workspace, text, book="technical_book2", edition="",
            first=None, last=None, page_shift=0, analyzer=FakeMorph())
        self.assertEqual(outcome["ocr"]["pages_added"], 2)
        with sqlite3.connect(workspace / "candidate.db") as db:
            self.assertEqual(
                db.execute("SELECT pdf_page,printed_page FROM pages ORDER BY pdf_page").fetchall(),
                [(3, 3), (4, 4)],
            )

    def test_book_run_advances_from_form_ai_to_enrichment_in_one_call(self):
        workspace = self.root / "automatic"
        page = self.root / "automatic.md"
        page.write_text("Мама дома.", encoding="utf-8")
        start_book(self.live, workspace, page, book="Auto Book", edition="",
                   first=1, last=1, analyzer=FakeMorph())
        with write_database(workspace / "candidate.db") as db:
            batch = review_batch(db, "Auto Book", 20)
        decisions = {"results": [
            {"id": row["id"], "decision": "admit" if row["surface"] == "мама" else "exclude",
             "confidence": "high", "reason": "attested context",
             "entries": [{"lemma": "мама", "pos": "NOUN"}]
             if row["surface"] == "мама" else []}
            for row in batch
        ]}
        enrichment = {"entries": [{
            "id": 2, "aspect": None, "animacy": None, "relations": [],
            "senses": [{
                "meaning": "mother", "description": "",
                "tags": {"semantic": [], "grammatical": [], "usage": []},
                "patterns": [],
                "examples": [{"russian": "Мама дома.", "english": "Mother is home."}],
            }],
        }]}
        output = io.StringIO()
        with redirect_stderr(output):
            with patch("processing.forms.opencode", return_value=decisions) as forms_ai:
                with patch("processing.workflow.opencode", return_value=enrichment) as lexeme_ai:
                    result = advance_book(self.live, workspace, book="Auto Book",
                                          model="provider/test", expressions=False)
        self.assertIn("[AI forms] start:", output.getvalue())
        self.assertIn("[AI lexemes] start:", output.getvalue())
        self.assertIn("[AI book/complete]", output.getvalue())
        self.assertEqual(result["stage"], "ready_for_promotion")
        self.assertEqual(forms_ai.call_count, 1)
        self.assertEqual(lexeme_ai.call_count, 1)
        self.assertEqual(result["status"]["pending_forms"], 0)
        self.assertEqual(result["enrichment"]["new_senses_on_entries"], 1)
        with write_database(self.live) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM books").fetchone()[0], 0)

    def test_same_gloss_preserves_distinct_teaching_material(self):
        from processing.sense_content import distinct

        first = dict(meaning="write", description="compose", tags={"semantic": ["work", "art"]},
                     patterns=["писать кому"], examples=[dict(russian="Я пишу.", english="I write.")])
        copy = dict(first, tags={"semantic": ["art", "work"]})
        variants = [dict(first, description="write down"), dict(first, tags={}),
                    dict(first, patterns=["писать что"]), dict(first, examples=[])]
        kept, owners = distinct([first, copy, *variants])
        self.assertEqual(kept, [first, *variants])
        self.assertEqual(owners, {0:0, 1:0, 2:1, 3:2, 4:3, 5:4})

    def test_one_workspace_enriches_new_words_before_single_promotion(self):
        fresh = self.root / "single_pass"
        page = self.root / "one-page.md"
        page.write_text("Мама дома.", encoding="utf-8")
        started = start_book(self.live, fresh, page, book="Single Pass",
                             edition="2026", first=1, last=1, analyzer=FakeMorph())
        self.assertEqual(started["status"]["pending_forms"], 2)
        with write_database(fresh / "candidate.db") as db:
            pending = review_batch(db, "Single Pass", 20)
            choices = [
                {"id": item["id"],
                 "decision": "admit" if item["surface"] == "мама" else "exclude",
                 "confidence": "high",
                 "entries": [{"lemma": "мама", "pos": "NOUN"}]
                 if item["surface"] == "мама" else [],
                 "reason": "one correct textbook word"}
                for item in pending
            ]
            apply_decisions(db, pending, {"results": choices}, "mock")
        validated = {"entries": [{
            "id": 2, "aspect": None, "animacy": None, "relations": [],
            "senses": [{
                "meaning": "mother", "description": "", "tags": {
                    "semantic": [], "grammatical": [], "usage": [],
                },
                "patterns": [], "examples": [{
                    "russian": "Мама дома.", "english": "Mother is home.",
                }],
            }],
        }]}
        # The saved proposal repeats one teaching record. Its relationship
        # still belongs to the first retained meaning after duplicate removal.
        word = validated["entries"][0]
        word["senses"] *= 2
        word["relations"] = [dict(type="related", target_pos="NOUN", target_lemma="дом",
                                  source_sense_index=1)]
        with patch("processing.workflow.opencode", return_value=validated) as model:
            stage = advance_book(self.live, fresh, book="Single Pass",
                                 model="provider/test", expressions=False)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(stage["stage"], "ready_for_promotion")
        self.assertTrue((fresh / "enrichment" / "new_lexemes.json").is_file())
        with write_database(fresh / "candidate.db") as db:
            self.assertEqual(db.execute(
                "SELECT meaning FROM senses WHERE lexeme_id=2"
            ).fetchone()[0], "mother")
        report = json.loads((fresh / "enrichment_review.json").read_text())
        self.assertEqual(report["statistics"]["exact_sense_repeats_skipped"], 1)
        self.assertEqual(report["unapplied_relationships"][0]["source_sense_index"], 0)
        self.assertEqual(len(word["senses"]), 2)
        finalized = finalize_book(self.live, fresh, self.root / "backups",
                                  confirmed=True)
        self.assertTrue(finalized["promoted"])
        with write_database(self.live) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM senses WHERE lexeme_id=2"
            ).fetchone()[0], 1)
            self.assertEqual(db.execute(
                "SELECT notes FROM lexemes WHERE id=1"
            ).fetchone()[0], "manual note")
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        with self.assertRaises(RuntimeError):
            advance_book(self.live, fresh, book="Single Pass",
                         model="provider/test", expressions=False)

    def test_excluded_technical_terms_can_be_reopened_without_discarding_evidence(self):
        self.import_page()
        with write_database(self.workspace / "candidate.db") as db:
            forms = review_batch(db, "Book Two", 20)
            target = forms[0]
            db.execute(
                "UPDATE reviews SET status='excluded',reason=?,model=? WHERE id=?",
                ("uncertain specialized term", "old-model", target["id"]),
            )
            db.commit()
            excluded = review_batch(db, "Book Two", 10, excluded=True)
            self.assertEqual(len(excluded), 1)
            self.assertEqual(excluded[0]["id"], target["id"])
            self.assertEqual(excluded[0]["exclusion_reason"], "uncertain specialized term")
            self.assertEqual(excluded[0]["previous_model"], "old-model")
            with self.assertRaisesRegex(ValueError, "confirm"):
                reopen_excluded(db, "Book Two", confirmed=False)
            self.assertEqual(reopen_excluded(db, "Book Two", confirmed=True)["reopened"], 1)
            self.assertEqual(reopen_excluded(db, "Book Two", confirmed=True)["reopened"], 0)
            self.assertEqual(review_batch(db, "Book Two", 10, excluded=True), [])
            queued = review_batch(db, "Book Two", 20)
            self.assertIn(target["id"], [row["id"] for row in queued])
            reason, model = db.execute(
                "SELECT reason,model FROM reviews WHERE id=?", (target["id"],)
            ).fetchone()
            self.assertEqual((reason, model), ("uncertain specialized term", "old-model"))
        with sqlite3.connect(self.live) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM books").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT notes FROM lexemes WHERE id=1").fetchone()[0], "manual note")

    def test_ocr_and_append_only_promotion_preserve_manual_editing(self):
        result = self.import_page()
        self.assertEqual(result["pages_added"], 1)
        self.assertGreater(result["new_forms_for_AI"], 0)
        with write_database(self.workspace / "candidate.db") as db:
            sample = review_batch(db, "Book Two", 20)
            decisions = {"results": [
                {"id": entry["id"], "decision": "admit", "confidence": "high",
                 "entries": [{"lemma": entry["analyses"][0]["lemma"],
                              "pos": entry["analyses"][0]["pos"]}],
                 "reason": "valid form"} for entry in sample
            ]}
            result = apply_decisions(db, sample, decisions, "mock")
            self.assertEqual(result.get("admitted"), len(sample))
        preview = plan(self.live, self.workspace)
        self.assertTrue(preview["append_only"])
        self.assertGreater(preview["total_new_rows"], 0)
        outcome = promote(self.live, self.workspace, self.root / "backups", confirmed=True)
        self.assertTrue(outcome["promoted"])
        self.assertTrue(Path(outcome["pre_promotion_backup"]).exists())
        with closing(sqlite3.connect(self.live)) as db:
            self.assertEqual(db.execute("SELECT notes FROM lexemes WHERE id=1").fetchone()[0],
                             "manual note")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM senses WHERE lexeme_id=1").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM books").fetchone()[0], 1)
            self.assertGreater(db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 0)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_import_same_page_is_idempotent_and_changed_ocr_is_rejected(self):
        self.assertEqual(self.import_page()["pages_added"], 1)
        self.assertEqual(self.import_page()["pages_skipped"], 1)
        self.ocr.write_text("Different text.", encoding="utf-8")
        with write_database(self.workspace / "candidate.db") as db:
            with self.assertRaisesRegex(ValueError, "different OCR"):
                import_book(db, title="Book Two", edition="2026", source=self.ocr,
                            first=1, last=1, analyzer=FakeMorph())

    def test_modified_candidate_existing_entry_is_blocked(self):
        with write_database(self.workspace / "candidate.db") as db:
            db.execute("UPDATE lexemes SET notes='AI overwrote notes' WHERE id=1")
        with self.assertRaisesRegex(ValueError, "modified existing lexemes"):
            plan(self.live, self.workspace)

    def test_concurrent_live_edit_blocks_promotion(self):
        self.import_page()
        with closing(sqlite3.connect(self.live)) as db, db:
            db.execute("UPDATE lexemes SET notes='New human note' WHERE id=1")
        with self.assertRaisesRegex(RuntimeError, "Live dictionary changed"):
            plan(self.live, self.workspace)
        with self.assertRaises(RuntimeError):
            promote(self.live, self.workspace, self.root / "backups", confirmed=True)
        with closing(sqlite3.connect(self.live)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM books").fetchone()[0], 0)

    def test_incomplete_ai_batch_does_not_write(self):
        self.import_page()
        with write_database(self.workspace / "candidate.db") as db:
            batch = review_batch(db, "Book Two", 20)
            with self.assertRaisesRegex(ValueError, "one decision"):
                apply_decisions(db, batch, {"results": []}, "mock")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reviews WHERE status='pending'").fetchone()[0],
                             len(batch))

    def test_mistral_page_directory_and_zip(self):
        folder = self.root / "ocr-pages"
        first = folder / "000000-000002" / "pages" / "page-0"
        second = folder / "000000-000002" / "pages" / "page-1"
        for path, index in ((first, 0), (second, 1)):
            path.mkdir(parents=True)
            (path / "markdown.md").write_text(f"Русский текст {index}", encoding="utf-8")
            (path / "metadata.json").write_text(json.dumps({"page_index": index}), encoding="utf-8")
        self.assertEqual([n for n, _ in input_pages(folder)], [1, 2])
        archive = self.root / "ocr-pages.zip"
        with zipfile.ZipFile(archive, "w") as output:
            for file in folder.rglob("*"):
                if file.is_file():
                    output.write(file, file.relative_to(folder))
        self.assertEqual([n for n, _ in input_pages(archive)], [1, 2])

    def test_ambiguous_book_title_does_not_mix_editions(self):
        from processing.storage import inputs
        with write_database(self.workspace / "candidate.db") as db:
            db.execute("INSERT INTO books(title,edition) VALUES('Repeated Title','2024')")
            db.execute("INSERT INTO books(title,edition) VALUES('Repeated Title','2026')")
            with self.assertRaisesRegex(ValueError, "multiple editions"):
                review_batch(db, "Repeated Title", 10)
            with self.assertRaisesRegex(ValueError, "multiple editions"):
                list(inputs(db, "lexemes", book="Repeated Title"))

    def test_markdown_page_markers_and_tokenization(self):
        text = "<!-- page: 5 -->\nКниги, книги.\n<!-- page: 6 -->\nМама."
        marker_file = self.root / "pages.md"
        marker_file.write_text(text, encoding="utf-8")
        self.assertEqual([n for n, _ in input_pages(marker_file)], [5, 6])
        self.assertEqual(inspect(marker_file)["pages"], 2)
        self.assertEqual([form for form, _ in tokenize("Книги, книги.")], ["книги", "книги"])


if __name__ == "__main__":
    unittest.main()
