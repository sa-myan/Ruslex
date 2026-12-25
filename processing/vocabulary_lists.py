"""An opt-in, meaning-only second look at textbook sorting exercises."""

import re
from collections import Counter

from lexicon_core import reference_review

# A whole explanation about presentation alone. Never match part of a longer
# explanation that might question the identity, POS, or intended meaning.
LIST_ONLY = re.compile(
    r"(?:(?:the |this )?(?:plural |singular |matching |inflected |target )?"
    r"(?:word|form|noun|term|match|item)|it) "
    r"(?:(?:appears|occurs|is (?:found|given|listed)) only|is only)"
    r"(?: (?:as )?(?:an? )?(?:isolated |bare )?(?:item|word|entry))? "
    r"in (?:a |an |the )?(?:mixed )?(?:vocabulary |sorting |classification |word )"
    r"(?:exercise|list)\.?",
    re.I,
)

GUIDANCE = """This is a category sorting exercise. A prior example rejection remains
in force. Recover at most one meaning, only when nearby category labels or
related items clearly support it. Copy the contiguous list fragment containing
the target and at least two informative neighbours. If context permits different
senses, abstain. Never infer membership from the list. Use membership uncertain.
"""


def _list_row(raw, surface):
    # Require the target in the list itself, not in nearby exercise instructions.
    parts = [word.strip() for word in re.split("[,;]", reference_review.normalize(raw))]
    return any(
        here == surface and re.search("[а-яё]", left) and re.search("[а-яё]", right)
        for left, here, right in zip(parts, parts[1:], parts[2:])
    )


def classify(word, surface, origin, history, morph, competing):
    """Classify excluded pages for diagnostics, not for automatic acceptance."""
    if any(
        not h["model"]
        or h["model"].lower().startswith(("manual", "human"))
        or h["decision"] == "reserved"
        for h in history
    ):
        return "editor_or_unknown_source"
    if any(h["decision"] != "remove" for h in history):
        return "other_prior_decision"
    reasons = [" ".join(h["reason"].split()) for h in history]
    if any(
        re.search(r"\b(?:name|title|surname)\b", reason, re.I) for reason in reasons
    ):
        return "name_or_title"
    if any(reference_review.LEXICAL_REJECTION.search(r.lower()) for r in reasons):
        return "identity_or_usage_objection"
    if not reasons or not all(LIST_ONLY.fullmatch(r) for r in reasons):
        return "other_removal"
    if (
        word["pos"] != "NOUN"
        or word["entry_type"] != "word"
        or origin not in ("headword", "saved form", "pymorphy")
        or any(reference_review.normalize(h["surface"]) != surface for h in history)
        or competing.get(surface, set()) - {word["id"]}
    ):
        return "list_identity_unresolved"
    parses = [p for p in morph.parse(surface) if p.is_known]
    if not parses or any(
        p.normal_form != word["lemma"]
        or p.tag.POS != "NOUN"
        or p.tag.grammemes & {"Name", "Surn", "Patr", "Geox", "Orgn", "Abbr"}
        for p in parses
    ):
        return "list_identity_unresolved"
    return "list_candidate"


def valid_excerpt(raw, surface):
    return any(_list_row(line, surface) for line in raw.splitlines())


def compact(report, exclusions, selected):
    """One line per proposed sense. Never include full OCR windows."""
    rows = report.pop("entries")
    reasons = Counter()
    suggestions = []
    skipped = []
    lists = []
    for row in rows:
        wid = row["entry_id"]
        identity = f'{wid} {row["lemma"]} ({row["pos"]})'
        if row["state"] == "protected":
            labels = exclusions.get(wid, set())
            if "list_candidate" in labels:
                reason = "list_candidate"
                lists.append(identity)
            elif len(labels) == 1:
                reason = next(iter(labels))
            else:
                reason = "multiple_reasons" if labels else "unusable_quote"
            reasons[reason] += 1
        if row["state"] == "abstained":
            skipped.append(identity)
        if row.get("senses"):
            for s in row["senses"]:
                disposition = (
                    "already linked" if s["membership"] == "already_linked"
                    else "with reference" if s["membership"] == "present" else "meaning only"
                )
                quote = " ".join(s["quote"].split())
                suggestions.append(
                    f'{identity} · {s["meaning"]} · book {s["book_id"]} p. {s["printed_page"]} · {disposition} · {quote}'
                )
        elif selected:
            explanation = (
                reason
                if row["state"] == "protected"
                else row.get("reason", row["state"])
            )
            suggestions.append(f"{identity} · {explanation}")
    return {
        **report,
        "protected_entries_by_reason": dict(reasons),
        "list_candidates": lists,
        "abstained_entries": skipped,
        "summary": suggestions,
    }
