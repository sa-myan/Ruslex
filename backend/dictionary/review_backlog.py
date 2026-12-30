"""Policy for a single, confirmed cleanup of outstanding manual proposals."""

from collections import defaultdict

from .review_checks import placement


def supported(row, action):
    """An abstention can be resolved. An opposing vote needs an editor."""
    if not (row.get("proposal") or {}).get("verified"):
        return False
    if not row.get("source") and not row.get("advice"):
        return False
    if row["model"] == "editor":
        return False
    if any(v["action"] not in ("abstain", action) for v in row["previous"]):
        return False
    if row.get("advice"):
        answer = row["advice"]["answer"]
        operation = "approve" if row["operation"] == "consolidate" else row["operation"]
        if answer["confidence"] != "high" or answer["action"] != operation:
            return False
    return row["action"] == action and row["eligible"] and row["confidence"] == "high"


def decision(row, index, competing):
    """Return the displayed change, or None to leave the item for manual review."""
    if not row["selectable"] or row["key"] in competing:
        return None
    op = row["operation"]
    p = row["proposal"] or {}
    if op == "reject" and not row["issue"] and supported(row, "reject"):
        return "Reject proposal"
    if p.get("kind") in ("synonym", "antonym", "paronym"):
        scope = row.get("refine") if op=="refine" else p.get("senses")
        if not scope or len(scope)!=2 or None in scope:
            return None
    if op == "correct" and row["category"] == "paronyms":
        # Only an explicit, validated replacement. Rejecting a bad explanation
        # alone does not constitute approval of a replacement.
        answer = row.get("advice", {}).get("answer", {})
        if (
            answer.get("confidence") == "high"
            and answer.get("action") == "correct"
            and answer.get("text") == row.get("correction")
            and p.get("verified")
            and not row.get("narrower")
            and not row.get("combined")
            and row["issue"] in ("", "Model abstained", "Individual review required")
            and not any(v["action"] == "reject" for v in row["previous"])
        ):
            return "Correct paronym explanation"
        return None
    if not supported(row, "approve"):
        return None
    if op == "preserve" and not row.get("combined") and p.get("existing"):
        return "Close duplicate, retain existing placement"
    if op == "consolidate" and not row["issue"] and not p.get("existing"):
        for peer in row["combined"]:
            other = index[peer["key"]]
            if (
                other["issue"] != f"Included with family proposal #{row['id']}"
                or not supported(other, "approve")
                or other["key"] in competing
            ):
                return None
        return "Consolidate identical placements"
    if op == "approve" and not row["issue"]:
        if p.get("parent"):
            return "Approve membership with direct parent"
        return "Approve " + p["kind"]
    # A model must have reviewed the exact proposed edit. Never reverse a
    # stored link, replace a synonym or invent a narrower sense automatically.
    if not row.get("advice") or row.get("combined"):
        return None
    if op == "correct" and row.get("patch") and not p.get("existing"):
        return "Correct family prefix and branch"
    if op == "supplement" and p.get("existing") and p.get("parent"):
        return "Add missing direct parent"
    if op == "refine" and row.get("narrower") == [row.get("refine")]:
        return "Use reviewed sense pair"
    return None


def classify(db, rows, model):
    index = {r["key"]: r for r in rows}
    words, pairs = defaultdict(list), defaultdict(list)
    competing = set()
    for row in rows:
        p = row["proposal"] or {}
        # A proposal from an earlier model cannot substitute for a missing
        # answer from the chosen reviewer.
        if row.get("advice", {}).get("model", row["model"]) != model:
            competing.add(row["key"])
        if row["category"] == "families" and p.get("word"):
            words[p["word"]].append(row)
        elif row["category"] == "paronyms" and p.get("source"):
            pairs[p["source"], p["target"]].append(row)
    for group in words.values():
        placements = set()
        for row in group:
            if row["operation"] == "reject" and supported(row, "reject"):
                continue
            placements.add(placement(row["proposal"]))
        if len(placements) > 1:
            competing.update(r["key"] for r in group)
    for group in pairs.values():
        if len(group) > 1:
            competing.update(
                r["key"] for r in group if r["operation"] in ("correct", "refine")
            )
    for row in rows:
        kind = decision(row, index, competing)
        if kind and row["category"] in ("relationships", "paronyms"):
            # The ordinary handlers replace review notes. A populated note
            # belongs to an editor and must survive unattended processing.
            table = (
                "relationship_review_items"
                if row["category"] == "relationships"
                else "paronym_review_items"
            )
            notes = db.execute(
                f"SELECT notes FROM {table} WHERE id=?", (row["id"],)
            ).fetchone()[0]
            if notes and notes.strip():
                kind = None
        if kind:
            row.update(tier="ready", batch_kind=kind)
        elif row["tier"] == "ready":
            row["tier"] = "human"
