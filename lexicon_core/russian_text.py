"""Conservative corrections for OCR and pasted Russian. Never transliterate prose."""

from functools import lru_cache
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


@lru_cache(maxsize=1)
def analyzer():
    """One lazy Russian dictionary per process, shared by reading and search."""
    import pymorphy3

    return pymorphy3.MorphAnalyzer(lang="ru")


# These substitutions need lexical evidence. Never apply them to dictionary
# records or manual edits, which use corrected() and checked().
_OCR_EXTRA = re.compile(r"ikt|i|d|ò|ú")
_OCR_FORMS = {
    "ikt": ("икт",),
    "i": ("и",),
    "d": ("д",),
    "ò": ("о̀",),
    "ú": ("и́", "у́"),
}


@lru_cache(maxsize=2048)
def ocr_options(token):
    """Whole known forms only. Retain ambiguity even between forms of one lemma."""
    if not 3 <= len(token) <= 64 or len(CYR.findall(token)) < 2:
        return ()
    extra = _OCR_EXTRA.search(token)
    if not extra or _OCR_EXTRA.search(token, extra.end()):
        return ()
    # Other Latin letters must be recognized stressed vowels. In particular
    # do not guess a sequence by chaining several independent OCR repairs.
    rest = token[: extra.start()] + token[extra.end() :]
    if any(c not in ACCENTED for c in LATIN.findall(rest)):
        return ()
    try:
        morph = analyzer()
    except ImportError:
        return ()
    found = []
    for spelling in _OCR_FORMS[extra[0]]:
        candidate = _fix(token[: extra.start()] + spelling + token[extra.end() :], True)
        bare = candidate.replace("\u0300", "").replace("\u0301", "")
        if (
            len(bare) == len(token)
            and re.fullmatch("[а-яА-ЯёЁ]+", bare)
            and morph.word_is_known(bare.lower(), strict=True)
        ):
            found.append(candidate)
    return tuple(found)


def ocr_spellings(text):
    """Additional dictionary-backed display substitutions for visible OCR text."""
    if not LATIN.search(text):
        return {}
    return {
        token: choices[0]
        for token in set(mixed_tokens(text))
        if len(choices := ocr_options(token)) == 1
    }


def ocr_reading(text, *, preserve_stress=True):
    """Leave technical codes, unknown words and competing forms untouched."""
    value = corrected(text, preserve_stress=preserve_stress)
    if not LATIN.search(value) or not CYR.search(value) or not _OCR_EXTRA.search(value):
        return value

    def substitute(match):
        token = match[0]
        if not CYR.search(token) or not LATIN.search(token):
            return token
        options = ocr_options(token)
        if len(options) != 1:
            return token
        return (
            options[0]
            if preserve_stress
            else options[0].replace("\u0300", "").replace("\u0301", "")
        )

    return TOKEN.sub(substitute, value)


def ocr_stress(text):
    """Length-preserving version for offsets into the original OCR."""
    return ocr_reading(text, preserve_stress=False)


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
