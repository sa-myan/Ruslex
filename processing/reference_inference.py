"""Search contiguous phrase paradigms and reuse current textbook witnesses."""

from collections import Counter, defaultdict
from functools import lru_cache
import re

from lexicon_core import book_refs, reference_review as review, repair
from . import reference_material


class Phrases:
    """Index alternative spellings per position, never a Cartesian product."""

    def __init__(self, words, morph):
        self.starts = defaultdict(list)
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
                        parsed.tag.POS == "INFN" and f.tag.POS == "VERB"
                    ):
                        values.add(f.word)
            return frozenset(v.replace("ё", "е") for v in values)

        for wid, word in words.items():
            parts = review.normalize(word["lemma"]).split()
            if len(parts) >= 2:
                slots = tuple(forms(part) for part in parts)
                for first in slots[0]:
                    self.starts[first].append((wid, slots))

    def find(self, keys, n):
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


def _context(page, start, end):
    """A short local clause, never a heading, quotation, list or TV schedule."""
    left = page.rfind("\n", 0, start) + 1
    right = page.find("\n", end)
    line = page[left : right if right != -1 else len(page)].strip()
    if (
        len(line) > 450
        or re.search(r'[|#«»“”"\[\]]|\d[.:]\d\d', line)
        or reference_material.drill(
            reference_material.clean_line(review.normalize(line))
        )
        or len(book_refs.surface_tokens(line))
        <= len(book_refs.surface_tokens(page[start:end]))
    ):
        return ""
    return line


def _structure(parts, morph):
    """Limit automatic reuse to compositional constructions, never arbitrary idioms."""
    if not morph:
        return False
    tags = [{p.tag.POS for p in morph.parse(t) if p.is_known} for t in parts]
    if len(parts) == 2:
        return ("ADJF" in tags[0] and "NOUN" in tags[1]) or (
            "INFN" in tags[0] and "ADVB" in tags[1]
        )
    # Russian reciprocal pronoun with an intervening preposition.
    return (
        len(parts) == 3
        and parts[0] == "друг"
        and "PREP" in tags[1]
        and parts[2] in {"друга", "другу", "другом", "друге"}
    )


class Evidence:
    def __init__(self, db, words, meanings, morph):
        self.db = db
        counts = Counter(
            review.normalize(r[0])
            for r in db.execute(
                "SELECT lemma FROM lexemes WHERE human_status!='hidden'"
            )
        )
        self.expressions = {}
        for wid, w in words.items():
            lemma = review.normalize(w["lemma"])
            if (
                w["entry_type"] == "expression"
                and counts[lemma] == 1
                and len(meanings[wid]) == 1
                and meanings[wid][0]["meaning"].strip()
                and _structure(lemma.split(), morph)
            ):
                self.expressions[wid] = lemma

    def page(self, pid):
        # Do not propagate inferred membership as further evidence.
        return self.db.execute(
            """SELECT e.lexeme_id,e.surface,e.context
            FROM lexeme_pages e JOIN lexemes l ON e.lexeme_id=l.id
            WHERE e.page_id=? AND l.human_status!='hidden' AND length(e.context) BETWEEN 1 AND 1000
            ORDER BY length(e.context),e.lexeme_id,e.surface""",
            (pid,),
        ).fetchall()

    def prove(self, item, page, offsets, citations):
        wid, pid, surface = (
            item["link"][k] for k in ("lexeme_id", "page_id", "surface")
        )
        if self.expressions.get(wid) != surface:
            return
        objections = example_objections(self.db, wid, pid, surface)
        if objections is None:
            return
        text = item["page"]
        for start, end in offsets:
            raw = text[start:end]
            if (
                "\n" in raw
                or review.normalize(raw) != surface
                or re.search("[A-Za-zÀ-ÿ_]", raw)
                or any(t[0].isupper() for t in raw.split()[1:])
            ):
                continue
            line = _context(text, start, end)
            if not line:
                continue
            for source, form, quote in citations:
                if source == wid or not book_refs.contains_surface(
                    book_refs.surface_tokens(quote), book_refs.surface_tokens(form)
                ):
                    continue
                # Locate this very occurrence, even when the phrase repeats.
                if text.find(quote, max(0, end - len(quote)), start + len(quote)) < 0:
                    continue
                if review.normalize(form) not in surface.split():
                    # A reciprocal phrase can also be attested by its verb.
                    preceding = review.normalize(
                        text[max(0, start - 50) : start]
                    ).split()
                    if (
                        len(surface.split()) != 3
                        or not preceding
                        or preceding[-1] != review.normalize(form)
                    ):
                        continue
                try:
                    row = book_refs.check_row(
                        item,
                        dict(
                            decision="present",
                            confidence="high",
                            excerpt=line,
                            reason=f"Exact expression in an accepted textbook excerpt for entry {source}.",
                        ),
                        "deterministic:shared-expression-v1",
                    )
                except ValueError:
                    continue
                return row, dict(
                    entry_id=wid,
                    lemma=item["word"]["lemma"],
                    book=page["title"],
                    book_id=page["book_id"],
                    page_id=pid,
                    printed_page=page["printed_page"],
                    witness=row[10],
                    format="shared_expression",
                    source_entry_id=source,
                    example_objections=[r["reason"] for r in objections],
                )
