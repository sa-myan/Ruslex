"""Bounded second opinion on unresolved, current textbook passages."""

from collections import Counter
from dataclasses import dataclass
import json
import re

from lexicon_core import book_refs, lexical, reference_review as review, repair
from . import reference_inference

PROMPT = """These are unresolved morphological matches. A form generated from a
paradigm, similar spelling, title, or neighbouring entry alone is never proof.
For expressions verify the whole construction and intended sense together.
For every present result also include integer sense_id identifying the active
meaning actually illustrated, and explain the grammatical reading in context.
A component citation never proves the phrase. Account for prepositions and
syntax immediately outside the excerpt. For example, в настоящее время
means currently and does not illustrate the grammatical present tense.
A proper name or title never establishes a common meaning by itself.
For a geographical sense require an actual place, never a person or brand.
A named facility can support its own entry. A plant named after a town
does not by itself establish a reference to the town.
For every present result classify the quoted use in usage. Choose lexical
for a word or an expression that illustrates its own active meaning, place
for an actual geographical referent (including a named street or facility),
person, organization, title, component or unclear otherwise. Only lexical
and place can be present. A reviewed_place must denote a place. A name
referring to a man is never evidence for a city of the same name.
A token inside a larger construction must illustrate the selected meaning
and POS of the token itself. A conjunction such as потому что alone does
not establish an independent adverb meaning "therefore". When a sense
explicitly covers a construction, verify that exact construction.
A paired glossary may establish a verb if the translation identifies its
sense. A previous example-quality objection does not decide membership.
Never reverse an identity objection. Reject only a definite mismatch across
all occurrences on the page. Otherwise abstain if no clear positive witness.
"""


# Older checkpoints only give a prose explanation. A conflict can stop
# publication, but the absence of a conflict never proves a match.
PERSON_DESCRIPTION = re.compile(
    r"\b(?:personal name|given name|person['’]s name|first name|patronymic|surname)\b", re.I
)


@dataclass(frozen=True)
class ReviewPolicy:
    places: frozenset = frozenset()
    holds: frozenset = frozenset()

    @classmethod
    def current(cls, db, staged, holds=()):
        if not staged:
            if holds:
                raise ValueError("Holds require staged reference review")
            return cls()
        names = book_refs.name_kinds(db)
        return cls(frozenset(i for i, kind in names.items() if kind == "geography"),
                   frozenset(holds))

    def hold_reason(self, row, record):
        value = record["result"]
        if PERSON_DESCRIPTION.search(value["reason"]):
            return "Explanation mentions a personal name or person"
        if row[0] in self.places and re.search(
            r"\b(?:is|denotes|refers to) (?:a |the )?(?:person|man|woman)\b", value["reason"], re.I
        ):
            return "Explanation identifies a person for a geographical entry"
        if record.get("sense_review") not in (None, 1):
            usage = value.get("usage")
            if usage not in ("lexical", "place"):
                return "No independent lexical or geographical use established"
            if row[0] in self.places and usage != "place":
                return "Reviewed geographical entry needs a place witness"
            if usage == "place" and row[0] not in self.places:
                return "Place witness needs a reviewed geographical identity"
        if row[:2] in self.holds:
            return "Passage explicitly held for editor review"
        return ""


def groups(db, *, entry_ids=(), record=None, scope=None):
    """One surface per page. Stop at a witness. Bound unattended imports."""
    excluded = book_refs.set_aside(db) | set(lexical.active(db))
    # The same expression may still exist under two POS codes. An AI
    # witness for one must not silently choose between distinct records.

    counts = Counter(lemma for wid, lemma in db.execute("""SELECT id,lemma FROM lexemes
        WHERE human_status!='hidden' AND instr(lemma,' ')>0""") if wid not in excluded)
    duplicates = {lemma for lemma, count in counts.items() if count > 1}
    result = {}
    seen = set()
    held = set()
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
            or (scope is not None and len(result.get(pair, ())) >= 2)
            or (wid, pid) in seen
        ):
            continue
        # Never re-open prior decisions or spend a call on an obsolete queue card.
        if reference_inference.example_objections(db, wid, pid, surface) is None:
            continue
        item, _, prior, snapshot = review.source(db, r)
        if snapshot != r["snapshot"] or review.conflicts(prior):
            continue
        if not book_refs.compatible(item["word"]["lemma"], item["word"]["pos"], surface):
            continue
        if item["word"]["lemma"] in duplicates:
            held.add(pair)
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
    return result, len(held), 0


def validate_witness(row, item, value, *, legacy=False):
    # A legacy single-sense review already identified one precise target.
    # With multiple meanings there is no way to recover the chosen one.
    active = {s["id"] for s in item["meanings"] if s["meaning"].strip()}
    sid = value.get("sense_id")
    if not (legacy and sid is None and len(active) == 1):
        if type(sid) is not int or sid not in active:
            raise ValueError("No current meaning selected")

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
