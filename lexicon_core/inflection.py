"""Shared morphology for ordinary lexemes on import and spelling repair."""

import re
import unicodedata

WORD = re.compile(r"^[А-Яа-яЁё]+(?:-[А-Яа-яЁё]+)*$")
ALLOWED_POS = {
    "NOUN": {"NOUN"},
    "VERB": {"INFN", "VERB"},
    "ADJF": {"ADJF", "ADJS"},
    "NPRO": {"NPRO"},
    "NUMR": {"NUMR"},
    "PRTF": {"PRTF", "PRTS"},
    "PRTS": {"PRTS"},
    "ADJS": {"ADJS"},
}


def fold(value: str) -> str:
    decomposed = unicodedata.normalize("NFD", value)
    return (
        "".join(char for char in decomposed if unicodedata.category(char) != "Mn")
        .casefold()
        .replace("ё", "е")
    )


def simple_forms(lemma, pos, morph):
    options = []
    for parse in morph.parse(lemma):
        if parse.tag.POS not in ALLOWED_POS[pos]:
            continue
        if fold(parse.normal_form) != fold(lemma):
            continue
        forms = set()
        for item in parse.lexeme:
            form = unicodedata.normalize("NFC", str(item.word))
            if not WORD.fullmatch(form):
                continue
            grammemes = ",".join(sorted(str(g) for g in item.tag.grammemes))
            forms.add((form, grammemes))
        if forms:
            options.append(frozenset(forms))
    if not options:
        return [], "no_matching_analysis"
    unique = set(options)
    if len(unique) > 1:
        return [], "multiple_paradigms"
    forms = sorted(next(iter(unique)), key=lambda row: (fold(row[0]), row[0], row[1]))
    if len({form for form, _ in forms}) < 2:
        return [], "invariable"
    return forms, ""
