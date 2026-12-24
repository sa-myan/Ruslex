"""Conservative corrections for OCR and pasted Russian. Never transliterate prose."""

import re
import unicodedata

TOKEN = re.compile(r"[\w\u0300\u0301\u0308\u0306]+")
CYR = re.compile("[а-яА-ЯёЁ]")
LATIN = re.compile(r"[A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f\u1e00-\u1eff]")
ACCENTED = dict(zip("ÁÉÍÓÝáéíóý", "АЕИОУаеиоу"))
BASE = str.maketrans("AEIOYaeioy", "АЕИОУаеиоу")
LOOKALIKE = str.maketrans("ABCEHKMOPTXaceopxy", "АВСЕНКМОРТХасеорху")


def _fix(raw, preserve_stress):
    # An isolated Latin word, variable, acronym or technical identifier is not Russian.
    if not CYR.search(raw) or not LATIN.search(raw):
        return raw
    # A textbook can join separately stressed words with a single underscore.
    # Require Cyrillic in every part and stress in the source. Avoid identifiers,
    # Markdown delimiters and Latin-only pieces. Preserve offsets in OCR scans.
    if "_" in raw:
        parts = raw.split("_")
        if not any(c in ACCENTED or c == "\u0301" for c in raw) or not all(
            CYR.search(part) for part in parts
        ):
            return raw
        fixed_parts = [_fix(part, preserve_stress) for part in parts]
        if all(
            re.fullmatch(r"[А-Яа-яЁёѢѣ\u0300\u0301\u0308\u0306]+", part)
            for part in fixed_parts
        ):
            return " ".join(fixed_parts)
        return raw
    # Explicit short preposition. Keep the two-Cyrillic-letter minimum
    # for arbitrary substitutions, especially symbols and technical codes.
    if raw in ("вo", "Вo"):
        return raw[0] + "о"
    fixed = re.sub(
        "[ÁÉÍÓÝáéíóý]",
        lambda m: ACCENTED[m[0]] + ("\u0301" if preserve_stress else ""),
        raw,
    )
    fixed = re.sub(r"[AEIOYaeioy](?=\u0301)", lambda m: m[0].translate(BASE), fixed)
    # Require substantial Cyrillic context for a single unaccented lookalike.
    if len(CYR.findall(raw)) >= 2 and len(LATIN.findall(fixed)) == 1:
        fixed = fixed.translate(LOOKALIKE)
    if re.fullmatch(r"[А-Яа-яЁёѢѣ\u0300\u0301\u0308\u0306]+", fixed):
        return fixed
    return raw


def corrected(text, *, preserve_stress=True):
    if not LATIN.search(text) or not CYR.search(text):
        return text
    return TOKEN.sub(lambda m: _fix(m[0], preserve_stress), text)


def ocr_stress(text):
    """Length-preserving version for offsets into the original OCR."""
    return corrected(text, preserve_stress=False)


def mixed_tokens(text):
    return [s for s in TOKEN.findall(text) if CYR.search(s) and LATIN.search(s)]


def checked(text, *, lexical=False):
    value = corrected(text)
    if (lexical and LATIN.search(value)) or mixed_tokens(value):
        raise ValueError("Check the Latin letters in the Russian spelling")
    return value


def plain(text):
    return (
        unicodedata.normalize("NFC", corrected(text))
        .replace("\u0301", "")
        .replace("\u0300", "")
    )
