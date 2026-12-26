"""Allowlisted changes. No model output is ever evaluated as SQL or an endpoint ID."""

import json
import sqlite3
from django.db import transaction, IntegrityError
from lexicon_core import exception_review as queue, relationships, repair
from . import family_api, paronym_review, review_batch, services, exception_review_api
from .query_helpers import LEXICON


def family_repairs(db, row):
    p, issue = row["proposal"], row["issue"]
    if not p or not p.get("verified"):
        return
    if issue.startswith("Already a member") and "branch or prefix" not in issue:
        # Do not overwrite a better editorial note, even if a new parent is valid.
        if "missing direct parent" in issue:
            row["alternative"] = "supplement"
            row["effect"] = (
                "Add the direct parent link. Keep this membership and its current note."
            )
        elif p["existing"]["usage_note"].strip():
            row["alternative"] = "preserve"
            row["effect"] = "Close this duplicate while retaining the existing note."
        return
    if issue in (
        "Check prefix against the headword",
        "Check missing negative prefix and branch",
    ):
        if p.get("existing"):
            return
        negative = issue.startswith("Check missing")
        row["patch"] = dict(
            prefix="не-" if negative else "", branch=row["label"] if negative else ""
        )
        row["effect"] = (
            "Set prefix не- and branch to the headword."
            if negative
            else "Remove the unsupported prefix and branch."
        )
        row["alternative"] = "correct"
        return
    path = row.get("path", [])
    if len(path) != 1 or len(path[0]["relations"]) != 1:
        return
    rid = path[0]["relations"][0]
    link = repair.rows(db, "SELECT * FROM lexeme_relations WHERE id=?", (rid,))[0]
    # Only a solitary, unscoped, direct reverse link. No multi-hop reversal.
    if (
        link["source_sense_id"] is not None
        or link["target_sense_id"] is not None
        or (link["source_lexeme_id"], link["target_lexeme_id"])
        != (p["word"], p["parent"])
    ):
        return
    row.update(
        alternative="reverse",
        link_hash=repair.fingerprint(link),
        relation_id=rid,
        effect=f"Reverse link #{rid} to {p['parent_label']} → {row['label']} and approve membership. This edits an existing link.",
    )


def run_action(db, row, user):
    operation = row["operation"]
    rid = row["id"]
    actor = f"{user.username} (intelligent review: {row['model']})"
    if row["category"] not in review_batch.CATEGORIES:
        exception_review_api.apply_one(row["category"], row, user.username)
        return
    if operation in ("approve", "reject", "consolidate"):
        review_batch._decide(row, user)
        return
    if row["category"] == "paronyms" and operation in ("correct", "refine"):
        paronym_review.decide(
            rid,
            "approve",
            "Reviewed correction",
            actor=actor,
            explanation=row.get("correction") or None,
            refined_scope=row.get("refine") if operation == "refine" else None,
        )
        return
    if row["category"] != "families":
        raise ValueError("Unsupported operation")
    record = repair.rows(db, "SELECT * FROM family_review_items WHERE id=?", (rid,))[0]
    original = json.loads(record["payload"])
    if operation == "preserve":
        if not row["proposal"].get("existing"):
            raise ValueError("No matching membership")
        family_api.approve_group(
            {**row, "proposal": {**row["proposal"], "redundant": True}}, actor
        )
    elif operation == "supplement":
        original["usage_note"] = row["proposal"]["existing"]["usage_note"]
        family_api.decide(rid, "approve", actor, original, automatic=True)
    elif operation == "correct":
        family_api.decide(
            rid, "approve", actor, {**original, **row["patch"]}, automatic=True
        )
    elif operation == "reverse":
        link_id = row["relation_id"]
        link = repair.rows(db, "SELECT * FROM lexeme_relations WHERE id=?", (link_id,))
        if not link or repair.fingerprint(link[0]) != row["link_hash"]:
            raise ValueError("Stored link changed")
        p = row["proposal"]
        relationships.check_change(
            db, p["parent"], p["word"], "derivation", None, None, replacing=link_id
        )
        db.execute(
            """UPDATE lexeme_relations SET source_lexeme_id=?,target_lexeme_id=?
            WHERE id=? AND relation_type='derivation'""",
            (p["parent"], p["word"], link_id),
        )
        family_api.decide(rid, "approve", actor, automatic=True)
        created = json.loads(
            db.execute(
                "SELECT created_records FROM family_review_items WHERE id=?", (rid,)
            ).fetchone()[0]
        )
        created.append(
            dict(
                table="reverse_link",
                row=repair.rows(
                    db, "SELECT * FROM lexeme_relations WHERE id=?", (link_id,)
                )[0],
            )
        )
        db.execute(
            "UPDATE family_review_items SET created_records=? WHERE id=?",
            (json.dumps(created, ensure_ascii=False), rid),
        )
    else:
        raise ValueError("Unsupported operation")


def execute(db, rows, user, *, rehearsal):
    # Check the dependency set before touching any rows. Family inserts can
    # change the displayed peer sample for later decisions in this very plan.
    seen = set()
    for row in rows:
        key = row["category"], row["id"]
        if key in seen:
            raise ValueError("Duplicate decision")
        seen.add(key)
        current = queue.item(db, *key)
        if not current or current["revision"] != row["revision"]:
            raise ValueError("Evidence changed. Rebuild the review.")
    # Work on the same initial snapshot. Reverse links first, then memberships,
    # then links and finally content changes. A failed live write cancels all.
    for row in sorted(
        rows,
        key=lambda r: (
            r["operation"] != "reverse",
            r["category"] != "families",
            r["key"],
        ),
    ):
        try:
            with transaction.atomic(using=LEXICON):
                run_action(db, row, user)
        except (
            IntegrityError,
            sqlite3.IntegrityError,
            ValueError,
            LookupError,
            services.BadRequest,
            StopIteration,
        ) as exc:
            if not rehearsal:
                raise ValueError(
                    "The reviewed actions no longer fit. Rebuild the preview."
                ) from exc
            row.update(
                tier="human",
                issue=str(exc)[:240] or "Conflicting evidence",
                selectable=False,
            )
    if (
        db.execute("PRAGMA foreign_key_check").fetchone()
        or db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
    ):
        raise ValueError("Lexicon integrity check failed")
