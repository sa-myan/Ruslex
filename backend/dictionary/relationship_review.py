"""Single-purpose, permission-gated relationship proposal review.

Approval creates one validated lexical relationship atomically; rejection and
deferral preserve the proposal and rationale for later inspection.
"""

from __future__ import annotations
import json
from lexicon_core import repair, relationships
from lexicon_core.paronym_explanations import legacy_snapshot

from django.db import connections, transaction

from .query_helpers import LEXICON, legacy_rows
from .services import BadRequest

REVIEWABLE = """FROM relationship_review_items r
    JOIN lexemes s ON s.id=r.source_lexeme_id
    JOIN lexemes t ON t.id=r.target_lexeme_id
    LEFT JOIN senses ss ON ss.id=r.source_sense_id
    LEFT JOIN senses ts ON ts.id=r.target_sense_id
    JOIN books b ON b.id=r.book_id
    WHERE s.human_status!='hidden' AND t.human_status!='hidden' """


def installed() -> bool:
    with connections[LEXICON].cursor() as cur:
        cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='relationship_review_items'"
        )
        return cur.fetchone() is not None


def counts() -> dict[str, int]:
    if not installed():
        return {"pending": 0, "deferred": 0, "approved": 0, "rejected": 0}
    return {
        row["review_status"]: row["n"]
        for row in legacy_rows(
            "SELECT r.review_status,COUNT(*) AS n "
            + REVIEWABLE
            + " GROUP BY r.review_status"
        )
    }


def next_review(queue: str = "pending", after: int = 0, *, review_id=None) -> dict:
    where = {
        "pending": ("pending",),
        "deferred": ("deferred",),
        "all": ("pending", "deferred"),
        "done": ("approved", "rejected"),
    }
    if queue not in where or type(after) is not int or after < 0:
        raise BadRequest("Invalid relationship review queue or cursor")
    totals = counts()
    if not installed():
        return {"installed": False, "item": None, "counts": totals, "total": 0}
    valid = where[queue]
    placeholders = ",".join("%s" for _ in valid)
    sql = (
        "SELECT r.id,r.source_lexeme_id,r.target_lexeme_id,r.relation_type,"
        "r.source_sense_id,r.target_sense_id,r.reason,r.notes,r.review_status,r.confidence,r.source_snapshot,"
        "s.lemma AS source_lemma,t.lemma AS target_lemma,"
        "ss.meaning AS source_meaning,ts.meaning AS target_meaning,"
        "b.title AS book_title,b.edition AS book_edition "
        + REVIEWABLE
        + f" AND r.review_status IN ({placeholders})"
    )
    if review_id is not None:
        rows = legacy_rows(sql + " AND r.id=%s", [*valid, review_id])
        if not rows:
            raise LookupError("This decision is no longer available. Refresh the list.")
    else:
        rows = legacy_rows(sql + " AND r.id>%s ORDER BY r.id LIMIT 1", [*valid, after])
        if not rows:
            rows = legacy_rows(sql + " ORDER BY r.id LIMIT 1", list(valid))
    item = rows[0] if rows else None
    if item:
        conn = connections[LEXICON]
        conn.ensure_connection()
        saved = item.pop("source_snapshot")
        try:
            snapshot = json.loads(saved) if saved else None
        except (ValueError, TypeError):
            snapshot = None
        item["stale"] = snapshot != repair.pair_evidence(
            conn.connection, item["source_lexeme_id"], item["target_lexeme_id"]
        )
        item["source_pages"] = legacy_rows(
            """SELECT p.id AS page_id,p.pdf_page,p.printed_page,b.title,
                      l.id AS lexeme_id,l.lemma,lp.surface,lp.context
               FROM relationship_review_items r
               JOIN lexemes l ON l.id IN (r.source_lexeme_id,r.target_lexeme_id)
               JOIN lexeme_pages lp ON lp.lexeme_id=l.id
               JOIN pages p ON p.id=lp.page_id AND p.book_id=r.book_id
               JOIN books b ON b.id=p.book_id
               WHERE r.id=%s
               ORDER BY lp.count DESC,p.pdf_page,l.id LIMIT 6""",
            [item["id"]],
        )
    return {
        "installed": True,
        "item": item,
        "counts": totals,
        "total": sum(totals.get(x, 0) for x in valid),
    }


@transaction.atomic(using=LEXICON)
def decide(
    item_id: int, action: object, notes: object = "", *, actor="manual", expected_status=None, manual_scope=None
) -> dict:
    if not installed():
        raise BadRequest("Relationship review is not initialized")
    if type(item_id) is not int or item_id < 1:
        raise BadRequest("Invalid relationship proposal")
    if action not in {"approve", "reject", "defer", "undo"}:
        raise BadRequest("Invalid relationship review action")
    if not isinstance(notes, str) or len(notes) > 1000:
        raise BadRequest("Review notes must be up to 1000 characters")
    connection = connections[LEXICON]
    connection.ensure_connection()
    db = connection.connection
    if action == "undo":
        if expected_status is not None and not db.execute(
            "SELECT 1 FROM relationship_review_items WHERE id=? AND review_status=?",
            (item_id, str(expected_status)),
        ).fetchone():
            raise BadRequest("This decision changed. Refresh the list.")
        events = repair.rows(
            db,
            "SELECT * FROM _rx_review_undo WHERE kind='relationship' AND item_id=?",
            (item_id,),
        )
        if not events:
            raise BadRequest("No decision to undo")
        event = events[0]
        created = json.loads(event["created_relation"])
        removed = created.pop("_removed_synonyms", [])
        if created:
            created = legacy_snapshot(created)
            current = repair.rows(
                db, "SELECT * FROM lexeme_relations WHERE id=?", (created["id"],)
            )
            if current != [created]:
                raise BadRequest(
                    "The relationship changed; Undo would overwrite later work"
                )
            db.execute("DELETE FROM lexeme_relations WHERE id=?", (created["id"],))
        if removed:
            from .paronym_review import restore_synonyms
            with connection.cursor() as cur:
                restore_synonyms(cur, removed)
        db.execute(
            "UPDATE relationship_review_items SET review_status=?,reviewed_at=NULL WHERE id=?",
            (event["previous_status"], item_id),
        )
        db.execute(
            "DELETE FROM _rx_review_undo WHERE kind='relationship' AND item_id=?",
            (item_id,),
        )
        return {"id": item_id, "status": event["previous_status"]}
    created = "{}"
    with connections[LEXICON].cursor() as cur:
        cur.execute(
            """SELECT source_lexeme_id,target_lexeme_id,relation_type,
                      source_sense_id,target_sense_id,review_status,book_id
               FROM relationship_review_items WHERE id=%s""",
            [item_id],
        )
        row = cur.fetchone()
        if row is None:
            raise BadRequest("Relationship proposal no longer exists")
        a, b, kind, sid_a, sid_b, status, book_id = row
        if status not in {"pending", "deferred"}:
            raise BadRequest("Decision is final; no silent rewriting of reviewed items")
        approved = action == "approve"
        if approved:
            removed = []
            if manual_scope is not None:
                sid_a, sid_b = manual_scope
                if kind=="paronym":
                    from .paronym_data import synonyms, replacement_synonyms
                    removed = replacement_synonyms(synonyms(legacy_rows,a,b),a,sid_a,sid_b)
                    for old in removed:
                        cur.execute("DELETE FROM lexeme_relations WHERE id=%s",[old["id"]])
            elif repair.installed(db):
                saved = repair.rows(
                    db,
                    "SELECT source_snapshot FROM relationship_review_items WHERE id=?",
                    (item_id,),
                )[0]["source_snapshot"]
                if not saved or json.loads(saved) != repair.pair_evidence(db, a, b):
                    raise BadRequest(
                        "Words or meanings changed since staging; refresh this proposal before approval"
                    )
            # The proposal must still be associated with the source book.
            from lexicon_core.book_refs import table as reference_table
            cur.execute(
                f"""SELECT 1 FROM {reference_table(db)} lp JOIN pages p ON p.id=lp.page_id
                   WHERE p.book_id=%s AND lp.lexeme_id IN (%s,%s) LIMIT 1""",
                [book_id, a, b],
            )
            if cur.fetchone() is None:
                raise BadRequest("Book association for the proposal is missing")
            cur.execute(
                "SELECT pos,aspect,human_status FROM lexemes WHERE id IN (%s,%s)",
                [a, b],
            )
            words = cur.fetchall()
            if len(words) != 2 or any(w[2] == "hidden" for w in words):
                raise BadRequest("A proposed word is missing or hidden")
            for lid, sid in ((a, sid_a), (b, sid_b)):
                if sid is not None:
                    cur.execute(
                        "SELECT 1 FROM senses WHERE id=%s AND lexeme_id=%s AND active=1",
                        [sid, lid],
                    )
                    if cur.fetchone() is None:
                        raise BadRequest("A proposed meaning has changed")
            if kind == "aspect_pair" and (
                any(w[0] not in ("VERB", "INFN") for w in words)
                or {w[1] for w in words} != {"perfective", "imperfective"}
            ):
                raise BadRequest("Aspect partners must be opposite-aspect verbs")
            try:
                insert = relationships.check_change(
                    db, a, b, kind, sid_a, sid_b, allow_existing=True
                )
            except ValueError as exc:
                raise BadRequest(str(exc)) from exc
            if insert:
                cur.execute(
                    """INSERT INTO lexeme_relations
                       (source_lexeme_id,target_lexeme_id,relation_type,
                        source_sense_id,target_sense_id,notes)
                       VALUES(%s,%s,%s,%s,%s,%s)""",
                    [
                        a,
                        b,
                        kind,
                        sid_a,
                        sid_b,
                        (
                            "Approved from book relationship review"
                            + (": " + notes.strip() if notes.strip() else "")
                        )[:1000],
                    ],
                )
                relation = repair.rows(
                    db, "SELECT * FROM lexeme_relations WHERE id=last_insert_rowid()"
                )
                if relation:
                    if removed:
                        relation[0]["_removed_synonyms"] = removed
                    created = json.dumps(
                        relation[0], ensure_ascii=False, sort_keys=True
                    )
        if repair.installed(db):
            db.execute(
                "INSERT OR REPLACE INTO _rx_review_undo VALUES('relationship',?,?,?)",
                (item_id, status, created),
            )
        new_status = {"approve": "approved", "reject": "rejected", "defer": "deferred"}[
            action
        ]
        cur.execute(
            """UPDATE relationship_review_items SET
               review_status=%s,notes=%s,reviewed_at=datetime('now'),reviewer=%s
               WHERE id=%s""",
            [new_status, notes.strip(), actor, item_id],
        )
    return {"id": item_id, "status": new_status}
