"""Read-only audit of the dictionary's default Not from a book selection."""

from collections import Counter, defaultdict
import re

from lexicon_core import book_refs, reference_review
from . import (
    context_meanings,
    morphology_references,
    staged_references,
    vocabulary_lists,
)
from .storage import read_database


def _snapshot(db):
    db.execute("BEGIN")
    if not book_refs.has_table(db, reference_review.TABLE):
        raise ValueError(
            "Book gap comparisons require a database with book reference review"
        )
    summary, entries = morphology_references.exclusion_snapshot(db)
    pairs = set(
        map(
            tuple,
            db.execute("""
        SELECT DISTINCT o.lexeme_id,p.book_id FROM lexeme_book_occurrences o
        JOIN pages p ON p.id=o.page_id
    """),
        )
    )
    return summary, entries, pairs


def _labels(entries, ids, limit=8):
    return [f"{wid} {entries[wid]['lemma']}" for wid in sorted(ids)[:limit]]


def _compare(old, old_pairs, entries, pairs, details):
    gained = pairs - old_pairs
    first = {wid for wid, _ in gained} - {wid for wid, _ in old_pairs}
    left = old.keys() - entries.keys()
    joined = entries.keys() - old.keys()
    moves = {
        wid: f"{old[wid]['category']} -> {entries[wid]['category']}"
        for wid in sorted(old.keys() & entries.keys())
        if old[wid]["category"] != entries[wid]["category"]
    }
    result = {
        "before": len(old),
        "new_entry_book_pairs": len(gained),
        "lost_entry_book_pairs": len(old_pairs - pairs),
        "left_filter_with_first_link": len(left & first),
        "left_filter_other": len(left - first),
        "entered_filter": len(joined),
        "changed_category": dict(Counter(moves.values())),
        "first_link_sample": _labels(old, left & first, 20),
        "changed_category_sample": _labels(entries, moves),
    }
    if details:
        result.update(
            left_ids=sorted(left),
            entered_ids=sorted(joined),
            category_changes=moves,
            gained_pairs=sorted(gained),
            lost_pairs=sorted(old_pairs - pairs),
        )
    return result


def _meanings(db, entries, workspace):
    work = workspace / "context-meanings"
    if not (work / "manifest.json").is_file():
        raise ValueError("No saved context-meanings manifest in that workspace")
    ids = {i for i, row in entries.items() if row["category"] == "missing_meaning"}
    # An empty ID list means unrestricted in the context processor.
    exclusions = defaultdict(set)
    items = context_meanings._candidates(db, ids, exclusions=exclusions) if ids else {}
    plan, _ = context_meanings._plan(work, items, details=True)
    ready = set()
    for row in plan["entries"]:
        wid = row["entry_id"]
        entries[wid]["context_state"] = row["state"]
        if row.get("senses"):
            ready.add(wid)
        if row["state"] == "protected":
            entries[wid]["protected_reasons"] = sorted(exclusions[wid])
    for wid in ids - items.keys():
        entries[wid]["context_state"] = "outside_context_scope"
    compact = vocabulary_lists.compact(plan, exclusions, ())
    return {
        "states": dict(Counter(entries[i]["context_state"] for i in ids)),
        "protected_reasons": compact["protected_entries_by_reason"],
        "proposed_references": plan["references_ready"],
        "proposed_meaning_sample": _labels(entries, ready),
        "awaiting_sample": _labels(
            entries, (i for i in ids if entries[i]["context_state"] == "awaiting_astra")
        ),
    }


def _history(db, entries):
    """Overlapping clues about the residual group, never a reason to hide it."""
    ids = {i for i, w in entries.items() if w["category"] == "other_unconfirmed"}
    signals = defaultdict(set)
    for wid, decision in db.execute("""
        SELECT lexeme_id,decision FROM lexeme_book_checks
        UNION SELECT lexeme_id,'prior_block' FROM lexeme_book_prior WHERE blocks=1
    """):
        if wid in ids:
            signals[wid].add(decision if decision != "present" else "past_positive")
    for (wid,) in db.execute(reference_review.NO_HITS):
        if wid in ids:
            signals[wid].add("no_hits")
    counts = Counter()
    for wid in sorted(ids):
        entries[wid]["history"] = sorted(signals[wid])
        counts.update(entries[wid]["history"] or ["no_check_or_block"])
    return dict(counts)


def audit(source, backups, *, before=None, meanings=None, details=False):
    previous = None
    if before is not None:
        if not re.fullmatch(r"before-[a-zA-Z0-9_.+-]+\.db", before):
            raise ValueError("Use the filename of an uncompressed processing backup")
        path = backups / before
        if not path.is_file() or path.is_symlink():
            raise ValueError("Processing backup unavailable")
        with read_database(path) as db:
            _, old, old_pairs = _snapshot(db)
            previous = old, old_pairs

    with read_database(source) as db:
        summary, entries, pairs = _snapshot(db)
        result = {
            "visible_after_excluding_all_books": len(entries),
            "breakdown": summary["breakdown"],
            "ai_calls": 0,
            "live_mutation": "none",
        }
        if previous is not None:
            result["comparison"] = _compare(*previous, entries, pairs, details)
        if meanings is not None:
            result["missing_meaning_review"] = _meanings(db, entries, meanings)

        # Eligibility is narrower than the inbox. Deferred passages, prior
        # checks and conflicts remain visible without being sent back to AI.
        groups, _, _ = staged_references.groups(db)
        eligible = {wid for wid, _ in groups if wid in entries}
        result["eligible_staged_pairs"] = len(groups)
        result["eligible_pairs_in_filter"] = sum(wid in entries for wid, _ in groups)
        result["eligible_in_filter_sample"] = _labels(entries, eligible)
        places = [i for i, w in entries.items() if w["label"] == "geography"]
        result["geography_in_filter"] = len(places)
        result["geography_in_filter_sample"] = _labels(entries, places)
        result["other_unconfirmed_history"] = _history(db, entries)
        result["other_unconfirmed_sample"] = _labels(
            entries,
            (i for i, w in entries.items() if w["category"] == "other_unconfirmed"),
        )
        if details:
            for wid, row in entries.items():
                row["eligible_for_staged_review"] = wid in eligible
            result["entries"] = list(entries.values())
    return result
