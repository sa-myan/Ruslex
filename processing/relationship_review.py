"""Stage only unapproved book relationship proposals for in-app human review.

An untrusted model cannot insert edges into the live dictionary. Staging is
idempotent, backup-protected, and verifies identifiers, attestation and senses.
"""

from __future__ import annotations

from lexicon_core.book_refs import table as reference_table
from lexicon_core.repair import pair_evidence
from lexicon_core.relationships import SYMMETRIC, canonical, narrower, paronym_scopes

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from .pronunciations import _backup, _check
from .storage import read_database, write_database

from lexicon_core.review_schema import RELATIONSHIP_SCHEMA as SCHEMA


def installed(db) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='relationship_review_items'"
        ).fetchone()
        is not None
    )


def initialize(live: Path, backups: Path) -> dict:
    with read_database(live) as db:
        _check(db)
        if installed(db):
            return {"installed": True, "changed": False}
    backup = _backup(live, backups, "relationship-review-schema")
    with write_database(live) as db:
        db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        _check(db)
    return {"installed": True, "changed": True, "backup": str(backup)}


def _canonical(item: dict) -> tuple:
    return canonical(item["source_id"], item["target_id"], item["type"],
                     item.get("source_sense_id"), item.get("target_sense_id"))


def _fingerprint(item: dict) -> str:
    return hashlib.sha256(
        json.dumps(_canonical(item), ensure_ascii=False).encode()
    ).hexdigest()


def _valid(db, row: dict, book_id: int) -> bool:
    """Validate every proposed endpoint against CURRENT live dictionary rows."""
    try:
        source, target, kind, sid1, sid2 = _canonical(row)
    except (KeyError, TypeError):
        return False
    if (
        type(source) is not int
        or type(target) is not int
        or source < 1
        or target < 1
        or source == target
        or kind
        not in {"aspect_pair", "paronym", "synonym", "antonym", "derivation", "related"}
    ):
        return False
    for lid, sid in ((source, sid1), (target, sid2)):
        word = db.execute(
            "SELECT pos,aspect,human_status FROM lexemes WHERE id=?", (lid,)
        ).fetchone()
        if not word or word["human_status"] == "hidden":
            return False
        if sid is not None and (
            type(sid) is not int
            or not db.execute(
                "SELECT 1 FROM senses WHERE id=? AND lexeme_id=? AND active=1",
                (sid, lid),
            ).fetchone()
        ):
            return False
    # The original source must be associated with the selected book.
    if not db.execute(
        f"""SELECT 1 FROM {reference_table(db)} lp JOIN pages p ON p.id=lp.page_id
           WHERE lp.lexeme_id=? AND p.book_id=? LIMIT 1""",
        (row["source_id"], book_id),
    ).fetchone():
        return False
    if kind == "aspect_pair":
        words = db.execute(
            "SELECT pos,aspect FROM lexemes WHERE id IN (?,?)", (source, target)
        ).fetchall()
        if len(words) != 2 or any(w["pos"] not in ("VERB", "INFN") for w in words):
            return False
        if {w["aspect"] for w in words} != {"imperfective", "perfective"}:
            return False
    return True


def _live_relation(db, key: tuple) -> bool:
    a, b, kind, sid1, sid2 = key
    if db.execute(
        """SELECT 1 FROM lexeme_relations
           WHERE source_lexeme_id=? AND target_lexeme_id=? AND relation_type=?
             AND source_sense_id IS ? AND target_sense_id IS ?""",
        (a, b, kind, sid1, sid2),
    ).fetchone():
        return True
    if kind in SYMMETRIC:
        return bool(
            db.execute(
                """SELECT 1 FROM lexeme_relations
               WHERE source_lexeme_id=? AND target_lexeme_id=? AND relation_type=?
                 AND source_sense_id IS ? AND target_sense_id IS ?""",
                (b, a, kind, sid2, sid1),
            ).fetchone()
        )
    return False


def existing_paronym_review(db, key: tuple, *, generic=False, dedicated=False) -> bool:
    """Preserve existing human decisions and avoid a second card for the same scope."""
    a, b, kind, sid1, sid2 = key
    if kind != "paronym":
        return False
    for table, enabled, extra in (
        ("relationship_review_items", generic, "relation_type='paronym' AND "),
        ("paronym_review_items", dedicated, ""),
    ):
        if enabled and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone() and db.execute(
            f"""SELECT 1 FROM {table} WHERE {extra}
                ((source_lexeme_id=? AND target_lexeme_id=?
                    AND source_sense_id IS ? AND target_sense_id IS ?)
                 OR (source_lexeme_id=? AND target_lexeme_id=?
                    AND source_sense_id IS ? AND target_sense_id IS ?)) LIMIT 1""",
            (a, b, sid1, sid2, b, a, sid2, sid1),
        ).fetchone():
            return True
    return False


def preview(live: Path, report_file: Path) -> dict:
    data = json.loads(report_file.read_text(encoding="utf-8"))
    if not isinstance(data.get("needs_review"), list):
        raise ValueError("Incomplete relationship report")
    with read_database(live) as db:
        books = db.execute(
            "SELECT id FROM books WHERE title=?", (data["book"],)
        ).fetchall()
        if len(books) != 1:
            raise ValueError("Relationship report must identify a unique imported book")
        book_id = books[0][0]
        valid, rejected, seen = [], 0, set()
        for row in data["needs_review"]:
            if not isinstance(row, dict) or not _valid(db, row, book_id):
                rejected += 1
                continue
            key = _canonical(row)
            if key in seen or _live_relation(db, key) or existing_paronym_review(db, key, dedicated=True):
                continue
            seen.add(key)
            valid.append(row)
        return {
            "book": data["book"],
            "book_id": book_id,
            "validated": valid,
            "discarded_invalid": rejected,
            "data_mutation": "none",
        }


def stage(live: Path, report_file: Path, backups: Path, *, confirmed: bool, dedicated_paronyms=False) -> dict:
    if not confirmed:
        raise ValueError("Explicit --confirm required")
    report = preview(live, report_file)
    if dedicated_paronyms:
        # The original book report remains intact for the dedicated stage.
        report["validated"] = [
            r for r in report["validated"]
            if r["type"] != "paronym" or not (r.get("reason") or "").strip()
        ]
    with read_database(live) as db:
        if not installed(db):
            raise RuntimeError("Initialize relationship review storage first")
    if not report["validated"]:
        return {"new_items": 0, "discarded_invalid": report["discarded_invalid"]}
    backup = _backup(live, backups, "relationship-proposals")
    count = 0
    with write_database(live) as db:
        db.execute("BEGIN IMMEDIATE")
        scopes = paronym_scopes(db, pending=True)
        for row in sorted(report["validated"], key=lambda r: _canonical(r)[3:].count(None)):
            if not _valid(db, row, report["book_id"]):
                raise RuntimeError("Relationship proposal changed during staging")
            key = _canonical(row)
            if _live_relation(db, key) or existing_paronym_review(db, key, dedicated=True):
                continue
            if key[2] == "paronym":
                if narrower(scopes[key[:2]], key[3:]):
                    continue
                scopes[key[:2]].add(key[3:])
            why = row.get("review_reason") or row.get("reason", "")
            if not isinstance(why, str):
                why = ""
            cur = db.execute(
                """INSERT OR IGNORE INTO relationship_review_items
                   (proposal_key,book_id,source_lexeme_id,target_lexeme_id,
                    relation_type,source_sense_id,target_sense_id,reason,created_at,source_snapshot,confidence)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    _fingerprint(row),
                    report["book_id"],
                    *key,
                    why[:400],
                    datetime.now(timezone.utc).isoformat(),
                    json.dumps(
                        pair_evidence(db, key[0], key[1]),
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    row.get("confidence", ""),
                ),
            )
            count += max(0, cur.rowcount)
        _check(db)
    return {
        "new_items": count,
        "discarded_invalid": report["discarded_invalid"],
        "backup": str(backup),
        "data_mutation": "relationship_review_staged",
    }
