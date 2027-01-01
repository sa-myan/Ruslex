"""Read-only cross-queue identity, coverage and link checks. No schema changes."""

import json
from collections import defaultdict

from . import relationships, repair

OPEN = ("pending", "deferred")
LEXICAL = ("synonym", "antonym", "paronym")


def gaps(db):
    return repair.rows(
        db,
        """
        SELECT l.id, l.lemma, l.pos, l.human_status AS status,
               EXISTS(SELECT 1 FROM senses WHERE lexeme_id=l.id) AS prior
        FROM lexemes l WHERE l.human_status!='hidden' AND NOT EXISTS(
            SELECT 1 FROM senses WHERE lexeme_id=l.id AND active=1
              AND length(trim(coalesce(meaning,''),char(9,10,13,32,160)))>0)
        ORDER BY l.lemma,l.id""",
    )


def proposals(db):
    """UI ids are opaque. Even = book proposal, odd = dictionary paronym."""
    tables = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    for bit, table, kind, extra in (
        (
            0,
            "relationship_review_items",
            "r.relation_type",
            "JOIN books b ON b.id=r.book_id",
        ),
        (1, "paronym_review_items", "'paronym'", ""),
    ):
        if table not in tables:
            continue
        for row in repair.rows(
            db,
            f"""
            SELECT r.id AS original, s.lemma AS source, t.lemma AS target,
                   r.review_status AS status, r.reviewed_at AS decided_at,
                   julianday(r.reviewed_at) AS stamp, {kind} AS kind,
                   s.id AS a,t.id AS b,r.source_sense_id AS sa,r.target_sense_id AS sb
            FROM {table} r JOIN lexemes s ON s.id=r.source_lexeme_id
            JOIN lexemes t ON t.id=r.target_lexeme_id {extra}
            WHERE s.human_status!='hidden' AND t.human_status!='hidden'""",
        ):
            row["id"] = 2 * row["original"] + bit
            row["category"] = "paronyms" if bit else "relationships"
            row["edge"] = relationships.canonical(
                row["a"], row["b"], row["kind"], row["sa"], row["sb"]
            )
            yield row


def approval_scopes(db):
    """A manual choice or an earlier AI refinement can narrow the original scope."""
    tables = {
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    scopes = {}
    for table, condition, field, bit in (
        ("_rx_review_undo", "kind='relationship'", "item_id", 0),
        ("paronym_review_items", "review_status='approved'", "id", 1),
    ):
        if table not in tables:
            continue
        for rid, raw in db.execute(
            f"SELECT {field},created_relation FROM {table} WHERE {condition}"
        ):
            if not raw:
                continue
            try:
                obj = json.loads(raw)
                rel = obj.get("current_relation", obj)
                scopes[2 * rid + bit] = relationships.canonical(
                    rel["source_lexeme_id"],
                    rel["target_lexeme_id"],
                    rel["relation_type"],
                    rel["source_sense_id"],
                    rel["target_sense_id"],
                )
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
    return scopes


def effective(row, scopes):
    edge = scopes.get(row["id"])
    if row["status"] != "approved" or not edge or edge[:3] != row["edge"][:3]:
        return row
    sa, sb = edge[3:] if row["a"] == edge[0] else edge[3:][::-1]
    return dict(row, edge=edge, sa=sa, sb=sb)


def project(rows):
    """One outstanding card per exact scope. Originals stay available for undo."""
    groups = defaultdict(list)
    for row in rows:
        groups[row["edge"]].append(row)
    for group in groups.values():
        if all(r["status"] in OPEN for r in group):
            # Honour a deferral and prefer the contrast/synonym-aware record.
            yield max(
                group, key=lambda r: (r["status"] == "deferred", r["id"] % 2, -r["id"])
            )


def scope_issues(db, edges):
    words = defaultdict(dict)
    for sid, wid, meaning in db.execute(
        "SELECT id,lexeme_id,meaning FROM senses WHERE active=1"
    ):
        if (meaning or "").strip():
            words[wid][sid] = meaning
    groups = defaultdict(set)
    for a, b, kind, sa, sb in edges:
        groups[a, b, kind].add((sa, sb))
    issues = defaultdict(list)
    for edge in edges:
        a, b, kind, sa, sb = edge
        if any(s is not None and s not in words[w] for w, s in ((a, sa), (b, sb))):
            issues[edge].append(
                "A selected meaning is inactive, empty or belongs to another word."
            )
        if kind not in LEXICAL:
            continue
        if not words[a] or not words[b]:
            issues[edge].append("A word has no active meaning.")
        if sa is None or sb is None:
            issues[edge].append("The proposal leaves a meaning unspecified.")
        if relationships.narrower(groups[a, b, kind], (sa, sb)):
            issues[edge].append("A more specific link or proposal exists.")
        for other in (("paronym", "antonym") if kind == "synonym" else ("synonym",)):
            if any(
                all(x is None or y is None or x == y for x, y in zip((sa, sb), pair))
                for pair in groups[a, b, other]
            ):
                issues[edge].append(f"Overlapping {other} scope. Check both meanings.")
    return words, issues


def _manual(actor):
    return not any(
        marker in (actor or "").lower()
        for marker in ("intelligent review:", "ai second pass:", "ai review:")
    )


def _placements(db, words):
    """Use current saved membership for approvals, original suggestion for rejections."""

    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='family_review_items'"
    ).fetchone():
        return
    members = defaultdict(list)
    for wid, label, prefix, branch in db.execute("""
        SELECT m.lexeme_id,f.label,m.prefix,m.branch FROM family_members m
        JOIN word_families f ON f.id=m.family_id ORDER BY m.id"""):
        members[wid].append(dict(label=label, prefix=prefix, branch=branch))
    for rid, wid, status, payload, actor, date in db.execute("""
        SELECT id,lexeme_id,status,payload,reviewer,reviewed_at FROM family_review_items
        WHERE status IN ('approved','rejected','auto_applied') ORDER BY id"""):
        if wid not in words:
            continue
        flags = []
        if status == "rejected":
            try:
                proposal = json.loads(payload)
                placement = [
                    {k: proposal.get(k) for k in ("label", "prefix", "branch")}
                ]
                if placement[0] in members[wid]:
                    flags.append(
                        "Rejected placement matches an existing membership. Check the parent too."
                    )
            except (ValueError, AttributeError, TypeError):
                placement = []
                flags.append("Cannot read the original family proposal.")
        else:
            placement = members[wid]
            if not placement:
                flags.append("No current membership for this approved word.")
            for m in placement:
                if m["prefix"] and not m["branch"]:
                    flags.append("Family prefix recorded without a branch.")
        yield dict(
            key=f"F{rid}",
            kind="family",
            words=[wid],
            status=status,
            date=date,
            flags=flags,
            placement=placement,
            assess=status != "auto_applied" and _manual(actor) and bool(placement),
        )


def audit(db):
    """Return an editor report and separate, bounded, blind second-opinion inputs."""
    scopes = approval_scopes(db)
    rows = [effective(row, scopes) for row in proposals(db)]
    graph = relationships.Graph(db)
    active = set(graph.scopes) | {r["edge"] for r in rows if r["status"] in OPEN}
    senses, issues = scope_issues(db, active)
    structural = defaultdict(list)
    for rid, reason in graph.issues(db):
        structural[rid].append(reason.replace("_", " "))
    words = {
        wid: dict(lemma=lemma, pos=pos, aspect=aspect)
        for wid, lemma, pos, aspect in db.execute(
            "SELECT id,lemma,pos,aspect FROM lexemes WHERE human_status!='hidden'"
        )
    }
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    actors = {}
    grouped = defaultdict(list)
    for bit, table in enumerate(("relationship_review_items", "paronym_review_items")):
        if table in tables:
            actors.update(
                {
                    rid * 2 + bit: actor
                    for rid, actor in db.execute(f"SELECT id,reviewer FROM {table}")
                }
            )
    for r in rows:
        grouped[r["edge"]].append(r)
    approved = set()
    items = []
    for r in rows:
        edge, status = r["edge"], r["status"]
        group = grouped[edge]
        flags = list(issues[edge]) if status != "rejected" else []
        if len(group) > 1:
            flags.append("Multiple proposals for the same pair and meanings.")
        if status == "approved":
            approved.add(edge)
            if edge not in graph.scopes:
                flags.append("Exact link absent. It may have been refined or replaced.")
        if status == "rejected" and edge in graph.scopes:
            flags.append("Rejected proposal matches a live link.")
        if {x["status"] for x in group} >= {"approved", "rejected"}:
            flags.append("Opposite saved decisions for the same link.")
        if status in OPEN and edge in graph.scopes:
            flags.append("Exact link already present.")
        key = ("P" if r["id"] % 2 else "R") + str(r["original"])
        items.append(
            dict(
                key=key,
                kind=r["kind"],
                status=status,
                date=r["decided_at"],
                words=[r["a"], r["b"]],
                scope=[r["sa"], r["sb"]],
                flags=flags,
                assess=(status not in OPEN and _manual(actors[r["id"]]))
                or bool(flags and status == "approved" and edge not in graph.scopes)
                or bool(
                    status in OPEN
                    and r["kind"] in LEXICAL
                    and (r["sa"] is None or r["sb"] is None)
                    and senses[r["a"]]
                    and senses[r["b"]]
                    and edge not in graph.scopes
                ),
            )
        )
    for rid, edge in graph.rows.items():
        a, b, kind, sa, sb = edge
        problems = structural[rid] + issues[edge]
        if not problems or (
            edge in approved
            and not structural[rid]
            and any(
                _manual(actors[r["id"]])
                for r in grouped[edge]
                if r["status"] == "approved"
            )
        ):
            continue
        items.append(
            dict(
                key=f"L{rid}",
                kind=kind,
                words=[a, b],
                status="live",
                scope=[sa, sb],
                flags=problems,
                assess=True,
            )
        )
    families = list(_placements(db, words))
    items.extend(families)

    targets = {}
    passages = defaultdict(list)
    wanted = {w for i in items if i["assess"] for w in i["words"]}
    if wanted and "lexeme_pages" in tables:
        for wid, context in db.execute("""SELECT lexeme_id,substr(context,1,360)
                FROM lexeme_pages WHERE length(trim(context))>0
                ORDER BY lexeme_id,count DESC,page_id,surface"""):
            if (
                wid in wanted
                and len(passages[wid]) < 2
                and context not in passages[wid]
            ):
                passages[wid].append(context)
    for i in items:
        ids = i["words"]
        i["words"] = [
            dict(id=w, lemma=words.get(w, {}).get("lemma", "Unavailable")) for w in ids
        ]
        if "scope" in i:
            i["meanings"] = [
                senses[w].get(s, "Unspecified" if s is None else "Unavailable")
                for w, s in zip(ids, i["scope"])
            ]
        assess = i.pop("assess")
        if assess and all(w in words for w in ids):
            # No actor, prior verdict, personal notes or click history in the prompt.
            task = dict(
                kind=i["kind"],
                words=[
                    dict(
                        **words[w],
                        meanings=list(senses[w].values())[:10],
                        examples=passages[w],
                    )
                    for w in ids
                ],
                selected=i.get("meanings"),
                placements=i.get("placement"),
            )
            token = repair.fingerprint(task)
            targets[token] = task
            i["token"] = token
    return (
        dict(
            missing=gaps(db),
            items=items,
            totals=dict(
                links=len(graph.rows),
                decisions=sum(r["status"] not in OPEN for r in rows),
                families=len(families),
                proposals=sum(r["status"] in OPEN for r in rows),
                targets=len(targets),
            ),
        ),
        targets,
    )


def summarize(report, opinions):
    """Only show a model warning when both the evidence and the proposed action match."""
    findings = []
    matched = 0
    for item in report["items"]:
        answer = opinions.get(item.get("token"))
        if answer:
            matched += 1
            expected = "reject" if item["status"] == "rejected" else "approve"
            if (
                answer["confidence"] == "high"
                and answer["vote"] in ("approve", "reject")
                and (answer["vote"] != expected or item["status"] in OPEN)
            ):
                item = dict(item, advice=answer)
        if item["flags"] or "advice" in item:
            findings.append(item)
    findings.sort(key=lambda i: ("advice" not in i, i["status"] in OPEN, i["key"]))
    return dict(report, items=findings, matched=matched)
