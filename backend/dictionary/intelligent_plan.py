"""Build plans from immutable prior reports, fresh evidence and bounded reviews."""

from collections import defaultdict
from django.conf import settings
from lexicon_core import exception_review as queue, repair
from lexicon_core.intelligent import (
    material,
    compatible,
    validate_answer,
    VERSION,
    read,
)
from . import review_batch, review_backlog, intelligent_actions as actions
from .exception_review_api import load_report

CORE = review_batch.CATEGORIES


def reports():
    index = defaultdict(list)
    root = settings.DATA_DIR / "processing-status" / "ai-reviews"
    for path in sorted(root.glob("*.json")):
        if not queue.valid_name(path.stem) or path.is_symlink():
            continue
        try:
            report = load_report(path.stem)
            for vote in report["rows"]:
                if isinstance(vote, dict) and type(vote.get("id")) is int:
                    index[report["category"], vote["id"]].append((path.stem, vote))
        except (ValueError, LookupError, TypeError, AttributeError):
            continue
    return index


def records(db, categories):
    allowed = None
    if {"relationships", "paronyms"}.issubset(categories):
        from lexicon_core import relationship_audit
        allowed = {(r["category"], r["original"])
                   for r in relationship_audit.project(relationship_audit.proposals(db))}
    for category in categories:
        table, key, condition, statuses = queue.selection(category)
        if not queue.table_exists(db, table) or (
            category == "pronunciations"
            and not queue.table_exists(db, "lexeme_pronunciations")
        ):
            continue
        for raw in repair.rows(
            db, f"SELECT * FROM {table} WHERE {condition} ORDER BY {key}", statuses
        ):
            if (allowed is not None and category in ("relationships", "paronyms")
                    and (category, raw[key]) not in allowed):
                continue
            item = queue.item(db, category, raw[key])
            if item:
                mark = material(category, item)
                mark["key"] = repair.fingerprint([mark["key"], raw])
                yield category, item, mark


def vote_for(category, record, value, model, eligible=True):
    decision = queue.decision(
        category,
        record,
        {k: value[k] for k in ("id", "action", "choice", "reason", "confidence")},
    )
    return dict(
        **decision,
        revision=record["revision"],
        eligible=eligible and queue.can_apply(category, record, decision),
        label=record["label"],
        words=record["words"],
        option=record["options"].get(str(decision["choice"])),
        model=model,
    )


def collect(db, categories, cache, *, preferred=None):
    prior = reports()
    raw, notes, context = {}, {}, {}
    for category, item, mark in records(db, categories):
        rid = item["id"]
        key = f"{category}:{rid}"
        valid = []
        for name, v in prior[category, rid]:
            try:
                tag = repair.fingerprint(v)
                if v["revision"] == item["revision"]:
                    cache[tag] = mark
                elif tag not in cache or not compatible(cache[tag], mark):
                    continue
                valid.append(
                    (name, vote_for(category, item, v, v["model"], v["eligible"]), tag)
                )
            except (KeyError, TypeError, ValueError):
                continue
        different = len({(v["action"], v["choice"]) for _, v, _ in valid}) > 1
        if valid and not different:
            name, vote, tag = max(
                valid, key=lambda x: (x[1]["model"] == preferred, x[1]["eligible"])
            )
        else:
            name, tag = None, None
            msg = (
                "Conflicting saved decisions"
                if different
                else (
                    "Evidence changed" if prior[category, rid] else "No saved decision"
                )
            )
            vote = vote_for(
                category,
                item,
                dict(
                    id=rid, action="abstain", confidence="low", choice=None, reason=msg
                ),
                "none",
            )
        notes[key] = dict(
            material=mark["key"],
            source=name,
            source_hash=tag,
            previous=[
                dict(audit=n, action=v["action"], reason=v["reason"], model=v["model"])
                for n, v, _ in valid
            ],
        )
        context[key] = item
        raw[key] = vote
    return raw, notes, context


def inspect(db, raw, notes):
    reports_by_category = defaultdict(list)
    extra = []
    for key, vote in raw.items():
        category = key.split(":")[0]
        if category in CORE:
            reports_by_category[category].append(vote)
        else:
            extra.append(
                dict(
                    **vote,
                    key=key,
                    category=category,
                    proposal={},
                    issue="" if vote["eligible"] else "Review individually",
                )
            )
    rows = (
        review_batch.inspect_rows(
            db,
            [
                dict(name=c, category=c, rows=vs)
                for c, vs in reports_by_category.items()
            ],
        )
        + extra
    )
    # A second proposal for the same word can be relevant even when only
    # one was marked eligible by the original model.
    competing = defaultdict(set)
    for row in rows:
        p = row["proposal"]
        if (
            row["category"] == "families"
            and p
            and p.get("family")
            and row["action"] != "reject"
        ):
            competing[p["word"]].add(
                (p["family"].casefold(), p["prefix"], p["branch"], p["parent"])
            )
    for row in rows:
        row.update(notes[row["key"]])
        p = row["proposal"] or {}
        if (
            row["category"] == "families"
            and p
            and len(competing[p["word"]]) > 1
            and not row["issue"]
        ):
            row["issue"] = "Competing family placements"
        if row["category"] == "families":
            actions.family_repairs(db, row)
        if row.get("narrower") and len(row["narrower"]) == 1:
            # An older generic queue can supply a more specific scope. A
            # dedicated card or an existing link takes precedence over it.
            a, b = p["source"], p["target"]
            sa, sb = row["narrower"][0]
            if (
                not db.execute(
                    """SELECT 1 FROM paronym_review_items WHERE source_lexeme_id=? AND target_lexeme_id=?
                AND source_sense_id IS ? AND target_sense_id IS ?""",
                    (a, b, sa, sb),
                ).fetchone()
                and not db.execute(
                    """SELECT 1 FROM lexeme_relations WHERE relation_type='paronym' AND
                ((source_lexeme_id=? AND target_lexeme_id=? AND source_sense_id IS ? AND target_sense_id IS ?)
                OR (source_lexeme_id=? AND target_lexeme_id=? AND source_sense_id IS ? AND target_sense_id IS ?))""",
                    (a, b, sa, sb, b, a, sb, sa),
                ).fetchone()
            ):
                row.update(
                    alternative="refine",
                    refine=[sa, sb],
                    effect=f"Restrict to senses {sa or 'all'} / {sb or 'all'}.",
                )
    return rows


def evidence(db, item):
    result = dict(item["evidence"])
    words = result.get("words") or [
        x for x in (result.get("word"), result.get("parent")) if x
    ]
    for w in words:
        # Reuse page links from the verified word context. Never include private notes.
        w["references"] = (
            repair.rows(
                db,
                """SELECT p.id,b.title,p.pdf_page,r.surface FROM lexeme_book_refs r
            JOIN pages p ON p.id=r.page_id JOIN books b ON b.id=p.book_id
            WHERE r.lexeme_id=? ORDER BY p.id LIMIT 12""",
                (w["id"],),
            )
            if queue.table_exists(db, "lexeme_book_refs")
            else []
        )
        if queue.table_exists(db, "lexeme_pronunciations"):
            w["readings"] = repair.rows(
                db,
                "SELECT stressed,verification FROM lexeme_pronunciations WHERE lexeme_id=?",
                (w["id"],),
            )
    return result


def public_evidence(value):
    if isinstance(value, dict):
        return {
            k: public_evidence(v)
            for k, v in value.items()
            if k not in {"notes", "reviewer", "source_snapshot"}
        }
    if isinstance(value, list):
        return [public_evidence(v) for v in value]
    return value


def tasks(rows, context, model, *, backlog=False):
    for row in rows:
        key = row["key"]
        category = row["category"]
        item = context[key]
        if not backlog and (
            row["issue"].startswith(("Included with", "Matching family"))
            or row.get("combined")
        ):
            continue
        if category == "pronunciations" and row["action"] == "select":
            continue
        if (
            not backlog
            and not row["issue"]
            and row["eligible"]
            and row["action"] != "reject"
            and not (row["proposal"] or {}).get("parent")
        ):
            continue
        if row["issue"] == "Use the dedicated paronym queue":
            continue
        offered = {"escalate"}
        if row.get("alternative"):
            offered.add(row["alternative"])
        elif item["allow_apply"] or (category == "pronunciations" and item["options"]):
            offered.update(queue.ACTIONS[category])
            if category == "paronyms":
                offered.add("correct")
        if len(offered) == 1:
            continue
        task = dict(
            key=key,
            category=category,
            label=row["label"],
            words=item["words"],
            options=item["options"],
            material=row["material"],
            evidence=public_evidence(item["evidence"]),
            prior=row["previous"],
            issue=row["issue"],
            actions=sorted(offered),
            proposed_change=row.get("effect"),
            path=row.get("path"),
            version=VERSION,
            model=model,
        )
        task["token"] = repair.fingerprint(task)
        yield task


def saved_answer(task, cache, answers):
    evidence = dict(task["evidence"])
    peers = (
        evidence.pop("established_members", [])
        if task["category"] == "families"
        else []
    )
    key = repair.fingerprint({**task, "evidence": evidence, "token": None})
    history = cache.setdefault("escalated", {})
    record = answers.get(task["token"])
    if not record:
        old = history.get(key)
        if not old or peers[: len(old["peers"])] != old["peers"]:
            return None
        record = old["record"]
    if record["model"] != task["model"]:
        raise ValueError("Review provider changed")
    validate_answer(task, record["answer"])
    if task["token"] in answers:
        history[key] = dict(peers=peers, record=record)
    return record


def build(db, config, cache, answers=None, overrides=None):
    backlog = config.get("backlog", False)
    raw, notes, context = collect(
        db, config["categories"], cache, preferred=config["model"] if backlog else None
    )
    initial = inspect(db, raw, notes)
    for item in context.values():
        item["evidence"] = evidence(db, item)
    requests = list(tasks(initial, context, config["model"], backlog=backlog))
    suggestions = {}
    missing = []
    for task in requests:
        record = saved_answer(task, cache, answers or {})
        if not record and backlog:
            # A stopped worker may have checkpointed individual results
            # before it could publish answers.json. Only read an exact task.
            token = task["token"]
            checkpoint = read(
                settings.DATA_DIR / "intelligent-cache" / (token + ".json")
            )
            if checkpoint is not None:
                record = saved_answer(task, cache, {token: checkpoint})
        if not record:
            # Always look up the old specialist answer first. A matching audit
            # already counts as this model's review, including abstentions.
            reviewed = any(v["model"] == task["model"] for v in task["prior"])
            if (
                not reviewed
                and "preserve" not in task["actions"]
                and not (backlog and "reverse" in task["actions"])
            ):
                missing.append(task)
            continue
        answer = record["answer"]
        key = task["key"]
        suggestions[key] = record
        c = task["category"]
        if answer["confidence"] == "high" and answer["action"] in queue.ACTIONS[c]:
            raw[key] = vote_for(
                c, context[key], dict(**answer, id=context[key]["id"]), record["model"]
            )
    for key, action in (overrides or {}).items():
        item = context.get(key)
        c = key.split(":")[0]
        if (
            not item
            or c not in CORE
            or not item["allow_apply"]
            or action not in ("approve", "reject")
        ):
            raise ValueError("Editor choice is no longer available")
        raw[key] = vote_for(
            c,
            item,
            dict(
                id=item["id"],
                action=action,
                confidence="high",
                choice=None,
                reason="Explicit editor choice for this rehearsal",
            ),
            "editor",
        )
    rows = inspect(db, raw, notes) if suggestions or overrides else initial
    queued = {t["key"] for t in (missing if backlog else requests)}
    for row in rows:
        key = row["key"]
        item = context[key]
        row["evidence"] = item["evidence"]
        row["choices"] = item["options"]
        p = row["proposal"] or {}
        row["operation"] = row["action"]
        row["selectable"] = not row["issue"]
        row["tier"] = (
            "ready"
            if row["selectable"]
            else ("uncertain" if key in queued else "human")
        )
        if row["issue"].startswith("Included with"):
            row["tier"] = "grouped"
        if row.get("combined") and row["selectable"]:
            row["operation"] = "consolidate"
        if p.get("redundant") and row["selectable"]:
            row["operation"] = "preserve"
        # Keep the default preview conservative. The explicit backlog
        # review evaluates these after all earlier votes are available.
        if row["selectable"] and (
            row["action"] == "reject"
            or p.get("parent")
            or p.get("kind") == "derivation"
            or row.get("combined")
        ):
            row["tier"] = "human"
        if row.get("alternative"):
            row.update(operation=row["alternative"], tier="human", selectable=True)
        if key in suggestions:
            record = suggestions[key]
            ans = record["answer"]
            row["advice"] = record
            row["tier"] = "human"
            if (
                ans["action"] == "correct"
                and row["category"] == "paronyms"
                and ans["confidence"] == "high"
                and item["allow_apply"]
                and not row.get("narrower")
            ):
                row.update(
                    operation="correct",
                    correction=ans["text"],
                    effect=ans["text"],
                    selectable=True,
                )
            if (
                ans["confidence"] == "high"
                and row["selectable"]
                and row["operation"] in ("approve", "keep", "admit")
                and not p.get("parent")
                and p.get("kind") != "derivation"
                and not any(
                    v["action"] not in ("abstain", row["action"])
                    for v in row["previous"]
                )
            ):
                row["tier"] = "ready"
        if row.get("combined"):
            row["tier"] = "human"
        if row["model"] == "editor":
            row["tier"] = "human"
            if row["operation"] != row["action"] and row["operation"] not in (
                "consolidate",
                "preserve",
            ):
                row.update(
                    selectable=False,
                    issue="This choice needs a different repair. Recheck the evidence.",
                )
        elif (
            row["category"] in CORE
            and p.get("verified")
            and item["allow_apply"]
            and row["action"] == "abstain"
            and not row["selectable"]
        ):
            row["manual"] = ["approve", "reject"]
    if backlog:
        review_backlog.classify(db, rows, config["model"])
    return rows, missing


def signature(rows):
    return repair.fingerprint(rows)


def totals(rows):
    return dict(
        total=len(rows),
        reused=sum(bool(r["source"]) for r in rows),
        **{
            t: sum(r["tier"] == t for r in rows)
            for t in ("ready", "uncertain", "human", "grouped")
        },
    )
