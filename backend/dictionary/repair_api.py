"""Permission checks belong to the API; all writes here are transactional."""

import json
from django.db import connections, transaction
from lexicon_core import repair
from .services import BadRequest


def connection():
    conn = connections["lexicon"]
    conn.ensure_connection()
    if not repair.installed(conn.connection):
        raise BadRequest("Run the core lexicon upgrade before using this feature")
    return conn.connection


@transaction.atomic(using="lexicon")
def delete_entry(word_id, actor):
    db = connection()
    found = repair.rows(db, "SELECT id,lemma,pos FROM lexemes WHERE id=?", (word_id,))
    if not found:
        raise LookupError("Entry no longer exists")
    event = repair.remove(
        db,
        "lexemes",
        "id=?",
        (word_id,),
        actor=actor,
        reason="Deleted entry",
        identity=found[0],
    )
    return {"id": word_id, "deleted": True, "undo_id": event}


@transaction.atomic(using="lexicon")
def undo(event_id, actor, editor):
    return repair.undo(connection(), event_id, actor, editor=editor)


def history(actor, editor, before=0):
    db = connection()
    if type(before) is not int or not 0 <= before < 2**63:
        raise BadRequest("Invalid Undo cursor")
    arguments = []
    conditions = ["status='available'"]
    if not editor:
        conditions.append("actor=?")
        arguments.append(actor)
    if before:
        conditions.append("id<?")
        arguments.append(before)
    items = repair.rows(
        db,
        "SELECT id,subject,reason,identity,created_at FROM _rx_recovery WHERE "
        + " AND ".join(conditions)
        + " ORDER BY id DESC LIMIT 100",
        arguments,
    )
    for item in items:
        item["label"] = json.loads(item.pop("identity")).get("lemma", item["subject"])
    return {"items": items, "next": items[-1]["id"] if len(items) == 100 else None}


@transaction.atomic(using="lexicon")
def reviewed(table, record_id, actor, expected=None, undo=False):
    if table not in {"senses", "examples", "patterns"}:
        raise BadRequest("Invalid record type")
    db = connection()
    found = repair.rows(
        db, f"SELECT * FROM {table} WHERE id=? AND active=1", (record_id,)
    )
    if not found:
        raise LookupError("Record is unavailable")
    value = found[0]
    content_hash = repair.fingerprint(repair.record_content(table, value))
    if expected is not None and expected != content_hash:
        raise BadRequest(
            "Content changed since this review opened; reload before reviewing"
        )
    if undo:
        saved = repair.rows(
            db,
            "SELECT * FROM _rx_review_undo WHERE kind=? AND item_id=?",
            ("content:" + table, record_id),
        )
        if not saved:
            raise BadRequest("No review decision to undo")
        previous = json.loads(saved[0]["previous_status"])
        current = repair.rows(
            db,
            "SELECT * FROM content_origins WHERE record_type=? AND record_id=?",
            (table, record_id),
        )[0]
        if current["reviewed_by"] != actor or current["reviewed_hash"] != content_hash:
            raise BadRequest("Review changed; Undo cannot overwrite it")
        db.execute(
            "UPDATE content_origins SET reviewed_hash=?,reviewed_by=?,reviewed_at=? WHERE record_type=? AND record_id=?",
            (
                previous.get("reviewed_hash"),
                previous.get("reviewed_by"),
                previous.get("reviewed_at"),
                table,
                record_id,
            ),
        )
        db.execute(
            "DELETE FROM _rx_review_undo WHERE kind=? AND item_id=?",
            ("content:" + table, record_id),
        )
        return {"reviewed": False}
    if not db.execute(
        "SELECT 1 FROM content_origins WHERE record_type=? AND record_id=?",
        (table, record_id),
    ).fetchone():
        repair.set_origin(db, table, record_id, "unknown")
    previous = repair.rows(
        db,
        "SELECT * FROM content_origins WHERE record_type=? AND record_id=?",
        (table, record_id),
    )[0]
    db.execute(
        "INSERT OR REPLACE INTO _rx_review_undo VALUES(?,?,?,?)",
        ("content:" + table, record_id, json.dumps(previous, ensure_ascii=False), "{}"),
    )
    db.execute(
        "UPDATE content_origins SET reviewed_hash=?,reviewed_by=?,reviewed_at=? WHERE record_type=? AND record_id=?",
        (content_hash, actor, repair.now(), table, record_id),
    )
    return {"reviewed": True}


def leisurely(after=0):
    db = connection()
    origins = {
        (r["record_type"], r["record_id"]): r
        for r in repair.rows(db, "SELECT * FROM content_origins")
    }
    entries = []
    for table in ("senses", "examples", "patterns"):
        parent = "r.lexeme_id" if table == "senses" else "s.lexeme_id"
        join = (
            ""
            if table == "senses"
            else "JOIN senses s ON s.id=r.sense_id AND s.active=1"
        )
        for row in repair.rows(
            db,
            f"SELECT r.*,l.lemma,l.id AS word_id FROM {table} r {join} JOIN lexemes l ON l.id={parent} WHERE r.active=1 AND l.human_status!='hidden' ORDER BY r.id",
        ):
            info = repair.origin(db, table, row, origins)
            if not info["reviewed"]:
                entries.append(
                    {
                        "table": table,
                        "id": row["id"],
                        "word_id": row["word_id"],
                        "lemma": row["lemma"],
                        "content": repair.record_content(table, row),
                        "fingerprint": repair.fingerprint(
                            repair.record_content(table, row)
                        ),
                        **info,
                    }
                )
    # Pick one record before looking up issue reports; never query every example
    # on every casual-review request.
    entries.sort(key=lambda r: (r["word_id"], r["table"], r["id"]))
    if not entries:
        return {"item": None}
    item = entries[after % len(entries)]
    for item in [item]:
        item["issues"] = []
        if item["table"] == "senses":
            continue
        source = repair.rows(
            db, f'SELECT sense_id FROM {item["table"]} WHERE id=?', (item["id"],)
        )[0]
        for report in repair.rows(
            db,
            "SELECT issues FROM quality_issues WHERE sense_id=? ORDER BY rowid DESC",
            (source["sense_id"],),
        ):
            issues = json.loads(report["issues"]).get(item["table"], [])
            key = "example_id" if item["table"] == "examples" else "pattern_id"
            item["issues"] = [
                i["reason"]
                for i in issues
                if i.get(key) == item["id"]
                and i.get("content_hash") == item["fingerprint"]
            ]
            if item["issues"]:
                break
    return {"item": item, "next": after + 1}
