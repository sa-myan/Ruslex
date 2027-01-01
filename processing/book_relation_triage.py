"""Recompute relationship review triage from saved AI batches, without API calls.

Preview is read-only. Applying is explicit, candidate-only and checkpointed;
the previous report and completion are retained under the workspace for audit.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from .relations_book import proposals, apply_safe
from .promotion import workspace_paths
from .storage import atomic_json, snapshot, read_database

POLICY = "focused_lexicon_v1"


def _files(work: Path) -> tuple[Path, Path, Path]:
    return (work / "book_relationships_review.json",
            work / "book_completion.json",
            work / "relationships")


def preview(work: Path, reference: Path) -> dict:
    _, candidate = workspace_paths(work)
    report_file, completion_file, relation_work = _files(work)
    if (work / "promotion.json").exists():
        raise RuntimeError("Cannot re-triage a promoted workspace")
    if not completion_file.is_file() or not report_file.is_file():
        raise RuntimeError("Finish book-run before relationship triage")
    saved = json.loads(completion_file.read_text(encoding="utf-8"))
    previous = json.loads(report_file.read_text(encoding="utf-8"))
    if saved.get("book") != previous.get("book") or not all(saved.get(field) for field in (
        "expressions_scanned", "relationships_completed", "constructions_completed"
    )):
        raise RuntimeError("Relationship report and completed book do not match")
    reevaluated = proposals(candidate, relation_work, reference=reference)
    if reevaluated["remaining_batches"]:
        raise RuntimeError("Relationship scan is incomplete")
    if reevaluated["book"] != saved["book"]:
        raise RuntimeError("Triage would cross a book boundary")
    with read_database(candidate) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Candidate SQLite integrity check failed")
    result = {
        "book": saved["book"], "policy": POLICY,
        "previous": {
            "manual_review": len(previous.get("needs_review", [])),
            "automatic": len(previous.get("auto", [])),
        },
        "proposed": {
            "manual_review": len(reevaluated["needs_review"]),
            "auto_verified_aspect_pairs": len(reevaluated["auto"]),
            "deferred_for_audit": len(reevaluated["deferred"]),
            "deferred_reasons": reevaluated["triage_counts"],
        },
        "no_new_model_calls": True, "data_mutation": "none",
    }
    return result


def apply(work: Path, reference: Path, *, confirmed: bool) -> dict:
    if not confirmed:
        raise ValueError("Explicit --confirm required for relation triage")
    report_file, completion_file, relation_work = _files(work)
    result = preview(work, reference)
    _, candidate = workspace_paths(work)
    checkpoint = work / "relationship_triage_original"
    if checkpoint.exists():
        raise RuntimeError(
            "Triage backup already exists: inspect prior execution before retrying")
    checkpoint.mkdir()
    # Keep the exact original report/completion, plus candidate database, so
    # applying this new triage can be audited and reversed on an error.
    shutil.copy2(report_file, checkpoint / report_file.name)
    shutil.copy2(completion_file, checkpoint / completion_file.name)
    snapshot(candidate, checkpoint / "candidate.db")
    try:
        rerun = apply_safe(candidate, relation_work, reference=reference)
        if (rerun.get("triage_policy") != POLICY
                or len(rerun["needs_review"]) != result["proposed"]["manual_review"]
                or len(rerun["deferred"]) != result["proposed"]["deferred_for_audit"]):
            raise RuntimeError("Triage changed between preview and apply")
        completed = json.loads(completion_file.read_text(encoding="utf-8"))
        completed["relationship_review"] = len(rerun["needs_review"])
        completed["relationship_auto"] = len(rerun["auto"])
        completed["relationship_deferred"] = len(rerun["deferred"])
        completed["relationship_triage_policy"] = POLICY
        atomic_json(completion_file, completed)
    except Exception:
        # No live database is touched by this workflow. Restore original
        # staged files and candidate if the reconciliation fails.
        shutil.copy2(checkpoint / report_file.name, report_file)
        shutil.copy2(checkpoint / completion_file.name, completion_file)
        shutil.copy2(checkpoint / "candidate.db", candidate)
        raise
    return {**result, "applied": True,
            "new_automatic_aspect_relations": rerun["automatically_inserted"],
            "backup": str(checkpoint),
            "data_mutation": "candidate_and_review_report_only"}
