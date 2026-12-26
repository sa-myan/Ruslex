"""Stage saved post-book stress AI votes for the existing human review UI.

No model calls. Unlike pronunciation records, these are untrusted advisory
suggestions, kept separate from OpenRussian options and never auto-applied.
"""
from __future__ import annotations

from lexicon_core.book_refs import table as reference_table

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .pronunciations import _backup, _check
from .storage import read_database, write_database
from . import stress_ai, book_finish

SCHEMA = """
CREATE TABLE IF NOT EXISTS pronunciation_ai_suggestions(
    book_id INTEGER NOT NULL REFERENCES books(id),
    lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    action TEXT NOT NULL CHECK(action IN ('select','suggest','review')),
    reading TEXT NOT NULL,
    reference_id TEXT NOT NULL DEFAULT '',
    confidence TEXT NOT NULL CHECK(confidence IN ('high','medium','low')),
    sense_ids_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    model TEXT NOT NULL,
    evidence_hash TEXT NOT NULL,
    staged_at TEXT NOT NULL,
    PRIMARY KEY(book_id,lexeme_id)
);
CREATE INDEX IF NOT EXISTS idx_pronunciation_ai_lexeme
    ON pronunciation_ai_suggestions(lexeme_id);
"""


def installed(db) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pronunciation_ai_suggestions'"
    ).fetchone() is not None


def _proposals(live: Path, reference: Path, workspace: Path, *, before_apply=False):
    if not before_apply and not (workspace / "headword_ai_completion.json").exists():
        raise RuntimeError("Finish book-stress-apply before staging AI suggestions")
    manifest_file = workspace / "stress_ai" / "headwords" / "manifest.json"
    if not manifest_file.exists():
        raise RuntimeError("Saved headword AI manifest is missing")
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    report = stress_ai.plan(live, reference, workspace, "headwords")
    if report["remaining"]:
        raise RuntimeError("Saved stress AI batches are incomplete")
    book = report["book"]
    if not book:
        raise RuntimeError("Headword AI results must be book-scoped")
    with read_database(live) as db:
        rows = db.execute("SELECT id FROM books WHERE title=?", (book,)).fetchall()
        if len(rows) != 1:
            raise RuntimeError("Book must resolve to exactly one edition")
        book_id = rows[0][0]
    return book_id, manifest["model"], report["review_preview"]


def _completed_stage(workspace: Path) -> dict | None:
    book = json.loads((workspace / "book-run-settings.json").read_text())["book"]
    return book_finish.receipt(workspace, book_finish.STRESS_SUGGESTIONS, book)


def preview(live: Path, reference: Path, workspace: Path) -> dict:
    prior = _completed_stage(workspace)
    if prior and not prior.get("legacy_not_recorded"):
        return {**prior, "already_staged": True, "data_mutation": "none"}
    return _preview(live, workspace, *_proposals(live, reference, workspace))


def _preview(live, workspace, book_id, model, proposals):
    counts = Counter(x["first"]["action"] for x in proposals)
    confidence = Counter(x["first"]["confidence"] for x in proposals)
    with read_database(live) as db:
        existing = {r[0] for r in db.execute(
            "SELECT lexeme_id FROM pronunciation_ai_suggestions WHERE book_id=?",
            (book_id,),
        )} if installed(db) else set()
        active = {}
        for row in db.execute(
            f"""SELECT l.id,l.human_status,l.entry_type,
                      EXISTS(SELECT 1 FROM lexeme_pronunciations p
                             WHERE p.lexeme_id=l.id
                               AND p.verification IN ('verified','source_backed')) verified
               FROM lexemes l WHERE l.id IN
                   (SELECT DISTINCT lp.lexeme_id FROM {reference_table(db)} lp
                    JOIN pages p ON p.id=lp.page_id WHERE p.book_id=?)""", (book_id,)
        ):
            active[row["id"]] = dict(row)
        eligible = {
            x["id"] for x in proposals if x["id"] in active
            and active[x["id"]]["human_status"] != "hidden"
            and active[x["id"]]["entry_type"] in ("word", "abbreviation")
            and not active[x["id"]]["verified"]
        }
    return {
        "book": json.loads((workspace / "book-run-settings.json").read_text())["book"],
        "model": model, "total_ai_cases": len(proposals),
        "by_action": dict(sorted(counts.items())),
        "by_confidence": dict(sorted(confidence.items())),
        "eligible_unresolved": len(eligible),
        "previously_staged": len(existing),
        "unstaged_eligible": len(eligible - existing),
        "source": "saved_AI_batches_not_independent_evidence",
        "new_model_calls": 0,
        "data_mutation": "none",
    }


def stage(live: Path, reference: Path, workspace: Path, backups: Path,
          *, confirmed: bool, before_apply=False) -> dict:
    if not confirmed:
        raise ValueError("Explicit --confirm required")
    prior = _completed_stage(workspace)
    if prior and not prior.get("legacy_not_recorded"):
        return {**prior, "already_staged": True, "new_suggestions": 0, "data_mutation": "none"}
    book_id, model, proposals = _proposals(live, reference, workspace, before_apply=before_apply)
    plan = _preview(live, workspace, book_id, model, proposals)
    if not plan["unstaged_eligible"]:
        return {**plan, "new_suggestions": 0, "already_staged": True,
                "data_mutation": "none"}
    backup = _backup(live, backups, "book-stress-suggestions")
    added = 0
    with write_database(live) as db:
        # executescript commits any open transaction; start the transaction
        # inside the script so schema and rows roll back together on failure.
        db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        for item in proposals:
            word_id = item["id"]
            original = item["first"]
            row = db.execute(
                """SELECT id,entry_type,human_status FROM lexemes WHERE id=?""",
                (word_id,),
            ).fetchone()
            if (not row or row["human_status"] == "hidden"
                    or row["entry_type"] not in ("word", "abbreviation")):
                continue
            if db.execute(
                """SELECT 1 FROM lexeme_pronunciations
                   WHERE lexeme_id=? AND verification IN ('verified','source_backed')""",
                (word_id,),
            ).fetchone():
                continue
            if not db.execute(
                f"""SELECT 1 FROM {reference_table(db)} lp JOIN pages p ON p.id=lp.page_id
                   WHERE lp.lexeme_id=? AND p.book_id=? LIMIT 1""",
                (word_id, book_id),
            ).fetchone():
                raise RuntimeError("AI suggestion was not attested in its book")
            if original["action"] != "review" and not original["reading"]:
                raise RuntimeError("Missing saved AI stressed spelling")
            if original["action"] == "review" and original["reading"]:
                raise RuntimeError("Review-only AI decision cannot claim a reading")
            # A parsed, evidence-validated model decision; never a pronunciation
            # record. Existing staged suggestions and human choices are retained.
            cursor = db.execute(
                """INSERT OR IGNORE INTO pronunciation_ai_suggestions
                   (book_id,lexeme_id,action,reading,reference_id,confidence,
                    sense_ids_json,reason,model,evidence_hash,staged_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (book_id, word_id, original["action"], original["reading"],
                 original["reference_id"], original["confidence"],
                 json.dumps(original["sense_ids"], ensure_ascii=False),
                 original["reason"], item.get("actual_model", model), item["evidence_hash"],
                 datetime.now(timezone.utc).isoformat()),
            )
            added += max(0, cursor.rowcount)
        _check(db)
    return {**plan, "new_suggestions": added, "backup": str(backup),
            "data_mutation": "advisory_review_suggestions_only"}


def installed_for_book(live: Path, book_id: int) -> bool:
    with read_database(live) as db:
        return installed(db)
