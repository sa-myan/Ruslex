"""Compact, editor-gated semantic sense comparison and reversible decisions."""

from __future__ import annotations

import hashlib
import json

from django.db import connections, transaction

from .query_helpers import LEXICON, legacy_rows
from .query_detail import _sense_rows

STATUSES = {"pending", "deferred", "kept", "merged", "rejected"}
QUEUES = {
    "pending": ("pending",),
    "deferred": ("deferred",),
    "all": ("pending", "deferred"),
    "done": ("kept", "merged", "rejected"),
}
TRANSFER_TABLES = {
    "examples": ("russian", "english", "active"),
    "patterns": ("pattern", "active"),
}


def installed() -> bool:
    with connections[LEXICON].cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sense_cleanup_items'"
        )
        return cursor.fetchone() is not None


def _counts() -> dict:
    return {
        row["status"]: row["n"]
        for row in legacy_rows(
            "SELECT status,COUNT(*) n FROM sense_cleanup_items GROUP BY status"
        )
    }


def _detail(item_id: int) -> dict:
    rows = legacy_rows(
        """SELECT i.*,l.lemma,l.pos,s.meaning,s.description,s.active,
                  orig.meaning AS original_meaning
           FROM sense_cleanup_items i
           JOIN senses s ON s.id=i.sense_id
           JOIN lexemes l ON l.id=i.lexeme_id
           LEFT JOIN senses orig ON orig.id=i.source_sense_id
           WHERE i.sense_id=%s""",
        [item_id],
    )
    if not rows:
        raise LookupError("Sense cleanup item not found")
    item = rows[0]
    senses = _sense_rows(item["lexeme_id"], include_archived=True)
    candidate = next((s for s in senses if s["id"] == item_id), None)
    if not candidate:
        raise LookupError("Candidate sense not found")
    # Include inactive senses as context, but allow merge only into active
    # ones; the UI marks them clearly and only active senses have a button.
    other_senses = [s for s in senses if s["id"] != item_id]
    unfinished = {
        row["sense_id"]
        for row in legacy_rows(
            """SELECT sense_id FROM sense_cleanup_items
               WHERE lexeme_id=%s AND status IN ('pending','deferred')""",
            [item["lexeme_id"]],
        )
    }
    item["mergeable_ids"] = [
        sense["id"]
        for sense in other_senses
        if sense["active"] and sense["id"] not in unfinished
    ]
    source_id = item["source_lexeme_id"] or item["lexeme_id"]
    evidence = legacy_rows(
        """SELECT p.id AS page_id,b.title,p.pdf_page,p.printed_page,lp.surface,lp.context
           FROM lexeme_pages lp JOIN pages p ON p.id=lp.page_id
           JOIN books b ON b.id=p.book_id WHERE lp.lexeme_id=%s
           ORDER BY lp.count DESC,p.id LIMIT 4""",
        [source_id],
    )
    # Do not display a recommendation targeting a deleted, foreign, or
    # inactive sense as though it were still actionable.
    valid_ids = set(item["mergeable_ids"])
    if (
        item["suggested_action"] == "merge"
        and item["suggested_target_id"] not in valid_ids
    ):
        item["suggested_action"] = ""
        item["suggested_target_id"] = None
        item["suggested_reason"] = "Previous suggestion is no longer applicable."
    item["candidate"] = candidate
    item["existing_senses"] = other_senses
    item["sources"] = evidence
    return item


def next_review(queue: str = "pending", after: int = 0, find: str = "") -> dict:
    if queue not in QUEUES:
        raise ValueError("Invalid semantic review queue")
    if type(after) is not int or after < 0:
        raise ValueError("Invalid cursor")
    if len(find) > 150:
        raise ValueError("Search is too long")
    if not installed():
        return {"installed": False, "total": 0, "counts": {}, "item": None}
    counts = _counts()
    total = sum(counts.get(status, 0) for status in QUEUES[queue])
    status_sql = ",".join(["%s"] * len(QUEUES[queue]))
    parameters = list(QUEUES[queue])
    base = (
        "SELECT i.sense_id FROM sense_cleanup_items i "
        "JOIN lexemes l ON l.id=i.lexeme_id "
        f"WHERE i.status IN ({status_sql})"
    )
    if find.strip():
        target = find.strip().removeprefix("#")
        # Jump by candidate sense ID, by canonical lexeme ID or by lemma.
        # Exact-only matching avoids accidental jumps to unrelated words.
        if target.isdigit():
            rows = legacy_rows(
                """SELECT i.sense_id FROM sense_cleanup_items i
                   WHERE i.sense_id=%s OR i.lexeme_id=%s
                   ORDER BY CASE WHEN i.sense_id=%s THEN 0 ELSE 1 END,
                            i.sense_id LIMIT 1""",
                [int(target), int(target), int(target)],
            )
        else:
            rows = legacy_rows(
                """SELECT i.sense_id FROM sense_cleanup_items i
                   JOIN lexemes l ON l.id=i.lexeme_id
                   WHERE l.lemma=%s COLLATE NOCASE
                   ORDER BY CASE WHEN i.status IN ('pending','deferred')
                            THEN 0 ELSE 1 END,i.sense_id LIMIT 1""",
                [target],
            )
    else:
        rows = legacy_rows(
            base + " AND i.sense_id>%s ORDER BY i.sense_id LIMIT 1",
            parameters + [after],
        )
        if not rows:
            rows = legacy_rows(base + " ORDER BY i.sense_id LIMIT 1", parameters)
    item = _detail(rows[0]["sense_id"]) if rows else None
    return {"installed": True, "total": total, "counts": counts, "item": item}


def _fingerprint(values: tuple | list) -> str:
    return hashlib.sha256(
        json.dumps(list(values), ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def _transfer(cur, candidate_id: int, destination_id: int) -> int:
    """Copy only missing children; ledger allows guarded undo of our inserts."""
    created = 0
    for table, cols in TRANSFER_TABLES.items():
        names = ",".join(cols)
        cur.execute(f"SELECT {names} FROM {table} WHERE sense_id=%s", [candidate_id])
        for record in cur.fetchall():
            value = tuple(record)
            condition = " AND ".join(f"{c}=%s" for c in cols)
            cur.execute(
                f"SELECT 1 FROM {table} WHERE sense_id=%s AND {condition} LIMIT 1",
                [destination_id, *value],
            )
            if cur.fetchone():
                continue
            placeholders = ",".join(["%s"] * (len(cols) + 1))
            cur.execute(
                f"INSERT INTO {table}(sense_id,{names}) VALUES({placeholders})",
                [destination_id, *value],
            )
            new_id = cur.lastrowid
            cur.execute(
                """INSERT INTO sense_cleanup_transfers(
                   sense_id,target_sense_id,kind,record_id,fingerprint)
                   VALUES(%s,%s,%s,%s,%s)""",
                [candidate_id, destination_id, table, new_id, _fingerprint(value)],
            )
            created += 1
    cur.execute("SELECT tag_id FROM sense_tags WHERE sense_id=%s", [candidate_id])
    for (tag_id,) in cur.fetchall():
        cur.execute(
            "SELECT 1 FROM sense_tags WHERE sense_id=%s AND tag_id=%s",
            [destination_id, tag_id],
        )
        if cur.fetchone():
            continue
        cur.execute(
            "INSERT INTO sense_tags(sense_id,tag_id) VALUES(%s,%s)",
            [destination_id, tag_id],
        )
        cur.execute(
            """INSERT INTO sense_cleanup_transfers(
               sense_id,target_sense_id,kind,record_id,fingerprint)
               VALUES(%s,%s,'sense_tags',%s,%s)""",
            [candidate_id, destination_id, tag_id, _fingerprint((tag_id,))],
        )
        created += 1
    return created


def _undo_transfer(cur, item_id: int) -> int:
    cur.execute(
        """SELECT id,target_sense_id,kind,record_id,fingerprint
           FROM sense_cleanup_transfers WHERE sense_id=%s ORDER BY id DESC""",
        [item_id],
    )
    transfers = cur.fetchall()
    # Validate the entire group BEFORE deleting any of it.
    for _, target, kind, record_id, expected in transfers:
        if kind == "sense_tags":
            cur.execute(
                "SELECT tag_id FROM sense_tags WHERE sense_id=%s AND tag_id=%s",
                [target, record_id],
            )
            fetched = cur.fetchone()
            value = (fetched[0],) if fetched else None
        else:
            cols = TRANSFER_TABLES[kind]
            cur.execute(
                f"SELECT sense_id,{','.join(cols)} FROM {kind} WHERE id=%s",
                [record_id],
            )
            fetched = cur.fetchone()
            value = tuple(fetched[1:]) if fetched and fetched[0] == target else None
        if value is None or _fingerprint(value) != expected:
            raise ValueError(
                "Transferred content has changed. Review manually before undo."
            )
    for ledger_id, target, kind, record_id, _ in transfers:
        if kind == "sense_tags":
            cur.execute(
                "DELETE FROM sense_tags WHERE sense_id=%s AND tag_id=%s",
                [target, record_id],
            )
        else:
            cur.execute(f"DELETE FROM {kind} WHERE id=%s", [record_id])
        cur.execute("DELETE FROM sense_cleanup_transfers WHERE id=%s", [ledger_id])
    return len(transfers)


@transaction.atomic(using=LEXICON)
def decide(
    item_id: int, action: str, target_id: int | None = None, notes: str = ""
) -> dict:
    if not installed():
        raise LookupError("Semantic review is not initialized")
    if action not in {"merge", "keep", "reject", "defer", "undo"}:
        raise ValueError("Invalid sense review decision")
    if type(item_id) is not int or item_id <= 0:
        raise ValueError("Invalid sense ID")
    if type(notes) is not str or len(notes) > 1000:
        raise ValueError("Note must be text of at most 1000 characters")
    if action != "merge" and target_id is not None:
        raise ValueError("Only merge can specify a target sense")
    if action == "merge" and (type(target_id) is not int or target_id <= 0):
        raise ValueError("Choose an active target sense")
    with connections[LEXICON].cursor() as cur:
        cur.execute(
            """SELECT i.lexeme_id,i.status,i.merge_target_id,i.initial_active,s.active
               FROM sense_cleanup_items i JOIN senses s ON s.id=i.sense_id
               WHERE i.sense_id=%s""",
            [item_id],
        )
        item = cur.fetchone()
        if not item:
            raise LookupError("Sense cleanup item not found")
        lexeme_id, old_status, old_target, initial_active, active = item
        if action == "undo":
            if old_status in {"pending"}:
                raise ValueError("This item is already pending")
            removed = _undo_transfer(cur, item_id)
            cur.execute(
                "UPDATE senses SET active=%s WHERE id=%s", [initial_active, item_id]
            )
            cur.execute(
                """UPDATE sense_cleanup_items
                   SET status='pending',merge_target_id=NULL,notes='',
                       reviewed_at=NULL WHERE sense_id=%s""",
                [item_id],
            )
            cur.execute(
                """INSERT INTO sense_cleanup_history(sense_id,action,merge_target_id,notes)
                   VALUES(%s,'undo',%s,%s)""",
                [item_id, old_target, notes.strip()],
            )
            return {
                "id": item_id,
                "status": "pending",
                "transferred_records_undone": removed,
            }

        if old_status not in {"pending", "deferred"}:
            raise ValueError(
                "Already reviewed. Undo the previous decision to change it."
            )
        if action == "merge":
            if target_id == item_id:
                raise ValueError("Cannot merge a sense into itself")
            cur.execute(
                """SELECT 1 FROM senses WHERE id=%s AND lexeme_id=%s AND active=1""",
                [target_id, lexeme_id],
            )
            if not cur.fetchone():
                raise ValueError(
                    "The merge target must be an active sense of the same word"
                )
            cur.execute(
                """SELECT 1 FROM sense_cleanup_items
                   WHERE sense_id=%s AND status IN ('pending','deferred')""",
                [target_id],
            )
            if cur.fetchone():
                raise ValueError("Review the target sense before merging into it")
            transferred = _transfer(cur, item_id, target_id)
            cur.execute("UPDATE senses SET active=0 WHERE id=%s", [item_id])
            new_status = "merged"
        elif action == "keep":
            cur.execute("UPDATE senses SET active=1 WHERE id=%s", [item_id])
            transferred = 0
            new_status = "kept"
        elif action == "reject":
            cur.execute("UPDATE senses SET active=0 WHERE id=%s", [item_id])
            transferred = 0
            new_status = "rejected"
        else:
            transferred = 0
            new_status = "deferred"
        cur.execute(
            """UPDATE sense_cleanup_items SET status=%s,merge_target_id=%s,
               notes=%s,reviewed_at=datetime('now') WHERE sense_id=%s""",
            [
                new_status,
                target_id if action == "merge" else None,
                notes.strip(),
                item_id,
            ],
        )
        cur.execute(
            """INSERT INTO sense_cleanup_history(sense_id,action,merge_target_id,notes)
               VALUES(%s,%s,%s,%s)""",
            [
                item_id,
                new_status,
                target_id if action == "merge" else None,
                notes.strip(),
            ],
        )
    return {"id": item_id, "status": new_status, "records_transferred": transferred}
