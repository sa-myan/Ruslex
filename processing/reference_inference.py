"""Search contiguous phrase paradigms without inferring meaning from adjacent words."""

from collections import defaultdict
from functools import lru_cache
import re

from lexicon_core import reference_review as review, repair, word_usage


class Phrases:
    """Index alternative spellings per position, never a Cartesian product."""

    def __init__(self, words, morph):
        self.starts = defaultdict(list)
        self.passive = defaultdict(list)
        if not morph:
            return

        @lru_cache(maxsize=4096)
        def forms(part):
            values = {part}
            parses = morph.parse(part)
            if any(
                p.is_known and p.tag.POS in ("PREP", "CONJ", "PRCL") for p in parses
            ):
                return frozenset({part.replace("ё", "е")})
            for parsed in parses:
                if not parsed.is_known or parsed.tag.POS not in {
                    "ADJF",
                    "NOUN",
                    "NPRO",
                    "INFN",
                    "PRTF",
                }:
                    continue
                for f in parsed.lexeme:
                    if f.tag.POS == parsed.tag.POS or (
                        parsed.tag.POS == "INFN" and f.tag.POS in {"VERB", "PRTF", "PRTS"}
                    ):
                        values.add(f.word)
            return frozenset(v.replace("ё", "е") for v in values)

        for wid, word in words.items():
            parts = review.normalize(word["lemma"]).split()
            if len(parts) >= 2:
                slots = tuple(forms(part) for part in parts)
                lemma = " ".join(parts)
                head = word_usage.PASSIVE_HEADS.get(lemma)
                if head:
                    for first in forms(head) | slots[1]:
                        self.passive[first].append((wid, lemma))
                for first in slots[0]:
                    self.starts[first].append((wid, slots))
                if word_usage.reversible_pair(parts) and slots[0].isdisjoint(slots[1]):
                    for first in slots[1]:
                        self.starts[first].append((wid, slots[::-1]))

    def find(self, keys, n):
        if n + 1 < len(keys):
            for wid, lemma in self.passive.get(keys[n], ()):
                if word_usage.passive_pair(lemma, keys[n:n+2]):
                    yield wid, n + 1
        for wid, slots in self.starts.get(keys[n], ()):
            if n + len(slots) <= len(keys) and all(
                keys[n + i] in slot for i, slot in enumerate(slots[1:], 1)
            ):
                yield wid, n + len(slots) - 1


# Explicit teaching objections only. Free-form negative identity judgements
# must not be relaxed on the strength of a neighbouring entry.
_EXAMPLE = re.compile(
    r"(?:the )?(?:gloss(?:ary)? (?:gives a translation|points to [a-z-]+),? but "
    r"(?:(?:the )?exercise gives )?no (?:contextual )?example(?: (?:of|with) [a-z -]+)?"
    r"|(?:phrase|expression|collocation|word|entry) (?:appears|occurs) only "
    r"(?:in|as) (?:a |an )?(?:list|heading|label|prompt|drill|table|fragment)"
    r"(?:,? (?:with no|without a) (?:contextual )?(?:example|sentence))?)\.?"
)


def example_objections(db, wid, pid, surface):
    """None is a veto. An empty list means there is no block to resolve."""
    if db.execute(
        "SELECT 1 FROM lexeme_book_checks WHERE lexeme_id=? AND page_id=?", (wid, pid)
    ).fetchone():
        return None
    rows = repair.rows(
        db,
        """SELECT * FROM lexeme_book_prior
        WHERE lexeme_id=? AND page_id=? AND blocks=1""",
        (wid, pid),
    )
    for row in rows:
        text = " ".join(row["reason"].casefold().split())
        if (
            row["surface"] != surface
            or not review.example_only(row)
            or not _EXAMPLE.fullmatch(text)
        ):
            return None
    return rows
