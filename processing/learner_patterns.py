"""Grammar patterns for generated learner material, scoped to one sense."""

import re

GUIDANCE = """Give one reusable pattern per distinct construction within a sense.
Use [] when a pattern would teach nothing. Prefer the shortest clear form.
For a multi-part frame use + between slots and parentheses for an optional
participant. For example, (кому) + можно + инфинитив covers both Можно войти?
and Мне можно войти? Explain the optional dative in plain English once.
Do not teach ordinary tense formation in the entry. Keep forms with a
distinct idiomatic or modal meaning separate when supported.
Before returning, remove variants differing only in tense, person, ordinary
word order, case-label wording or omission of an optional participant.
Keep required arguments required. Preserve changes of case, preposition,
complement type or meaning that a learner must distinguish. A noun or quantity
and an infinitive can require different patterns even within one sense.
Use only constructions supported by the supplied material. Examples here
illustrate notation only and provide no evidence for the entry.
"""

# Optional dative is safe for these impersonal predicates with an infinitive.
# Do not apply this rule to arbitrary verbs or to standalone nominal frames.
_PREDICATES = {"надо", "нужно", "можно", "нельзя", "необходимо"}


def usage(lemma, text):
    """Remove a standalone copula reminder only. Preserve examples and idioms."""
    head = lemma.casefold().replace("\u0301", "")
    if head not in _PREDICATES:
        return text
    kept = []
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        plain = sentence.casefold().replace("\u0301", "").strip(". ")
        if re.fullmatch(
            rf"(?:the |its )?(?:past|future)(?:[- ]tense)?(?: form| construction)? is "
            rf"(?:{head} (?:было|будет)|(?:было|будет) {head})",
            plain,
        ):
            continue
        kept.append(sentence)
    return " ".join(kept)


_DATIVE = r"кому\??(?:\s*\((?:дат\.?|дательный(?: падеж)?)\))?"
_ACTION = re.compile(
    rf"(?:(?P<person>{_DATIVE}|\({_DATIVE}\)) )?"
    r"(?P<head>[а-яё]+)(?: (?:было|будет))? (?:инфинитив|инф\.?)"
)
_OPTIONAL = re.compile(r"\((кому|чему|кого|чего|кем|чем|что|где|куда|откуда|когда)\)")


def _redundant_forms(pattern):
    """Only an explicit optional slot licenses dropping either expanded variant."""
    slots = pattern.split(" + ")
    if len(slots) < 2:
        return
    for i, slot in enumerate(slots):
        match = _OPTIONAL.fullmatch(slot)
        if match:
            yield " + ".join(slots[:i] + slots[i + 1 :])
            yield " + ".join([*slots[:i], match[1], *slots[i + 1 :]])


def compact(lemma, patterns):
    """Keep source order. Collapse only equivalent notation and known frames."""
    head = lemma.casefold().replace("\u0301", "")
    unique = {}
    for pattern in patterns:
        pattern = " ".join(pattern.split())
        key = re.sub(r"\s*\+\s*", " + ", pattern)
        if head in _PREDICATES:
            plain = key.casefold().replace("\u0301", "").replace(" + ", " ")
            frame = _ACTION.fullmatch(plain)
            if frame and frame["head"] == head:
                # A later explicit dative enriches the earlier abbreviated form.
                action = head + " + инфинитив"
                unique.setdefault(action, action)
                if frame["person"]:
                    unique[action] = "(кому) + " + action
                continue
        # Adding spaces around + must not invalidate a previously valid batch.
        unique.setdefault(key, key if len(key) <= 160 else pattern)
    redundant = {form for p in unique.values() for form in _redundant_forms(p)}
    return [p for p in unique.values() if p not in redundant]
