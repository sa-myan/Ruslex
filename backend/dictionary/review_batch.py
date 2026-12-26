"""Combined inbox review. Saved recommendations and report files are immutable inputs."""

import json
import sqlite3
from collections import defaultdict, Counter

from django.core import signing
from django.db import IntegrityError, transaction
from lexicon_core import exception_review as queue, families, relationships, repair

from . import family_api, paronym_review, relationship_review, review_snapshot, services
from .query_helpers import LEXICON
from . import review_checks

CATEGORIES = ("relationships", "paronyms", "families")
MAX_REPORTS = 32
MAX_ROWS = 2000
SALT = "dictionary.review-batch.v2"


def load(names, reader):
    if (
        not isinstance(names, list)
        or not 1 <= len(names) <= MAX_REPORTS
        or not all(queue.valid_name(n) for n in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError("Choose distinct completed reports")
    reports = [reader(n) for n in sorted(names)]
    for report in reports:
        rows = report.get("rows")
        if (
            report["category"] not in CATEGORIES
            or not isinstance(rows, list)
            or len(rows) > queue.MAX_ITEMS
        ):
            raise ValueError("Choose only relationship, paronym or family reports")
        seen = set()
        for row in rows:
            if (
                not isinstance(row, dict)
                or type(row.get("id")) is not int
                or row["id"] < 1
                or row["id"] in seen
                or "choice" not in row
                or type(row.get("eligible")) is not bool
                or not all(
                    isinstance(row.get(k), str)
                    for k in (
                        "label",
                        "model",
                        "revision",
                        "reason",
                        "action",
                        "confidence",
                    )
                )
            ):
                raise ValueError("Invalid saved recommendation")
            seen.add(row["id"])
    if sum(len(r["rows"]) for r in reports) > MAX_ROWS:
        raise ValueError(f"Review up to {MAX_ROWS} recommendations at a time")
    return reports


def _proposal(db, category, rid):
    # The worker snapshots each entire proposal in the fingerprint. Return only
    # editorial fields, never private notes or the processing workspace.
    table, key, status, states = queue.QUEUES[category]
    found = repair.rows(db, f"SELECT * FROM {table} WHERE {key}=?", (rid,))
    if not found:
        return None, "Missing review item"
    item = found[0]
    if category == "families":
        payload = json.loads(item["payload"])
        parent = payload["parent_id"]
        label = db.execute("SELECT lemma FROM lexemes WHERE id=?", (parent,)).fetchone()
        proposal = dict(
            kind="family",
            word=item["lexeme_id"],
            family=payload["family_key"],
            prefix=payload["prefix"],
            branch=payload["branch"],
            parent=parent,
            parent_label=label[0] if label else None,
            note=payload["usage_note"],
            reason=payload["reason"],
            description=payload["description"],
        )
    else:
        proposal = dict(
            kind=item.get("relation_type", "paronym"),
            reason=item["reason"],
            source=item["source_lexeme_id"],
            target=item["target_lexeme_id"],
            senses=[item["source_sense_id"], item["target_sense_id"]],
        )
    return proposal, (
        "" if item[status] in states else "Already decided: " + item[status]
    )


def _check(db, category, vote, proposal):
    current = queue.item(db, category, vote["id"])
    if not current or current["revision"] != vote["revision"]:
        return "Evidence changed since the audit"
    proposal["verified"] = True
    if category != "families":
        proposal["meanings"] = [
            next((s["meaning"] for s in word["senses"] if s["id"] == sid), None)
            for word, sid in zip(current["evidence"]["words"], proposal["senses"])
        ]
    decision = queue.decision(
        category,
        current,
        {k: vote[k] for k in ("id", "action", "choice", "confidence", "reason")},
    )
    if not vote["eligible"] or not queue.can_apply(category, current, decision):
        if decision["action"] == "abstain":
            return "Model abstained"
        if not current["allow_apply"]:
            return {
                "families": "No matching existing family",
                "paronyms": "Existing synonym needs individual review",
                "relationships": "Use the dedicated paronym queue",
            }[category]
        return "Individual review required"
    if category == "families" and vote["action"] == "approve":
        evidence = current["evidence"]
        issue = review_checks.membership(db, proposal, evidence)
        if issue:
            return issue
        prefix = families.prefix_key(proposal["prefix"]).replace("+", "")
        if prefix and not evidence["word"]["lemma"].casefold().startswith(prefix):
            return "Check prefix against the headword"
    return ""


def _edge(p):
    if p["kind"] == "family":
        if not p["parent"]:
            return None
        return (p["parent"], p["word"], "derivation", None, None)
    return relationships.canonical(p["source"], p["target"], p["kind"], *p["senses"])


def _collisions(db, rows):
    """Hold competing proposals on both sides, independent of report order."""
    items, words, branches, edges, pairs = (defaultdict(list) for _ in range(5))
    graph = relationships.Graph(db)
    review_checks.scope_checks(db, rows)
    for row in rows:
        items[row["category"], row["id"]].append(row)
    for group in items.values():
        if len(group) > 1:
            for row in group:
                row["issue"] = "Duplicate review ID across audits"
    for row in rows:
        if (
            not row["issue"]
            and row["category"] == "families"
            and row["action"] == "approve"
        ):
            words[row["proposal"]["word"]].append(row)
    review_checks.group_families(words)
    for row in rows:
        if row["issue"]:
            continue
        p = row["proposal"]
        if p["kind"] == "family":
            if row["action"] != "approve":
                continue
            if p["prefix"] and p["branch"]:
                branches[p["family"], p["branch"].strip()].append(row)
        edge = _edge(p)
        if not edge:
            continue
        edges[edge].append(row)
        if row["action"] == "approve":
            if edge in graph.scopes and p["kind"] != "family":
                row["issue"] = "This relationship already exists"
            a, b, kind, sa, sb = edge
            if kind in ("synonym", "paronym", "antonym"):
                opposites = (
                    ("antonym", "paronym") if kind == "synonym" else ("synonym",)
                )
                if any((a, b, other, sa, sb) in graph.scopes for other in opposites):
                    row["issue"] = (
                        "Conflicts with an existing relationship for these senses"
                    )
                pairs[a, b, sa, sb].append(row)

    def hold(group, reason):
        for r in group:
            if not r["issue"]:
                r["issue"] = reason

    for group in edges.values():
        if len(group) > 1:
            hold(group, "Duplicate or competing relationship proposals")
    review_checks.trace_cycles(db, graph, edges)
    peers = {r["key"]: r for r in rows}
    for row in rows:
        if row.get("path"):
            for peer in row.pop("combined", []):
                peers[peer["key"]].update(issue=row["issue"], path=row["path"])
    for group in branches.values():
        if len({families.prefix_key(r["proposal"]["prefix"]) for r in group}) > 1:
            hold(group, "Conflicting prefixes within the proposed branch")
    for group in pairs.values():
        kinds = {r["proposal"]["kind"] for r in group}
        if "synonym" in kinds and len(kinds) > 1:
            hold(group, "Conflicting relationship types for the same senses")


def inspect_rows(db, reports, selected=None):
    rows = []
    for report in reports:
        category = report["category"]
        for vote in report["rows"]:
            key = f"{report['name']}:{vote['id']}"
            try:
                proposal, issue = _proposal(db, category, vote["id"])
                if not issue:
                    issue = _check(db, category, vote, proposal)
            except (LookupError, ValueError, TypeError, StopIteration):
                proposal, issue = None, "Incomplete proposal or invalid recommendation"
            rows.append(
                dict(
                    **vote,
                    key=key,
                    vote_hash=repair.fingerprint(vote),
                    audit=report["name"],
                    category=category,
                    proposal=proposal,
                    issue=issue,
                )
            )
    _collisions(db, rows)
    if selected is not None:
        rows = [row for row in rows if row["key"] in selected]
        if len(rows) != len(selected):
            raise ValueError("Unknown recommendation in selection")
        for row in rows:
            if selected[row["key"]] != review_checks.selection_effect(row):
                raise ValueError("The group changed. Run preflight again.")
    return rows


def _decide(row, user):
    actor = f"{user.username} (AI second pass: {row['model']})"
    note = f"AI second pass ({row['model']}): {row['reason']}"[:1000]
    if row["category"] == "families":
        if row["action"] == "approve":
            family_api.approve_group(row, actor)
        else:
            family_api.decide(row["id"], row["action"], actor, automatic=True)
    elif row["category"] == "paronyms":
        paronym_review.decide(row["id"], row["action"], note, actor=actor)
    else:
        relationship_review.decide(row["id"], row["action"], note, actor=actor)


def _simulate(rows, user):
    # Every fingerprint was checked against the same initial state. The normal
    # handlers now recheck live constraints in the exact order used for Save.
    for row in rows:
        if row["issue"]:
            continue
        try:
            with transaction.atomic(using=LEXICON):
                _decide(row, user)
        except (IntegrityError, sqlite3.IntegrityError):
            row["issue"] = "Database conflict"
        except (StopIteration, TypeError, KeyError):
            row["issue"] = "Incomplete review evidence"
        except (ValueError, LookupError, services.BadRequest) as exc:
            row["issue"] = str(exc) or "Review individually"
    blocked = {
        peer["key"]: row["id"]
        for row in rows
        if row["issue"]
        for peer in row.get("combined", [])
    }
    for row in rows:
        if row["key"] in blocked:
            row["issue"] = (
                f"Matching family proposal #{blocked[row['key']]} also needs review"
            )


def _ticket(reports, rows, user, stage):
    return signing.dumps(
        dict(
            stage=stage,
            user=user.pk,
            names=[r["name"] for r in reports],
            revision=repair.fingerprint(reports),
            keys={
                r["key"]: review_checks.selection_effect(r)
                for r in rows
                if not r["issue"]
            },
        ),
        salt=SALT,
        compress=True,
    )


def _verify(payload, user, stage, reader):
    if not isinstance(payload.get("ticket"), str):
        raise ValueError("Review the saved audits first")
    try:
        plan = signing.loads(payload["ticket"], salt=SALT, max_age=3600)
    except signing.BadSignature as exc:
        raise ValueError("Invalid or expired review. Run preflight again.") from exc
    if plan["user"] != user.pk or plan["stage"] != stage:
        raise ValueError("Review the selected decisions first")
    reports = load(plan["names"], reader)
    if repair.fingerprint(reports) != plan["revision"]:
        raise ValueError("Saved reports changed. Run preflight again.")
    return reports, plan["keys"]


def preview(payload, user, reader):
    if set(payload) == {"names"}:
        reports = load(payload["names"], reader)
        selected = None
    elif set(payload) == {"ticket", "keys"}:
        reports, ready = _verify(payload, user, "preview", reader)
        keys = payload["keys"]
        if (
            not isinstance(keys, list)
            or not keys
            or not all(isinstance(k, str) for k in keys)
            or len(set(keys)) != len(keys)
            or not set(keys) <= ready.keys()
        ):
            raise ValueError("Choose only distinct ready decisions")
        selected = {k: ready[k] for k in keys}
    else:
        raise ValueError("Invalid preflight request")
    with review_snapshot.rehearsal() as db:
        rows = inspect_rows(db, reports, selected)
        _simulate(rows, user)
    stage = "selection" if selected is not None else "preview"
    return dict(rows=rows, ticket=_ticket(reports, rows, user, stage), stage=stage)


def apply(payload, user, reader):
    if set(payload) != {"ticket", "confirmation"}:
        raise ValueError("Confirm your reviewed selection")
    reports, keys = _verify(payload, user, "selection", reader)
    count = len(keys) + sum(len(extra) for extra, _ in keys.values())
    if not keys or payload["confirmation"] != f"APPLY {count}":
        raise ValueError("Type the exact confirmation for this selection")
    with review_snapshot.locked_database() as db:
        rows = inspect_rows(db, reports, keys)
        if any(r["issue"] for r in rows):
            raise ValueError(
                "Some evidence changed. Nothing applied. Repeat preflight."
            )
        backup = review_snapshot.backup()
        for row in rows:
            _decide(row, user)
        remaining = {}
        for category in {r["category"] for r in reports}:
            table, _, condition, statuses = queue.selection(category)
            remaining[category] = db.execute(
                f"SELECT count(*) FROM {table} WHERE {condition}", statuses
            ).fetchone()[0]
    return dict(
        applied=[r["key"] for r in rows],
        consolidated=[p["key"] for r in rows for p in r.get("combined", [])],
        actions=dict(Counter(r["action"] for r in rows)),
        remaining=remaining,
        backup=backup,
    )
