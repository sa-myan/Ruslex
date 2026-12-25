"""Identity constraints shared by book imports, saved verdicts and editor review."""

import re
import unicodedata

from .russian_text import ocr_stress

QUANTITY = {"мало", "много"}
# These are independent dictionary headwords in Ruslex. A degree relationship
# does not make the tokens interchangeable in a book or an expression.
COMPARATIVES = {"мало": "менее", "много": "более"}


def spelling(value):
    text = unicodedata.normalize("NFC", ocr_stress(value))
    return (
        text.lower()
        .replace("\u0301", "")
        .replace("\u0300", "")
        .replace("‑", "-")
        .strip()
    )


def compatible(lemma, pos, surface):
    """Reject a different word even if an old import recorded it as a form."""
    if pos != "ADVB" and not (pos == "NUMR" and lemma in QUANTITY):
        return True
    if " " in lemma:
        return True
    return spelling(surface).replace("ё", "е") == spelling(lemma).replace("ё", "е")


def component_lemma(lemma, pos, surface):
    """Repair known comparative substitutions without guessing other components."""
    if compatible(lemma, pos, surface):
        return lemma
    if pos == "ADVB" and COMPARATIVES.get(lemma) == spelling(surface):
        return spelling(surface)
    return None


def quantity_pattern(lemma, patterns):
    if lemma not in QUANTITY:
        return False
    return any(
        re.match(rf"^{lemma}\s+(?:кого/чего|чего/кого|чего|кого)\s*\?", spelling(p))
        for p in patterns
    )


def quantity_conflict(lemma, pos, quote):
    """Veto clear conflicts only. Never infer a positive link from adjacency."""
    if (
        lemma not in QUANTITY
        or pos not in {"ADVB", "NUMR"}
        or not isinstance(quote, str)
        or not quote
    ):
        return False
    text = spelling(quote)
    hits = list(re.finditer(rf"(?<![\w-]){lemma}(?![\w-])", text))
    if len(hits) != 1:
        return False
    after = re.match(r"[ \t]+([а-яё]+)(?![\w-])", text[hits[0].end() :])
    if not after:
        return False
    from .russian_text import analyzer

    try:
        morph = analyzer()
    except ImportError:
        return False
    known = [p.tag for p in morph.parse(after[1]) if p.is_known]
    if not known:
        return False
    if pos == "ADVB":
        return any(t.POS == "NOUN" and t.case == "gent" for t in known) and all(
            t.POS == "NOUN" for t in known
        )
    # A preceding genitive can be separated from its quantifier by a verb.
    # Limit this check to a direct subject + adverb + verb construction.
    return bool(
        re.search(r"\b(?:я|ты|он|она|мы|вы|они)\s+$", text[: hits[0].start()])
    ) and all(t.POS == "VERB" for t in known)
