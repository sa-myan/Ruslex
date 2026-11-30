"""Lexical identity versus grammatical form for Russian dictionary headwords.

OpenCorpora/pymorphy3 may normalize a participle or gerund to an infinitive,
while the original analysis still has PRTF/PRTS/GRND. Never use that FORM tag
as the part of speech of an infinitive headword.

Common short-only adjectives have no freely interchangeable full adjective.
Keep their lexical POS as ADJS; regular short forms belong to ADJF headwords.
This module never guesses a verb from a participial stem.
"""
from __future__ import annotations

import re

# These entries have specifically short-form modern meanings. This is not a
# comprehensive list; other candidates without a verifiable full form remain
# ADJS and need ordinary review rather than being coerced into ADJF.
SHORT_ONLY_ADJECTIVES = frozenset({"рад", "должен", "горазд"})

VERBAL_FORMS = frozenset({"INFN", "VERB", "PRTF", "PRTS", "GRND"})
INFINITIVE_SHAPE = re.compile(r"[а-яё-]+(?:ть|ти|чь)(?:ся|сь)?\Z")


def is_infinitive_shape(lemma: str) -> bool:
    return bool(INFINITIVE_SHAPE.fullmatch(lemma))


def _headword_pos(morph, lemma: str, candidates: set[str]) -> bool:
    return any(
        str(parse.tag.POS or "") in candidates
        and str(parse.normal_form).casefold() == lemma
        and bool(getattr(parse, "is_known", False))
        for parse in morph.parse(lemma)
    )


def canonical_pos(raw_pos: str, lemma: str, morph) -> str:
    """Return lexeme POS, never blindly copy a surface word-form POS."""
    lemma = lemma.casefold()
    if lemma in SHORT_ONLY_ADJECTIVES and raw_pos in {"ADJF", "ADJS"}:
        return "ADJS"
    if raw_pos in {"INFN", "VERB"}:
        return "VERB"
    if raw_pos in {"PRTF", "PRTS", "GRND"}:
        # Unrecognized/novel participles are not automatically assigned a
        # fictitious verb identity; leave their form tag for human review.
        return ("VERB" if _headword_pos(morph, lemma, {"INFN", "VERB"})
                else raw_pos)
    if raw_pos == "ADJS":
        return ("ADJF" if _headword_pos(morph, lemma, {"ADJF"})
                else "ADJS")
    if raw_pos == "COMP":
        return ("ADJF" if _headword_pos(morph, lemma, {"ADJF"})
                else "COMP")
    return raw_pos


def unverified_form_headword(pos: str) -> bool:
    """A bare participle/gerund is normally a VERB form, not an independent lexeme."""
    return pos in {"PRTF", "PRTS", "GRND"}


def suspicious_identity(lemma: str, pos: str) -> bool:
    """Reject provably wrong lexeme POS even in legacy candidate workspaces."""
    return (pos in {"PRTF", "PRTS", "GRND"} and is_infinitive_shape(lemma)
            or pos == "ADJF" and lemma in SHORT_ONLY_ADJECTIVES)
