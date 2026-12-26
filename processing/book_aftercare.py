"""Guarded, idempotent textbook aftercare for optional database capabilities.

The on-demand promoter is network-disabled. Every specialized mutation owns
its own verified backup. Existing human choices are never overwritten.
"""
from __future__ import annotations

from pathlib import Path
import json

from . import book_finish
from .storage import atomic_json

from .storage import read_database
from .pronunciations import initialize as stress_init, apply_backfill as stress_fill
from .paradigms import initialize as form_init, backfill as form_fill
from .form_stress import initialize as form_stress_init, apply as form_stress_fill
from .participles import initialize as participle_init, backfill as participle_fill
from .pronunciation_review import initialize as pronunciation_queue_init
from .relationship_review import initialize as relation_init, stage as relation_stage


def run(live: Path, work: Path, backups: Path, reference: Path, *,
        book: str, confirmed: bool) -> dict:
    if not confirmed:
        raise ValueError("Explicit --confirm is required")
    completion = work / "book_completion.json"
    if not completion.is_file() or not (work / "promotion.json").is_file():
        raise RuntimeError("Finish full book-run and book-promote first")
    recorded = json.loads(completion.read_text(encoding="utf-8"))
    if recorded.get("book") != book or not all(
        recorded.get(field) for field in
        ("expressions_scanned", "relationships_completed", "constructions_completed")
    ):
        raise RuntimeError("Book completion record is missing a mandatory extraction scan")
    with read_database(live) as db:
        books = db.execute("SELECT id FROM books WHERE title=?", (book,)).fetchall()
        if len(books) != 1:
            raise RuntimeError("Requested book is not uniquely present in live dictionary")
    if not reference.is_file():
        raise FileNotFoundError("OpenRussian reference is necessary for safe stress enrichment")
    results = {}
    # These helpers are already idempotent and independently backup-guarded.
    results["headword_schema"] = stress_init(live, backups)
    results["headword_readings"] = stress_fill(live, reference, backups)
    results["pronunciation_review"] = pronunciation_queue_init(live, backups)
    results["form_schema"] = form_init(live, backups)
    results["forms"] = form_fill(live, backups)
    results["participle_schema"] = participle_init(live, backups)
    results["participles"] = participle_fill(
        live, backups, book=book, confirmed=True)
    # Participles can generate additional forms. Stress those afterward.
    results["form_stress_schema"] = form_stress_init(live, backups)
    results["form_stress"] = form_stress_fill(live, reference, backups)
    results["relationship_schema"] = relation_init(live, backups)
    report = work / "book_relationships_review.json"
    if not report.is_file():
        raise RuntimeError("Relationship review report missing")
    results["relationship_review"] = relation_stage(
        live, report, backups, confirmed=True,
        dedicated_paronyms=book_finish.required(work, book))
    outcome = {"book": book, "stages": results,
               "manual_review": "Open the review inbox for remaining exceptions",
               "live_mutation": "backup_guarded_additive"}
    # This records that EVERY aftercare stage returned successfully. A
    # partially completed run has no done marker and is safe to resume.
    atomic_json(work / "book_aftercare_completion.json", {
        "book": book, "completed_stages": list(results),
        "all_stages_completed": True,
    })
    return outcome
