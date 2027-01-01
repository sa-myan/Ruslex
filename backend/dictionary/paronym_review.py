"""Whole-dictionary paronym decisions, synonym replacement and guarded undo."""

from __future__ import annotations

import json
from lexicon_core.paronym_explanations import legacy_snapshot
from django.db import connections, transaction

from .paronym_data import evidence, synonyms, replacement_synonyms
from .query_helpers import LEXICON, legacy_rows
from .services import BadRequest, save_relation


def installed() -> bool:
    return bool(
        legacy_rows(
            "SELECT 1 AS ok FROM sqlite_master WHERE type='table' AND name='paronym_review_items'"
        )
    )


def counts() -> dict:
    if not installed():
        return {}
    return {
        row["review_status"]: row["n"]
        for row in legacy_rows(
            "SELECT review_status,COUNT(*) AS n FROM paronym_review_items GROUP BY review_status"
        )
    }


def next_review(queue: str = "pending", after: int = 0, *, review_id=None) -> dict:
    queues = {
        "pending": ("pending",),
        "deferred": ("deferred",),
        "all": ("pending", "deferred"),
        "done": ("approved", "rejected"),
    }
    if queue not in queues or type(after) is not int or after < 0:
        raise BadRequest("Invalid paronym review queue or cursor")
    totals = counts()
    if not installed():
        return {"installed": False, "item": None, "counts": totals, "total": 0}
    statuses = queues[queue]
    placeholders = ",".join("%s" for _ in statuses)
    sql = (
        "SELECT r.*,s.lemma AS source_lemma,t.lemma AS target_lemma,"
        "ss.meaning AS source_meaning,ts.meaning AS target_meaning "
        "FROM paronym_review_items r JOIN lexemes s ON s.id=r.source_lexeme_id "
        "JOIN lexemes t ON t.id=r.target_lexeme_id "
        "LEFT JOIN senses ss ON ss.id=r.source_sense_id LEFT JOIN senses ts ON ts.id=r.target_sense_id "
        f"WHERE r.review_status IN ({placeholders})"
    )
    if review_id is not None:
        rows = legacy_rows(
            sql + " AND r.id=%s AND s.human_status!='hidden' AND t.human_status!='hidden'",
            [*statuses, review_id],
        )
        if not rows:
            raise LookupError("This decision is no longer available. Refresh the list.")
    else:
        rows = legacy_rows(sql + " AND r.id>%s ORDER BY r.id LIMIT 1", [*statuses, after])
        if not rows:
            rows = legacy_rows(sql + " ORDER BY r.id LIMIT 1", list(statuses))
    item = rows[0] if rows else None
    if item:
        item["relation_type"] = "paronym"
        item["book_title"] = "Whole dictionary"
        item["book_edition"] = ""
        item["synonym_links"] = synonyms(
            legacy_rows, item["source_lexeme_id"], item["target_lexeme_id"]
        )
        all_synonyms = item["synonym_links"]
        item["synonym_links"] = replacement_synonyms(
            all_synonyms,
            item["source_lexeme_id"],
            item["source_sense_id"],
            item["target_sense_id"],
        )
        item["preserved_synonym_count"] = len(all_synonyms) - len(item["synonym_links"])
        try:
            snapshot = json.loads(item["source_snapshot"])
        except (ValueError, TypeError):
            snapshot = None
        item["stale"] = evidence(
            legacy_rows, item["source_lexeme_id"], item["target_lexeme_id"]
        ) != snapshot
        item["source_pages"] = legacy_rows(
            """SELECT p.id AS page_id,p.pdf_page,p.printed_page,b.title,
                      l.id AS lexeme_id,l.lemma,lp.surface,lp.context
               FROM lexeme_pages lp JOIN lexemes l ON l.id=lp.lexeme_id
               JOIN pages p ON p.id=lp.page_id JOIN books b ON b.id=p.book_id
               WHERE lp.lexeme_id IN (%s,%s)
               ORDER BY lp.count DESC,p.pdf_page,l.id LIMIT 6""",
            [item["source_lexeme_id"], item["target_lexeme_id"]],
        )
        # Internal snapshots retain private notes and identities for validation/undo.
        item.pop("source_snapshot")
        item.pop("created_relation")
        item.pop("removed_synonyms")
    return {
        "installed": True,
        "item": item,
        "counts": totals,
        "total": sum(totals.get(status, 0) for status in statuses),
    }


def _undo(item: dict) -> None:
    if item["review_status"] not in {"approved", "rejected"}:
        raise BadRequest("Only a recorded paronym decision can be undone")
    created = json.loads(item["created_relation"]) if item["created_relation"] else None
    removed = json.loads(item["removed_synonyms"])
    with connections[LEXICON].cursor() as cur:
        if created:
            updated = created.get("updated_relation")
            expected = (
                created["current_relation"]
                if updated
                else legacy_snapshot(created, ai_reason=item["reason"])
            )
            present = legacy_rows(
                "SELECT * FROM lexeme_relations WHERE id=%s", [expected["id"]]
            )
            if not present or present[0] != expected:
                raise BadRequest(
                    "The approved paronym link was edited; inspect it before undoing"
                )
            if updated:
                cur.execute(
                    "UPDATE lexeme_relations SET explanation=%s,ai_explanation=%s WHERE id=%s",
                    [updated["explanation"], updated["ai_explanation"], updated["id"]],
                )
            else:
                cur.execute(
                    "DELETE FROM lexeme_relations WHERE id=%s", [expected["id"]]
                )
        restore_synonyms(cur, removed)
        cur.execute(
            """UPDATE paronym_review_items SET review_status='pending',reviewed_at=NULL,
               created_relation='',removed_synonyms='[]' WHERE id=%s""",
            [item["id"]],
        )


@transaction.atomic(using=LEXICON)
def decide(
    item_id: int,
    action: object,
    notes: object = "",
    *,
    actor="manual",
    explanation=None,
    refined_scope=None,
    manual_scope=None,
    expected_status=None,
) -> dict:
    if not installed():
        raise BadRequest("Paronym review is not initialized")
    if (
        type(item_id) is not int
        or item_id < 1
        or not isinstance(action, str)
        or action not in {"approve", "reject", "defer", "undo"}
    ):
        raise BadRequest("Invalid paronym decision")
    if not isinstance(notes, str) or len(notes) > 1000:
        raise BadRequest("Review notes must be up to 1000 characters")
    rows = legacy_rows("SELECT * FROM paronym_review_items WHERE id=%s", [item_id])
    if not rows:
        raise BadRequest("Paronym proposal no longer exists")
    item = rows[0]
    if action == "undo":
        if expected_status is not None and item["review_status"] != expected_status:
            raise BadRequest("This decision changed. Refresh the list.")
        _undo(item)
        return {"id": item_id, "status": "pending"}
    if item["review_status"] not in {"pending", "deferred"}:
        raise BadRequest("Decision is already recorded; undo it before reviewing again")
    a, b = item["source_lexeme_id"], item["target_lexeme_id"]
    removed, created = [], ""
    if action == "approve":
        current = evidence(legacy_rows, a, b)
        try:
            snapshot = json.loads(item["source_snapshot"])
        except (ValueError, TypeError):
            snapshot = None
        if manual_scope is not None:
            # The unified editor has verified the displayed live revision in
            # this transaction. Preserve the original proposal for undo.
            item = dict(item,source_sense_id=manual_scope[0],target_sense_id=manual_scope[1])
        elif current != snapshot:
            raise BadRequest(
                "Words, meanings or synonym links changed since the AI audit; run a fresh audit before approving"
            )
        if any(w is None or w["hidden"] for w in current["words"]):
            raise BadRequest("Both paronym words must be available in the dictionary")
        if refined_scope is not None:
            from lexicon_core.relationships import narrower

            original = item["source_sense_id"], item["target_sense_id"]
            if (
                current["synonyms"]
                or len(refined_scope) != 2
                or not narrower([tuple(refined_scope)], original)
            ):
                raise BadRequest("Inspect competing links before refining")
            # Keep the original proposal and the audit checkpoint unchanged.
            item = dict(
                item, source_sense_id=refined_scope[0], target_sense_id=refined_scope[1]
            )
        for wid, sid in ((a, item["source_sense_id"]), (b, item["target_sense_id"])):
            if sid is not None and not legacy_rows(
                "SELECT id FROM senses WHERE id=%s AND lexeme_id=%s AND active=1",
                [sid, wid],
            ):
                raise BadRequest("A proposed meaning is no longer active")
        removed = replacement_synonyms(
            current["synonyms"], a, item["source_sense_id"], item["target_sense_id"]
        )
        with connections[LEXICON].cursor() as cur:
            for old in removed:
                cur.execute("DELETE FROM lexeme_relations WHERE id=%s", [old["id"]])
        existing = legacy_rows(
            """SELECT * FROM lexeme_relations WHERE relation_type='paronym' AND
               ((source_lexeme_id=%s AND target_lexeme_id=%s AND source_sense_id IS %s AND target_sense_id IS %s)
                OR (source_lexeme_id=%s AND target_lexeme_id=%s AND source_sense_id IS %s AND target_sense_id IS %s)) LIMIT 1""",
            [
                a,
                b,
                item["source_sense_id"],
                item["target_sense_id"],
                b,
                a,
                item["target_sense_id"],
                item["source_sense_id"],
            ],
        )
        if (explanation is not None or refined_scope is not None) and (existing or removed):
            raise BadRequest("An existing link requires individual review")
        if not existing:
            result = save_relation(
                a,
                {
                    "target_lexeme_id": b,
                    "relation_type": "paronym",
                    "source_sense_id": item["source_sense_id"],
                    "target_sense_id": item["target_sense_id"],
                    "notes": ("Approved from paronym audit. " + notes.strip())[:3000],
                },
            )
            with connections[LEXICON].cursor() as cur:
                cur.execute(
                    "UPDATE lexeme_relations SET explanation=%s,ai_explanation=%s WHERE id=%s",
                    [explanation or item["reason"], item["reason"], result["id"]],
                )
            created = json.dumps(
                legacy_rows(
                    "SELECT * FROM lexeme_relations WHERE id=%s", [result["id"]]
                )[0],
                ensure_ascii=False,
                sort_keys=True,
            )
        elif not existing[0]["ai_explanation"]:
            previous = existing[0]
            with connections[LEXICON].cursor() as cur:
                cur.execute(
                    "UPDATE lexeme_relations SET explanation=%s,ai_explanation=%s WHERE id=%s",
                    [
                        previous["explanation"] or item["reason"],
                        item["reason"],
                        previous["id"],
                    ],
                )
            current = {
                **previous,
                "explanation": previous["explanation"] or item["reason"],
                "ai_explanation": item["reason"],
            }
            created = json.dumps(
                {"updated_relation": previous, "current_relation": current},
                ensure_ascii=False,
                sort_keys=True,
            )
    status = {"approve": "approved", "reject": "rejected", "defer": "deferred"}[action]
    with connections[LEXICON].cursor() as cur:
        cur.execute(
            """UPDATE paronym_review_items SET review_status=%s,notes=%s,reviewed_at=datetime('now'),reviewer=%s,
               created_relation=%s,removed_synonyms=%s WHERE id=%s""",
            [
                status,
                notes.strip(),
                actor,
                created,
                json.dumps(removed, ensure_ascii=False, sort_keys=True),
                item_id,
            ],
        )
    return {"id": item_id, "status": status, "synonyms_replaced": len(removed)}


def restore_synonyms(cur, removed):
    for row in removed:
        existing = legacy_rows(
            "SELECT * FROM lexeme_relations WHERE id=%s", [row["id"]]
        )
        if existing:
            raise BadRequest(
                "A previous synonym ID is now in use; inspect the relationships before undoing"
            )
        cur.execute(
            """INSERT INTO lexeme_relations(id,source_lexeme_id,target_lexeme_id,relation_type,
               source_sense_id,target_sense_id,notes) VALUES(%s,%s,%s,%s,%s,%s,%s)""",
            [
                row[k]
                for k in (
                    "id",
                    "source_lexeme_id",
                    "target_lexeme_id",
                    "relation_type",
                    "source_sense_id",
                    "target_sense_id",
                    "notes",
                )
            ],
        )
