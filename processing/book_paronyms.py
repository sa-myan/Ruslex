"""Resume a per-book paronym audit against all stored words, with new sources only."""

import json
from pathlib import Path

from . import book_finish, book_stress, paronyms, relationship_review
from .promotion import workspace_paths
from .storage import atomic_json, read_database

AUDIT = "book_paronym_audit"


def _sources(live: Path, workspace: Path) -> set[int]:
    baseline, candidate = workspace_paths(workspace)
    with read_database(baseline) as old, read_database(candidate) as new:
        before = {r[0] for r in old.execute("SELECT id FROM lexemes")}
        added = {
            r["id"]: tuple(r)
            for r in new.execute(
                "SELECT id,lemma,pos FROM lexemes WHERE entry_type='word'"
            )
            if r["id"] not in before
        }
    # Once the audit has a snapshot, compare identities to that original
    # dictionary instead of allowing subsequent human edits to reopen work.
    snapshot = workspace / AUDIT / "source.db"
    with read_database(snapshot if snapshot.is_file() else live) as db:
        current = {
            r["id"]: tuple(r)
            for r in db.execute(
                "SELECT id,lemma,pos FROM lexemes WHERE entry_type='word'"
            )
            if r["id"] in added
        }
    if current != added:
        raise RuntimeError(
            "New book word identities differ from the promoted workspace"
        )
    return set(added)


def _prior(workspace: Path, book: str) -> dict | None:
    done = book_finish.receipt(workspace, book_finish.PARONYMS, book)
    if done:
        return {**done, "already_completed": True, "data_mutation": "none"}
    if not book_finish.required(workspace, book):
        return {"book": book, "legacy_not_required": True, "data_mutation": "none"}
    return None


def run(live: Path, workspace: Path, *, max_batches=None, **kwargs) -> dict:
    settings = book_stress._context(live, workspace)
    book = settings["book"]
    prior = _prior(workspace, book)
    if prior:
        return prior
    return paronyms.scan(
        live,
        workspace / AUDIT,
        model=settings["model"],
        source_ids=_sources(live, workspace),
        max_batches=max_batches,
        **kwargs
    )


def _book_proposals(live, workspace, book, model):
    """Retain useful book-only nominations, even when neither word is new."""
    path = workspace / "book_relationships_review.json"
    if not path.is_file():
        return []
    report = relationship_review.preview(live, path)
    if report["book"] != book:
        raise RuntimeError("Relationship report belongs to another book")
    result = []
    with read_database(workspace_paths(workspace)[1]) as db:
        query = paronyms.query_for(db)
        for row in report["validated"]:
            if row["type"] != "paronym":
                continue
            a, b, _, sa, sb = relationship_review._canonical(row)
            reason = row.get("reason", "")
            if not isinstance(reason, str) or not reason.strip():
                continue
            snapshot = paronyms.evidence(query, a, b)
            result.append(
                dict(
                    source_id=a,
                    target_id=b,
                    source_sense_id=sa,
                    target_sense_id=sb,
                    reason=paronyms.ordered_reason(reason, snapshot, row["source_id"]),
                    confidence=row.get("confidence", ""),
                    model=row.get("actual_model") or model,
                    snapshot=snapshot,
                )
            )
    return result


def apply(live: Path, workspace: Path, backups: Path, *, confirmed=False) -> dict:
    if not confirmed:
        raise ValueError("Explicit --confirm required")
    settings = book_stress._context(live, workspace)
    book = settings["book"]
    prior = _prior(workspace, book)
    if prior:
        return prior
    audit = workspace / AUDIT
    # A whole-dictionary or unrelated audit cannot accidentally be applied here.
    manifest = json.loads((audit / "manifest.json").read_text(encoding="utf-8"))
    if (
        manifest.get("policy") != paronyms.BOOK_POLICY
        or manifest.get("model") != settings["model"]
        or manifest.get("source_ids") != sorted(_sources(live, workspace))
    ):
        raise RuntimeError("Paronym checkpoint does not match the promoted book")
    result = paronyms.stage(
        live,
        audit,
        backups,
        confirmed=True,
        supplemental=_book_proposals(live, workspace, book, settings["model"]),
    )
    record = {"book": book, "completed": True, **result}
    atomic_json(workspace / book_finish.PARONYMS, record)
    return record
