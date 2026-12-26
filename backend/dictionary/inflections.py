"""Read-only access to optionally installed morphological paradigms.

Actual OCR attestations remain in lexeme_pages; generated forms are not
misrepresented as textbook occurrences or as stress-verified readings.
"""
from __future__ import annotations

from functools import lru_cache
import re

from django.db import connections
from lexicon_core.russian_text import analyzer
from lexicon_core.word_usage import compatible
from .search_rank import folded

from .query_helpers import LEXICON, legacy_rows


def installed() -> bool:
    with connections[LEXICON].cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lexeme_forms'"
        )
        return cursor.fetchone() is not None


def _stress_installed() -> bool:
    with connections[LEXICON].cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lexeme_form_stress'"
        )
        return cursor.fetchone() is not None


def for_entry(word_id: int) -> list[dict]:
    if not installed():
        return []
    stress = _stress_installed()
    column = "s.stressed" if stress else "NULL AS stressed"
    join = "LEFT JOIN lexeme_form_stress s ON s.form_id=f.id" if stress else ""
    rows = legacy_rows(
        f"""SELECT f.form,f.grammemes,f.source,{column},l.lemma,l.pos
           FROM lexeme_forms f JOIN lexemes l ON l.id=f.lexeme_id
           {join}
           WHERE f.lexeme_id=%s
             AND f.lemma_at_generation=l.lemma AND f.pos_at_generation=l.pos
           ORDER BY f.form_key,f.form,f.grammemes""",
        [word_id],
    )
    return [
        {k: row[k] for k in ("form", "grammemes", "source", "stressed")}
        for row in rows if compatible(row["lemma"], row["pos"], row["form"])
    ]


def ids_matching(form_key: str, permitted: set[int]) -> set[int]:
    if not form_key or not permitted or not installed():
        return set()
    # No hidden entries: IDs come from the caller's already filtered queryset.
    candidates = legacy_rows(
        """SELECT DISTINCT f.lexeme_id, f.form, l.lemma, l.pos FROM lexeme_forms f
           JOIN lexemes l ON l.id=f.lexeme_id
           WHERE f.form_key IN (%s,%s)
             AND f.lemma_at_generation=l.lemma AND f.pos_at_generation=l.pos""",
        # Historical form_key strips the breve from й. Keep using the index,
        # then verify the real spelling so даваи cannot match давай.
        [form_key, form_key.replace("й", "и")],
    )
    return {
        row["lexeme_id"]
        for row in candidates
        if row["lexeme_id"] in permitted and folded(row["form"]) == form_key
        and compatible(row["lemma"], row["pos"], row["form"])
    }


@lru_cache(maxsize=512)
def geographical_lemmas(surface: str) -> frozenset[str]:
    if len(surface) > 80 or not re.fullmatch(r"[а-яё]+(?:[-‑][а-яё]+)*", surface):
        return frozenset()
    return frozenset(folded(p.normal_form) for p in analyzer().parse(surface.replace("‑", "-"))
                     if p.is_known and "Geox" in p.tag.grammemes)


@lru_cache(maxsize=2048)
def known_lemmas(surface: str) -> frozenset[tuple[str, str]]:
    """One step from a known inflection to its lemma. No guesses or relations."""
    if len(surface) > 80 or not re.fullmatch(r"[а-яё]+(?:[-‑][а-яё]+)*", surface):
        return frozenset()
    matches = set()
    for parse in analyzer().parse(surface.replace("‑", "-")):
        if not parse.is_known or parse.tag.grammemes & {
            "Name",
            "Surn",
            "Patr",
            "Geox",
            "Orgn",
        }:
            continue
        pos = parse.tag.POS
        if pos in {"INFN", "VERB", "GRND"}:
            canonical = ("VERB", "INFN")
        elif pos in {"ADJF", "ADJS", "COMP"}:
            canonical = ("ADJF",)
        elif pos == "NPRO":
            canonical = ("NPRO", "PRON")
        elif pos in {"NOUN", "NUMR"}:
            canonical = (pos,)
        else:
            continue
        matches.update(
            (folded(parse.normal_form), tag)
            for tag in canonical if compatible(parse.normal_form, tag, surface)
        )
    return frozenset(matches)
