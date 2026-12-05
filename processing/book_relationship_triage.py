"""Offline re-triage of completed book relationship scans, no model calls.

Preview is read-only. A confirmed refresh may add independently reference-
verified aspect pairs to the isolated candidate, then replaces the saved
report and refreshes the completion counters. Never accesses live write DB.
"""
from __future__ import annotations

import json
from pathlib import Path

from .book_pipeline import REFERENCE_DB
from .promotion import workspace_paths
from .relations_book import proposals, apply_safe
from .storage import atomic_json


def run(workspace: Path, *, confirmed: bool = False) -> dict:
    _, candidate = workspace_paths(workspace)
    complete = workspace / "book_completion.json"
    settings = workspace / "book-run-settings.json"
    report = workspace / "book_relationships_review.json"
    if not all(path.is_file() for path in (complete, settings, report)):
        raise RuntimeError("Complete book-run before re-triaging relationships")
    recorded = json.loads(complete.read_text(encoding="utf-8"))
    config = json.loads(settings.read_text(encoding="utf-8"))
    if recorded.get("book") != config.get("book"):
        raise RuntimeError("Relationship completion and settings refer to different books")
    if (workspace / "promotion.json").exists():
        raise RuntimeError("Workspace already promoted: never re-triage a promoted book")
    work = workspace / "relationships"
    proposed = proposals(candidate, work, reference=REFERENCE_DB)
    if proposed["book"] != recorded["book"] or proposed["remaining_batches"]:
        raise RuntimeError("Relationship scan is incomplete or for another book")
    previous = json.loads(report.read_text(encoding="utf-8"))
    if previous.get("book") != proposed["book"]:
        raise RuntimeError("Existing relationship report refers to another book")
    outcome = {
        "book": proposed["book"], "policy": proposed["triage_policy"],
        "previous_pending": len(previous.get("needs_review", [])),
        "pending": len(proposed["needs_review"]),
        "deferred": len(proposed["deferred"]),
        "reference_verified_aspect_pairs": len(proposed["auto"]),
        "counts_by_reason": proposed["triage_counts"],
        "network_calls": 0, "live_mutation": "none",
        "candidate_mutation": "none",
    }
    if not confirmed:
        return {**outcome, "next": "Inspect counts, then run with --confirm to refresh staged report"}
    refreshed = apply_safe(candidate, work, reference=REFERENCE_DB)
    if refreshed["book"] != recorded["book"]:
        raise RuntimeError("Unexpected relationship report book")
    saved = {**recorded,
             "relationship_auto": len(refreshed["auto"]),
             "relationship_review": len(refreshed["needs_review"]),
             "relationship_deferred": len(refreshed["deferred"]),
             "relationship_triage_policy": refreshed["triage_policy"]}
    atomic_json(complete, saved)
    return {**outcome,
            "automatically_inserted_into_candidate": refreshed["automatically_inserted"],
            "candidate_mutation": "additive_reference_verified_aspect_pairs_only",
            "report_refreshed": True,
            "next": "Run book-status and plan, then inspect before promotion"}
