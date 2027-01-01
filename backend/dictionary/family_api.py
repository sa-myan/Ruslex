"""Public family browsing; all edits and AI decisions require Editor."""

import json
from django.db import connections, transaction
from django.views.decorators.http import require_http_methods
from lexicon_core import families, repair
from .api import api_errors, data, respond, require, paging
from .query_helpers import LEXICON, paginate


def db():
    conn = connections[LEXICON]
    conn.ensure_connection()
    if not families.installed(conn.connection):
        raise ValueError("Deploy the word-family upgrade first")
    return conn.connection


@api_errors
@require_http_methods(["GET", "POST"])
def catalogue(request):
    if request.method == "GET":
        page, size = paging(request)
        return respond(
            paginate(
                families.catalogue(
                    db(), request.GET.get("q", "")[:200],
                    include_singletons=request.GET.get("singletons", "1") != "0",
                ),
                page,
                size,
            )
        )
    denied = require(request, "edit")
    if denied is not None:
        return denied
    with transaction.atomic(using=LEXICON):
        fid = families.save_family(db(), data(request))
        return respond(families.detail(db(), fid), 201)


@api_errors
@require_http_methods(["GET", "PUT"])
def detail(request, family_id):
    if request.method == "GET":
        return respond(families.detail(db(), family_id))
    denied = require(request, "edit")
    if denied is not None:
        return denied
    with transaction.atomic(using=LEXICON):
        families.save_family(db(), data(request), family_id)
        return respond(families.detail(db(), family_id))


@api_errors
@require_http_methods(["POST", "PUT", "DELETE"])
def member(request, family_id, member_id=None):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    with transaction.atomic(using=LEXICON):
        connection = db()
        if request.method == "DELETE":
            if member_id is None:
                raise ValueError("A membership ID is required")
            event = repair.remove(
                connection,
                "family_members",
                "id=? AND family_id=?",
                (member_id, family_id),
                actor=request.user.username,
                reason="Removed word-family membership",
            )
            return respond({"removed": True, "undo_id": event})
        if (request.method == "POST") != (member_id is None):
            raise ValueError("Incorrect membership URL")
        mid = families.save_member(connection, family_id, data(request), member_id)
        return respond({"id": mid}, 201 if member_id is None else 200)


def review_counts(connection):
    return {
        r["status"]: r["n"]
        for r in repair.rows(
            connection,
            """SELECT r.status,COUNT(*) n FROM family_review_items r
        JOIN lexemes l ON l.id=r.lexeme_id WHERE l.human_status!='hidden' GROUP BY r.status""",
        )
    }


def stale(connection, item, *, matched_member=None):
    source = json.loads(item["source_snapshot"])
    try:
        current = families.revision(connection, item["lexeme_id"])
        if current != source["word"]:
            if matched_member is None:
                return True
            # Only a verified, already satisfied placement may account for
            # the entire difference. Compare every other field as before.
            current["memberships"] = [
                m for m in current["memberships"] if m["id"] != matched_member
            ]
            if current != source["word"]:
                return True
        proposal = json.loads(item["payload"])
        parent = proposal["parent_id"]
        if parent is not None and families.word(connection, parent) != next(
            w for w in source["candidates"] if w["id"] == parent
        ):
            return True
        old = next(
            (
                f
                for f in source["families"]
                if f["family_key"] == proposal["family_key"]
            ),
            None,
        )
        if old is not None and repair.rows(
            connection, "SELECT * FROM word_families WHERE id=?", (old["id"],)
        ) != [old]:
            return True
        return False
    except (ValueError, LookupError, StopIteration):
        return True


@api_errors
@require_http_methods(["GET"])
def review_next(request, review_id=None):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    queues = {
        "pending": ("pending",),
        "deferred": ("deferred",),
        "done": ("approved", "rejected", "auto_applied"),
    }
    queue = "done" if review_id is not None else request.GET.get("queue", "pending")
    if queue not in queues:
        raise ValueError("Unknown family queue")
    try:
        after = int(request.GET.get("after", "0"))
    except ValueError:
        raise ValueError("Invalid family cursor")
    if after < 0:
        raise ValueError("Invalid family cursor")
    connection = db()
    counts = review_counts(connection)
    statuses = queues[queue]
    marks = ",".join("?" for _ in statuses)
    sql = f"""SELECT r.*,l.lemma,l.pos FROM family_review_items r JOIN lexemes l ON l.id=r.lexeme_id
        WHERE l.human_status!='hidden' AND r.status IN ({marks})"""
    if review_id is not None:
        found = repair.rows(connection, sql + " AND r.id=?", (*statuses, review_id))
        if not found:
            raise LookupError("This decision is no longer available. Refresh the list.")
    else:
        found = repair.rows(
            connection, sql + " AND r.id>? ORDER BY r.id LIMIT 1", (*statuses, after)
        ) or repair.rows(connection, sql + " ORDER BY r.id LIMIT 1", statuses)
    item = found[0] if found else None
    if item:
        item["source_pages"] = repair.rows(
            connection,
            """SELECT p.id page_id,p.pdf_page,b.title,lp.surface,lp.context
            FROM lexeme_pages lp JOIN pages p ON p.id=lp.page_id JOIN books b ON b.id=p.book_id
            WHERE lp.lexeme_id=? ORDER BY lp.count DESC,p.id,lp.surface LIMIT 6""",
            (item["lexeme_id"],),
        )
        item["stale"] = item["status"] in {"pending", "deferred"} and stale(
            connection, item
        )
        item["proposal"] = json.loads(item.pop("payload"))
        item["source"] = json.loads(item.pop("source_snapshot"))
        item.pop("created_records")
    return respond(
        {
            "item": item,
            "counts": counts,
            "total": sum(counts.get(s, 0) for s in statuses),
        }
    )


@api_errors
@require_http_methods(["PATCH"])
def review_decide(request, review_id):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    changes = data(request)
    if set(changes) - {"action", "proposal", "expected_status"}:
        raise ValueError("Unknown family decision fields")
    action = changes.get("action")
    if action not in ("approve", "reject", "defer", "undo"):
        raise ValueError("Invalid family decision")
    return respond(
        decide(
            review_id, action, request.user.username, changes.get("proposal"),
            expected_status=changes.get("expected_status"),
        )
    )


@transaction.atomic(using=LEXICON)
def decide(review_id, action, actor, proposal=None, *, automatic=False, expected_status=None):
    connection = db()
    found = repair.rows(
        connection, "SELECT * FROM family_review_items WHERE id=?", (review_id,)
    )
    if not found:
        raise LookupError("Family suggestion no longer exists")
    item = found[0]
    if action == "undo":
        if expected_status is not None and item["status"] != expected_status:
            raise ValueError("This decision changed. Refresh the list.")
        if item["status"] not in ("approved", "auto_applied", "rejected"):
            raise ValueError("No final decision to undo")
        families.undo_proposal(connection, item)
        return {"status": "pending"}
    if item["status"] not in ("pending", "deferred"):
        raise ValueError("Undo the recorded decision before reviewing again")
    created = []
    if action == "approve":
        if stale(connection, item):
            raise ValueError("Word or family changed; rescan before approving")
        original = json.loads(item["payload"])
        proposal = original if proposal is None else proposal
        created = families.apply_proposal(
            connection, json.loads(item["source_snapshot"]), proposal, item["model"],
            reviewed=True, origin="manual" if proposal != original else "ai",
            enforce_branch=automatic,
        )
    status = {"approve": "approved", "reject": "rejected", "defer": "deferred"}[action]
    connection.execute(
        "UPDATE family_review_items SET status=?,created_records=?,reviewer=?,reviewed_at=? WHERE id=?",
        (status, json.dumps(created, ensure_ascii=False), actor, repair.now(), review_id),
    )
    return {"status": status}


def _matched_placement(connection, item, row, *, supplement=False):
    """Recheck an existing placement before closing it or adding only its parent."""
    proposal = json.loads(item["payload"])
    reviewed = row["proposal"].get("existing")
    if (
        not reviewed
        or row.get("combined")
        or row["action"] != "approve"
        or json.loads(item["created_records"]) != []
    ):
        raise ValueError("Inspect this family proposal individually")
    matches = repair.rows(
        connection,
        """
        SELECT m.id,m.prefix,m.branch,m.usage_note FROM family_members m
        JOIN word_families f ON f.id=m.family_id
        WHERE m.lexeme_id=? AND f.family_key=?""",
        (item["lexeme_id"], proposal["family_key"]),
    )
    if (
        matches != [reviewed]
        or families.prefix_key(reviewed["prefix"])
        != families.prefix_key(proposal["prefix"])
        or reviewed["branch"].strip() != proposal["branch"].strip()
        or (proposal["usage_note"].strip() and not reviewed["usage_note"].strip())
    ):
        raise ValueError("No matching family placement and saved note")
    parent = proposal["parent_id"]
    if supplement:
        if parent is None or connection.execute(
            """SELECT 1 FROM lexeme_relations WHERE relation_type='derivation'
               AND source_lexeme_id=? AND target_lexeme_id=?""",
            (parent, item["lexeme_id"]),
        ).fetchone():
            raise ValueError("Expected a missing direct parent")
    elif (
        parent is not None
        and not connection.execute(
            """SELECT 1 FROM lexeme_relations WHERE relation_type='derivation'
        AND source_lexeme_id=? AND target_lexeme_id=?
        AND source_sense_id IS NULL AND target_sense_id IS NULL""",
            (parent, item["lexeme_id"]),
        ).fetchone()
    ):
        raise ValueError("Missing unscoped direct parent for duplicate")
    return reviewed["id"]


@transaction.atomic(using=LEXICON)
def approve_group(row, actor, *, preserve=False, supplement=False):
    """One approved placement, with independently retained review payloads."""
    connection = db()
    peers = row.get("combined", [])
    ids = [row["id"], *(p["id"] for p in peers)]
    originals = []
    for rid in ids:
        item = repair.rows(
            connection, "SELECT * FROM family_review_items WHERE id=?", (rid,)
        )[0]
        matched = (
            _matched_placement(connection, item, row, supplement=supplement)
            if preserve or supplement else None
        )
        if item["status"] not in ("pending", "deferred") or stale(
            connection, item, matched_member=matched
        ):
            raise ValueError("Word or family changed; rescan before approving")
        originals.append(item)
    if supplement:
        # stale() already established that the verified membership was the
        # only addition. Validate the link on this copy of the source, without
        # rewriting the original proposal, membership or editorial note.
        item = originals[0]
        source = json.loads(item["source_snapshot"])
        source["word"] = families.revision(connection, item["lexeme_id"])
        proposal = json.loads(item["payload"])
        proposal["usage_note"] = row["proposal"]["existing"]["usage_note"]
        created = families.apply_proposal(
            connection, source, proposal, item["model"], reviewed=True, enforce_branch=True
        )
        if [c["table"] for c in created] != ["lexeme_relations"]:
            raise ValueError("Expected only one new direct parent link")
        connection.execute(
            "UPDATE family_review_items SET status='approved',reviewer=?,reviewed_at=?,created_records=? WHERE id=?",
            (actor, repair.now(), json.dumps(created,ensure_ascii=False), row["id"]),
        )
    elif preserve or row["proposal"].get("redundant"):
        # Exact match verified by review_checks.membership under the same lock.
        connection.execute(
            "UPDATE family_review_items SET status='approved',reviewer=?,reviewed_at=? WHERE id=?",
            (actor, repair.now(), row["id"]),
        )
    else:
        decide(row["id"], "approve", actor, automatic=True)
    if not peers and not (preserve or supplement):
        return
    # For a status-only closure, undo restores even a deferred item and
    # cannot delete a pre-existing membership or relation.
    created = json.loads(
        connection.execute(
            "SELECT created_records FROM family_review_items WHERE id=?", (row["id"],)
        ).fetchone()[0]
    )
    marker = {
        "table": "review_group",
        "row": {
            "id": row["id"],
            "previous": [
                [v["id"], v["status"], v["reviewer"], v["reviewed_at"]]
                for v in originals
            ],
        },
    }
    for rid in ids:
        records = [*created, marker] if rid == row["id"] else [marker]
        connection.execute(
            """UPDATE family_review_items SET status='approved',reviewer=?,
               reviewed_at=?,created_records=? WHERE id=?""",
            (actor, repair.now(), json.dumps(records, ensure_ascii=False), rid),
        )
