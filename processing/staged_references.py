"""Bounded second opinion on unresolved, current textbook passages."""

import json
import re

from lexicon_core import book_refs, lexical, reference_review as review, repair
from . import reference_inference

PROMPT = """These are unresolved morphological matches. A form generated from a
paradigm, similar spelling, title, or neighbouring entry alone is never proof.
For expressions verify the whole construction and intended sense together.
For a geographical sense require an actual place, never a person or brand.
A paired glossary may establish a verb if the translation identifies its
sense. A previous example-quality objection does not decide membership.
Never reverse an identity objection. Reject only a definite mismatch across
all occurrences on the page. Otherwise abstain if no clear positive witness.
"""


def groups(db, *, entry_ids=(), record=None, scope=None):
    """At most two different pages per missing entry/book. Stop at a witness."""
    excluded = book_refs.set_aside(db) | set(lexical.active(db))
    result = {}
    seen = set()
    for r in db.execute(review.OPEN + """
        SELECT r.*,a.book_id FROM available a JOIN book_reference_review r ON r.id=a.id
        JOIN groups g ON g.lexeme_id=a.lexeme_id AND g.book_id=a.book_id
        WHERE g.queue='pending' AND a.status='pending'
        ORDER BY CASE WHEN instr(r.reason,'expression')>0 OR instr(r.surface,' ')>0
            THEN 0 ELSE 1 END, r.priority,r.id"""):
        wid, pid, surface = r["lexeme_id"], r["page_id"], r["surface"]
        pair = (wid, r["book_id"])
        if (
            wid in excluded
            or (entry_ids and wid not in entry_ids)
            or (scope is not None and pair not in scope)
            or len(result.get(pair, ())) >= 2
            or (wid, pid) in seen
        ):
            continue
        # Never re-open prior decisions or spend a call on an obsolete queue card.
        if reference_inference.example_objections(db, wid, pid, surface) is None:
            continue
        item, _, prior, snapshot = review.source(db, r)
        if snapshot != r["snapshot"] or review.conflicts(prior):
            continue
        if not any(s["meaning"].strip() for s in item["meanings"]):
            continue
        if len(surface) < 2 or not any(
            len(book_refs.surface_tokens(p)) > len(surface.split())
            for p in json.loads(r["passages"])
        ):
            continue
        seen.add((wid, pid))
        item.update(
            key=f"{wid}-{pid}-{repair.fingerprint(surface)[:12]}",
            prior=prior,
            staged_snapshot=snapshot,
        )
        result.setdefault(pair, []).append(item)
        if record:
            record(
                pair,
                pid,
                surface,
                "eligible",
                [
                    (
                        h["fingerprint"],
                        h["decision"],
                        h["reason"],
                        h["model"],
                        h["blocks"],
                    )
                    for h in prior
                ],
                (),
            )
    return result, 0, 0


def validate_witness(row):
    # The general checker tokenizes punctuation. A discovered expression must
    # also remain contiguous inside the chosen quotation, including boundaries.
    if " " in row[2] and not re.search(
        rf"(?<![\w‑-]){re.escape(row[2])}(?![\w‑-])", review.normalize(row[10])
    ):
        raise ValueError("Expression must be contiguous in its witness")


def apply_check(db, item, row):
    """Called inside the promoter transaction after reselecting current cards."""
    wid, pid, surface = row[:3]
    key = (wid, pid, surface, item["staged_snapshot"])
    if row[4] == "present":
        for prior in item["prior"]:
            if prior["blocks"]:
                if not review.example_only(prior):
                    raise ValueError("Prior membership objection")
                db.execute(
                    """UPDATE lexeme_book_prior SET blocks=0
                    WHERE lexeme_id=? AND page_id=? AND surface=? AND fingerprint=?
                    AND decision=? AND reason=? AND model=?""",
                    (
                        wid,
                        pid,
                        prior["surface"],
                        prior["fingerprint"],
                        prior["decision"],
                        prior["reason"],
                        prior["model"],
                    ),
                )
        if not db.execute(
            """SELECT 1 FROM lexeme_book_occurrences
            WHERE lexeme_id=? AND page_id=? AND surface=?""",
            row[:3],
        ).fetchone():
            raise ValueError("Staged witness failed publication safeguards")
        db.execute(
            "INSERT OR IGNORE INTO lexeme_book_refs VALUES(?,?,?,'import')", row[:3]
        )
    elif row[4] == "rejected":
        db.execute(
            """UPDATE book_reference_review SET status='stale'
            WHERE lexeme_id=? AND page_id=? AND surface=? AND snapshot=? AND status='pending'""",
            key,
        )
    else:
        # The new uncertainty is part of the history the editor must see.
        _, _, _, snapshot = review.source(db, item["link"])
        db.execute(
            """UPDATE book_reference_review SET snapshot=?
            WHERE lexeme_id=? AND page_id=? AND surface=? AND snapshot=? AND status='pending'""",
            (snapshot, *key),
        )
