"""Post-promotion, on-demand textbook stress/ё completion.

The networked worker generates AI votes but has no permission to mutate live.
A separate network-disabled promoter applies *only* the unanimous,
source-backed selections validated by processing.stress_ai. Human uncertainty
remains in the existing pronunciation inbox, never silently approved.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import stress_ai, book_finish, book_stress_suggestions
from .form_stress import apply as apply_form_stress
from .pronunciations import installed as pronunciation_installed
from .storage import atomic_json, read_database

SETTINGS_FILE = "book-run-settings.json"
COMPLETION_FILE = "book_completion.json"
PROMOTION_FILE = "promotion.json"
DONE_FILE = "headword_ai_completion.json"
HEADWORD_APPLIED_FILE = "headword_ai_applied.json"
RUN_NAME = "headwords"


def _context(live: Path, workspace: Path) -> dict:
    paths = [workspace / name for name in
             (SETTINGS_FILE, COMPLETION_FILE, PROMOTION_FILE)]
    if any(not path.is_file() for path in paths):
        raise RuntimeError("Complete book-run and book-promote before stress AI")
    settings = json.loads(paths[0].read_text(encoding="utf-8"))
    completion = json.loads(paths[1].read_text(encoding="utf-8"))
    promoted = json.loads(paths[2].read_text(encoding="utf-8"))
    book = settings.get("book")
    if (not isinstance(book, str) or not book or completion.get("book") != book
            or not all(completion.get(x) for x in (
                "expressions_scanned", "relationships_completed",
                "constructions_completed"))):
        raise RuntimeError("Invalid or incomplete full textbook extraction")
    if not promoted.get("promoted") and promoted.get("reason") != "no new data":
        raise RuntimeError("Book promotion has not been verified")
    aftercare_record = workspace / "book_aftercare_completion.json"
    if not aftercare_record.is_file():
        raise RuntimeError("Complete book aftercare before stress AI")
    aftercare = json.loads(aftercare_record.read_text(encoding="utf-8"))
    if aftercare.get("book") != book or not aftercare.get("all_stages_completed"):
        raise RuntimeError("Book aftercare completion record is invalid")
    with read_database(live) as db:
        if not pronunciation_installed(db):
            raise RuntimeError("Book aftercare must initialize stress schema first")
        ids = db.execute("SELECT id FROM books WHERE title=?", (book,)).fetchall()
        if len(ids) != 1:
            raise RuntimeError("Book title is not unique in the live dictionary")
    return settings


def run(live: Path, reference: Path, workspace: Path, *,
        max_batches: int | None = None, timeout: int = 240,
        dry_run: bool = False, executable: str = "opencode", workers: int = 1) -> dict:
    settings = _context(live, workspace)
    done = workspace / DONE_FILE
    if done.is_file():
        return {"completed": True, "already_applied": True,
                "result": json.loads(done.read_text(encoding="utf-8")),
                "live_mutation": "none"}
    if (workspace / HEADWORD_APPLIED_FILE).is_file():
        checkpoint = json.loads((workspace / HEADWORD_APPLIED_FILE).read_text(
            encoding="utf-8"))
        if checkpoint.get("book") != settings["book"]:
            raise RuntimeError("Headword checkpoint belongs to a different book")
        return {"headwords_applied": True,
                "next_step": "Run book-stress-apply --confirm to finish form stress",
                "live_mutation": "none"}
    model = settings.get("model")
    verifier = settings.get("verify_model")
    if not model:
        raise RuntimeError("The book's saved AI model is missing")
    result = stress_ai.analyze(
        live, reference, workspace, name=RUN_NAME, model=model,
        verify_model=verifier, book=settings["book"],
        max_batches=max_batches, timeout=timeout, dry_run=dry_run,
        executable=executable, workers=workers,
    )
    return {**result,
            "requires_independent_verifier_for_automatic_approval": not bool(verifier),
            "next_step": ("Resume book-stress-run" if result.get("pending") else
                          "Run book-stress-apply --confirm"),
            "live_mutation": "none"}


def plan(live: Path, reference: Path, workspace: Path) -> dict:
    settings = _context(live, workspace)
    done = workspace / DONE_FILE
    if done.is_file():
        return {"already_completed": True,
                "result": json.loads(done.read_text(encoding="utf-8")),
                "data_mutation": "none"}
    checkpoint = workspace / HEADWORD_APPLIED_FILE
    if checkpoint.is_file():
        prior = json.loads(checkpoint.read_text(encoding="utf-8"))
        if prior.get("book") != settings["book"]:
            raise RuntimeError("Headword checkpoint belongs to a different book")
        return {"headwords_applied": True, "result": prior, "data_mutation": "none"}
    report = stress_ai.plan(live, reference, workspace, RUN_NAME)
    if report["book"] != settings["book"]:
        raise RuntimeError("AI report is not scoped to this textbook")
    return report


def _stage_suggestions(live, reference, workspace, backups, settings, *, applied=None):
    book = settings["book"]
    if not book_finish.required(workspace, book):
        return
    if book_finish.receipt(workspace, book_finish.STRESS_SUGGESTIONS, book):
        return
    if applied and applied.get("pronunciations_inserted", 0):
        # A pre-upgrade interrupted run may have invalidated its original evidence.
        # Never replay those paid votes or stage unverifiable advice.
        if applied.get("manual_exceptions", 0):
            result = {"legacy_not_recorded": True, "new_model_calls": 0,
                      "reason": "Headwords were applied before advisory staging was introduced; saved votes retained."}
        else:
            result = {"new_suggestions": 0, "new_model_calls": 0}
    else:
        result = book_stress_suggestions.stage(
            live, reference, workspace, backups, confirmed=True, before_apply=True,
        )
    atomic_json(workspace / book_finish.STRESS_SUGGESTIONS,
                {"book": book, "completed": True, **result})


def apply(live: Path, reference: Path, workspace: Path, backups: Path, *,
          confirmed: bool) -> dict:
    if not confirmed:
        raise ValueError("Explicit --confirm is required")
    settings = _context(live, workspace)
    done = workspace / DONE_FILE
    if done.is_file():
        saved = json.loads(done.read_text(encoding="utf-8"))
        _stage_suggestions(live, reference, workspace, backups, settings, applied=saved)
        return {**saved,
                "already_completed": True, "data_mutation": "none"}
    checkpoint = workspace / HEADWORD_APPLIED_FILE
    if checkpoint.is_file():
        saved = json.loads(checkpoint.read_text(encoding="utf-8"))
        if saved.get("book") != settings["book"]:
            raise RuntimeError("Headword checkpoint belongs to a different book")
        _stage_suggestions(live, reference, workspace, backups, settings, applied=saved)
    else:
        report = stress_ai.plan(live, reference, workspace, RUN_NAME)
        if report.get("book") != settings["book"] or report["remaining"]:
            raise RuntimeError("Finish all book stress AI batches before applying")
        _stage_suggestions(live, reference, workspace, backups, settings)
        # The underlying promoter independently revalidates all source references,
        # senses, lexemes, and AI decisions under its SQLite write transaction.
        applied = stress_ai.apply(live, reference, workspace, backups, RUN_NAME)
        saved = {
            "book": settings["book"],
            "ai_cases": report["total_cases"],
            "auto_eligible": report["auto_eligible"],
            "manual_exceptions": report["review_required"],
            "pronunciations_inserted": applied["inserted"],
        }
        # Headword application changes the evidence snapshot: the stress AI
        # report can no longer be safely replayed. Record it BEFORE form stress.
        atomic_json(checkpoint, saved)
    # A newly selected sense-specific headword can unlock otherwise ambiguous
    # stressed inflections. This pass uses the same reference, not model guesses.
    # If the process fails here, replay skips headwords and retries forms.
    inflections = apply_form_stress(live, reference, backups)
    result = {
        **saved,
        "inflected_readings_added": inflections["inserted"],
        "source_backed_only": True,
        "data_mutation": "backup_guarded_additive",
    }
    atomic_json(done, result)
    return result
