"""Resume a per-book paronym audit against all stored words, with new sources only."""
import json
from pathlib import Path

from . import book_finish, book_stress, paronyms
from .promotion import workspace_paths
from .storage import atomic_json, read_database

AUDIT = "book_paronym_audit"


def _sources(live: Path, workspace: Path) -> set[int]:
    baseline, candidate = workspace_paths(workspace)
    with read_database(baseline) as old, read_database(candidate) as new:
        before = {r[0] for r in old.execute("SELECT id FROM lexemes")}
        added = {r["id"]: tuple(r) for r in new.execute(
            "SELECT id,lemma,pos FROM lexemes WHERE entry_type='word'"
        ) if r["id"] not in before}
    # Once the audit has a snapshot, compare identities to that original
    # dictionary instead of allowing subsequent human edits to reopen work.
    snapshot = workspace / AUDIT / "source.db"
    with read_database(snapshot if snapshot.is_file() else live) as db:
        current = {r["id"]: tuple(r) for r in db.execute(
            "SELECT id,lemma,pos FROM lexemes WHERE entry_type='word'"
        ) if r["id"] in added}
    if current != added:
        raise RuntimeError("New book word identities differ from the promoted workspace")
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
    return paronyms.scan(live, workspace / AUDIT, model=settings["model"],
                         source_ids=_sources(live, workspace),
                         max_batches=max_batches, **kwargs)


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
    if (manifest.get("policy") != paronyms.BOOK_POLICY
            or manifest.get("model") != settings["model"]
            or manifest.get("source_ids") != sorted(_sources(live, workspace))):
        raise RuntimeError("Paronym checkpoint does not match the promoted book")
    result = paronyms.stage(live, audit, backups, confirmed=True)
    record = {"book": book, "completed": True, **result}
    atomic_json(workspace / book_finish.PARONYMS, record)
    return record
