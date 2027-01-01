"""Read-only checks shared by combined preflight, selection and confirmed save."""

from collections import defaultdict
from lexicon_core import families, relationships, repair


def membership(db, proposal, evidence):
    """An existing row is redundant only if no editorial work would be lost."""
    fid = evidence["family"][0]["id"]
    member = next((m for m in evidence["membership"] if m["family_id"] == fid), None)
    if not member:
        return ""
    proposal["existing"] = {
        k: member[k] for k in ("id", "prefix", "branch", "usage_note")
    }
    parent = proposal["parent"]
    missing = (
        parent is not None
        and not db.execute(
            """SELECT 1 FROM lexeme_relations WHERE relation_type='derivation'
        AND source_lexeme_id=? AND target_lexeme_id=?""",
            (parent, proposal["word"]),
        ).fetchone()
    )
    changes = []
    if missing:
        changes.append("missing direct parent")
    if placement(proposal)[:2] != placement(member)[:2]:
        changes.append("branch or prefix differs")
    if (
        proposal["note"].strip()
        and proposal["note"].strip() != member["usage_note"].strip()
    ):
        changes.append("different usage note")
    if changes:
        return "Already a member · " + ", ".join(changes)
    proposal["redundant"] = True
    return ""


def placement(p):
    return (
        families.prefix_key(p["prefix"]),
        p["branch"].strip(),
        p.get("family"),
        p.get("parent"),
    )


def group_families(groups):
    for group in groups.values():
        if len(group) < 2:
            continue
        if len({placement(row["proposal"]) for row in group}) > 1:
            for row in group:
                row["issue"] = "Multiple family approvals for one word"
            continue
        # Prefer the first nonempty usage note. Original payloads, including
        # alternative wording, remain individually inspectable in history.
        group.sort(key=lambda r: (not r["proposal"]["note"].strip(), r["id"]))
        leader = group[0]
        leader["combined"] = []
        for peer in group[1:]:
            peer["issue"] = f"Included with family proposal #{leader['id']}"
            leader["combined"].append(
                dict(
                    id=peer["id"],
                    key=peer["key"],
                    model=peer["model"],
                    note=peer["proposal"]["note"],
                    reason=peer["reason"],
                    original=peer["proposal"]["reason"],
                )
            )


def trace_cycles(db, graph, edges):
    """Distinguish persisted relation IDs from proposed arcs in the same batch."""
    live = defaultdict(list)
    proposed = defaultdict(list)
    for rid, (a, b, kind, _, _) in graph.rows.items():
        if kind == "derivation":
            live[a, b].append(rid)
    for (a, b, kind, _, _), group in edges.items():
        if kind == "derivation":
            for row in group:
                if row["action"] == "approve":
                    proposed[a, b].append(row)
                    graph.children[a].add(b)
    labels = dict(db.execute("SELECT id,lemma FROM lexemes"))
    for (a, b), group in proposed.items():
        path = relationships.derivation_path(graph, b, a)
        if not path:
            continue
        steps = [
            dict(
                source=x,
                target=y,
                source_label=labels.get(x),
                target_label=labels.get(y),
                relations=live[x, y],
                proposals=[r["key"] for r in proposed[x, y]] if not live[x, y] else [],
            )
            for x, y in zip(path, path[1:])
        ]
        for row in group:
            row.update(issue="Derivation cycle", path=steps)


def scope_checks(db, rows):
    scopes = relationships.paronym_scopes(db, pending=True)
    for row in rows:
        if row["category"] != "paronyms" or row["action"] != "approve" or row["issue"]:
            continue
        p = row["proposal"]
        a, b, _, sa, sb = relationships.canonical(
            p["source"], p["target"], "paronym", *p["senses"]
        )
        if relationships.narrower(scopes[a, b], (sa, sb)):
            row["issue"] = "A more specific paronym mapping exists or is under review"
            row["narrower"] = [
                list(other)
                for other in sorted(scopes[a, b], key=str)
                if relationships.narrower([other], (sa, sb))
            ]


def selection_effect(row):
    # Bind any extra decisions to the exact preview. A later change in the
    # composition of a consolidated group must never expand a signed selection.
    return [
        [p["key"] for p in row.get("combined", [])],
        bool((row.get("proposal") or {}).get("redundant")),
    ]
