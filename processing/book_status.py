"""Concise read-only progress report for an isolated book-import workspace."""
from __future__ import annotations

import sqlite3
import json
from collections import Counter
from pathlib import Path

from .promotion import workspace_paths
from .storage import read_database
from . import book_finish, book_paronyms
from .paronyms import status as paronym_status


def status(workspace: Path, book: str) -> dict:
    baseline, candidate = workspace_paths(workspace)
    with read_database(candidate) as db, read_database(baseline) as original:
        books = db.execute(
            "SELECT id,edition FROM books WHERE title=? ORDER BY id", (book,)
        ).fetchall()
        if len(books) != 1:
            raise ValueError(
                f"Expected exactly one edition for book {book!r}; found {len(books)}. "
                "Choose a distinct title for each edition."
            )
        book_id = books[0]["id"]
        pages = db.execute("SELECT COUNT(*) FROM pages WHERE book_id=?",
                           (book_id,)).fetchone()[0]
        statuses = dict(Counter({
            row["status"]: row["n"] for row in db.execute(
                "SELECT status,COUNT(*) n FROM reviews WHERE book_id=? GROUP BY status",
                (book_id,)
            )
        }))
        attested = db.execute(
            """SELECT COUNT(DISTINCT lp.lexeme_id)
               FROM lexeme_pages lp JOIN pages p ON p.id=lp.page_id
               WHERE p.book_id=?""", (book_id,)
        ).fetchone()[0]
        from lexicon_core.book_refs import table as reference_table
        associated = db.execute(
            f"""SELECT COUNT(DISTINCT lp.lexeme_id) FROM {reference_table(db)} lp
                JOIN pages p ON p.id=lp.page_id WHERE p.book_id=?""", (book_id,)
        ).fetchone()[0]
        before_ids = {row[0] for row in original.execute("SELECT id FROM lexemes")}
        new_entries = [
            row for row in db.execute(
                "SELECT id,human_status,entry_type FROM lexemes WHERE entry_type IN ('word','abbreviation')"
            ) if row["id"] not in before_ids
        ]
        new_statuses = dict(Counter(row["human_status"] for row in new_entries))
        remaining = statuses.get("pending", 0)
        uncertain = statuses.get("needs_review", 0)
        if remaining:
            next_step = "resolve (AI form classification)"
        elif uncertain:
            next_step = "review-forms --retry (uncertain forms only); promotion can leave these unresolved"
        else:
            next_step = "plan, then guarded promote"
        completion_file = workspace / "book_completion.json"
        completed = (json.loads(completion_file.read_text(encoding="utf-8"))
                     if completion_file.is_file() else None)
        aftercare_file = workspace / "book_aftercare_completion.json"
        aftercare = (json.loads(aftercare_file.read_text(encoding="utf-8"))
                     if aftercare_file.is_file() else None)
        aftercare_done = bool(aftercare and aftercare.get("book") == book
                              and aftercare.get("all_stages_completed"))
        stress_ai_file = workspace / "headword_ai_completion.json"
        stress_ai_done = (stress_ai_file.is_file()
                          and json.loads(stress_ai_file.read_text(
                              encoding="utf-8")).get("book") == book)
        family_required = bool(db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='family_members'"
        ).fetchone())
        family_marker = workspace / "family_completion.json"
        family_record = json.loads(family_marker.read_text()) if family_marker.is_file() else {}
        family_done = family_record.get("book") == book and bool(family_record.get("completed"))
        extended = book_finish.required(workspace, book)
        suggestions = book_finish.receipt(workspace, book_finish.STRESS_SUGGESTIONS, book)
        paronyms = book_finish.receipt(workspace, book_finish.PARONYMS, book)
        def extension_stage(record):
            if record:
                return "legacy_not_recorded" if record.get("legacy_not_recorded") else "complete"
            if not extended and stress_ai_done and (family_done or not family_required):
                return "legacy_not_required"
            return "awaiting_post_promotion"
        extensions_done = not extended or bool(suggestions and paronyms)
        needs_refs = book_finish.references_required(workspace, book)
        refs = book_finish.receipt(workspace, book_finish.REFERENCES, book)
        extensions_done = extensions_done and (not needs_refs or bool(refs))
        stages = {
            "book_references": extension_stage(refs) if needs_refs else "legacy_not_required",
            "stress_suggestions": extension_stage(suggestions),
            "paronyms": extension_stage(paronyms),
            "word_families": ("complete" if family_done else
                              "awaiting_post_promotion" if family_required else "upgrade_required"),
            "ocr_forms": "needs_review" if remaining or uncertain else "complete",
            "lexical_senses": "complete" if (workspace / "enrichment_review.json").exists() else "not_started",
            "expressions": "complete" if completed and completed.get("expressions_scanned") else "not_started",
            "relationships": "complete" if completed and completed.get("relationships_completed") else "not_started",
            "constructions": "complete" if completed and completed.get("constructions_completed") else "not_started",
            "headword_stress_yo": ("complete" if stress_ai_done else
                                   "awaiting_ai" if aftercare_done else
                                   "awaiting_post_promotion"),
            "inflected_forms": "generated_on_promotion",
            "participles": "complete" if aftercare_done else "awaiting_post_promotion",
            "inflected_form_stress": "complete" if stress_ai_done else "awaiting_post_promotion",
            "relationship_review_staging": "complete" if aftercare_done else "awaiting_post_promotion",
        }
        paronym_progress = None
        if extended and not paronyms and (workspace / book_paronyms.AUDIT / "manifest.json").is_file():
            paronym_progress = paronym_status(workspace / book_paronyms.AUDIT,
                                              job_workspace=workspace.name)
            stages["paronyms"] = ("awaiting_review_staging" if paronym_progress["state"] == "complete"
                                  else paronym_progress["state"])
        if stress_ai_done and (family_done or not family_required) and not extensions_done:
            next_step = "book-finish --confirm to finish remaining post-promotion checks"
        elif stress_ai_done and (family_done or not family_required):
            next_step = "Automatic stages finished; check Review inbox for human exceptions"
        elif stress_ai_done and family_required and not family_done:
            next_step = "book-finish --confirm to complete word families"
        elif aftercare_done:
            next_step = "book-stress-run, then book-stress-apply --confirm (or book-finish --confirm)"
        elif (workspace / "promotion.json").is_file():
            next_step = "book-promote --confirm to resume aftercare"
        elif completed and all(completed.get(x) for x in (
                "expressions_scanned", "relationships_completed", "constructions_completed")):
            next_step = "Review plan, then book-finish --confirm"
        return {
            "stages": stages,
            "paronym_progress": paronym_progress,
            "all_extraction_scans_complete": bool(completed and all(completed.get(x) for x in (
                "expressions_scanned", "relationships_completed", "constructions_completed"))),
            "aftercare_complete": aftercare_done,
            "headword_ai_complete": stress_ai_done,
            "all_automatic_stages_complete": bool(completed and all(completed.get(x) for x in (
                "expressions_scanned", "relationships_completed", "constructions_completed"))
                and aftercare_done and stress_ai_done and (family_done or not family_required) and extensions_done),
            "manual_exceptions": uncertain + (completed.get("relationship_review", 0) if completed else 0),
            "workspace": workspace.name, "book": book, "edition": books[0]["edition"],
            "pages_imported": pages, "review_decisions": statuses,
            "pending_forms": remaining, "uncertain_forms": uncertain,
            "distinct_attested_lexemes": attested,
            "distinct_book_associated_lexemes": associated,
            "new_word_entries": len(new_entries), "new_word_review_status": new_statuses,
            "new_entry_types": dict(Counter(row["entry_type"] for row in new_entries)),
            "ready_to_plan": remaining == 0,
            "next_step": next_step, "data_mutation": "none",
        }
