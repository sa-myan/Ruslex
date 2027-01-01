"""Single editor inbox over the original, independently undoable records."""

from collections import Counter

from django.db import connections, transaction
from lexicon_core import relationship_audit as checks, relationships

from lexicon_core import repair
from . import paronym_review, relationship_review, services
from .paronym_data import evidence
from .query_helpers import legacy_rows
from .query_helpers import LEXICON


def database():
    conn = connections[LEXICON]
    conn.ensure_connection()
    return conn.connection


def counts():
    return Counter(r["status"] for r in checks.project(checks.proposals(database())))


def history(kind):
    rows = [
        r
        for r in checks.proposals(database())
        if r["status"] in ("approved", "rejected") and (not kind or kind == r["kind"])
    ]
    rows.sort(key=lambda r: (r["stamp"] or 0, r["id"]), reverse=True)
    return [
        {
            k: r[k]
            for k in (
                "id",
                "original",
                "category",
                "kind",
                "source",
                "target",
                "status",
                "decided_at",
            )
        }
        for r in rows
    ]


def origin(key):
    return paronym_review if key % 2 else relationship_review


def inspect(db, row, rows):
    graph = relationships.Graph(db)
    edges = set(graph.scopes) | {r["edge"] for r in rows if r["status"] in checks.OPEN}
    edge = row["edge"]
    words, issues = checks.scope_issues(db, edges | {edge})
    warnings = issues[edge]
    if edge in graph.scopes and row["status"] in checks.OPEN:
        warnings.append("This exact relationship already exists.")
    current = evidence(legacy_rows, row["a"], row["b"])
    choices = [
        [
            dict(id=s["id"], meaning=s["meaning"])
            for s in word["senses"]
            if (s["meaning"] or "").strip()
        ]
        for word in current["words"]
    ]
    return dict(
        revision=repair.fingerprint([row, current]),
        choices=choices if row["kind"] in checks.LEXICAL else None,
        synonyms=current["synonyms"] if row["kind"] == "paronym" else [],
        warnings=warnings,
        source_missing=not words[row["a"]],
        target_missing=not words[row["b"]],
    )


@transaction.atomic(using=LEXICON)
def next_review(queue, after, kind, review_id=None):
    db = database()
    rows = list(checks.proposals(db))
    if review_id is not None:
        queue = "done"
        choices = [
            r for r in rows if r["id"] == review_id and r["status"] not in checks.OPEN
        ]
        if not choices:
            raise LookupError("Decision changed. Refresh the list.")
    else:
        if queue not in (*checks.OPEN, "all") or after < 0:
            raise services.BadRequest("Invalid relationship queue or cursor")
        choices = sorted(
            (
                r
                for r in checks.project(rows)
                if (not kind or r["kind"] == kind)
                and (queue == "all" or r["status"] == queue)
            ),
            key=lambda r: r["id"],
        )
    item = None
    if choices:
        row = next((r for r in choices if r["id"] > after), choices[0])
        item = origin(row["id"]).next_review(queue, review_id=row["original"])["item"]
        if row["status"] == "approved":
            applied = checks.effective(row, checks.approval_scopes(db))
            if applied["edge"] != row["edge"]:
                item["selected_meanings"] = [
                    next(
                        (s["meaning"] for s in word["senses"] if s["id"] == sid),
                        "Unavailable",
                    )
                    for word, sid in zip(
                        repair.pair_evidence(db, row["a"], row["b"]),
                        (applied["sa"], applied["sb"]),
                    )
                ]
                row = applied
        item.update(
            id=row["id"],
            original=row["original"],
            category=row["category"],
            **inspect(db, row, rows)
        )
    return dict(
        installed=relationship_review.installed() or paronym_review.installed(),
        item=item,
        total=len(choices),
        counts=Counter(r["status"] for r in choices),
    )


@transaction.atomic(using=LEXICON)
def decide(key, action, *args, scope=None, revision=None, **kwargs):
    db = database()
    rows = list(checks.proposals(db))
    pool = rows if action == "undo" else checks.project(rows)
    row = next((r for r in pool if r["id"] == key), None)
    if not row:
        raise services.BadRequest("This proposal changed. Refresh the queue.")
    if action == "approve" and row["kind"] in checks.LEXICAL:
        info = inspect(db, row, rows)
        if info["source_missing"] or info["target_missing"]:
            raise services.BadRequest(
                "Add the missing meaning first or defer this proposal."
            )
        if (
            not isinstance(scope, list)
            or len(scope) != 2
            or any(
                type(s) is not int or s not in {c["id"] for c in choices}
                for s, choices in zip(scope, info["choices"])
            )
        ):
            raise services.BadRequest("Select both current meanings first.")
        if revision != info["revision"]:
            raise services.BadRequest("The evidence changed. Refresh before approving.")
        if not origin(key).next_review("all", review_id=row["original"])["item"][
            "stale"
        ] and any(
            orig is not None and orig != sid
            for orig, sid in zip((row["sa"], row["sb"]), scope)
        ):
            raise services.BadRequest(
                "A selected meaning cannot be replaced on this proposal."
            )
        proposed = relationships.canonical(row["a"], row["b"], row["kind"], *scope)
        if proposed != row["edge"] and any(r["edge"] == proposed for r in rows):
            raise services.BadRequest(
                "Another proposal already covers those meanings. Check its decision."
            )
        a, b, kind, sa, sb = proposed
        graph = relationships.Graph(db)
        if proposed in graph.scopes:
            raise services.BadRequest(
                "That link already exists. Check it before rejecting the duplicate."
            )
        if (
            kind in ("antonym", "synonym")
            and (a, b, ("antonym" if kind == "synonym" else "synonym"), sa, sb)
            in graph.scopes
        ):
            raise services.BadRequest(
                "Check the opposing relationship for these meanings."
            )
        kwargs["manual_scope"] = scope
    result = origin(key).decide(row["original"], action, *args, **kwargs)
    return dict(result, id=key)
