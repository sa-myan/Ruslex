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


# Reviewed collocations. A Latin ú alone cannot distinguish и from у.
# Match the entire phrase, never a page ID or every copy of the same token.
_CONTEXT = (
    (r"[Оо]лимп(?:í|и́?)йские úгры", {"úгры": "и́гры"}),
    (r"ключú от к(?:ó|о́?)мнаты", {"ключú": "ключи́"}),
    (
        r"поздравлúтельные откр(?:ý|ы́?)тки",
        {"поздравлúтельные": "поздрави́тельные", "открýтки": "откры́тки"},
    ),
)
_CONTEXT_RULES = tuple(
    (re.compile(rf"(?<![\w\u0300\u0301‑-]){pattern}(?![\w\u0300\u0301‑-])"), words)
    for pattern, words in _CONTEXT
)


def context_readings(text):
    """Index each correction by its original offset and retain its full context."""
    if "ú" not in text:
        return {}
    return {
        token.start(): (phrase[0], words[token[0]])
        for rule, words in _CONTEXT_RULES
        for phrase in rule.finditer(text)
        for token in TOKEN.finditer(text, phrase.start(), phrase.end())
        if token[0] in words
    }


def _context_token(token, reading, preserve_stress):
    # Keep offsets into verbatim OCR. In поздравлúтельные the extra л
    # occupies the space needed for the combining accent in the reading.
    if preserve_stress or len(reading) == len(token):
        return reading
    return reading.replace("\u0301", "")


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
    """Return whole phrases for local readings and single words for unique forms."""
    if not LATIN.search(text):
        return {}
    spellings = {
        token: choices[0]
        for token in set(mixed_tokens(text))
        if len(choices := ocr_options(token)) == 1
    }
    for phrase in {phrase for phrase, _ in context_readings(text).values()}:
        spellings[phrase] = ocr_reading(phrase)
    return spellings


def ocr_reading(text, *, preserve_stress=True):
    """Leave technical codes, unknown words and competing forms untouched."""
    contexts = context_readings(text)
    if contexts:
        text = TOKEN.sub(
            lambda m: (
                _context_token(m[0], contexts[m.start()][1], preserve_stress)
                if m.start() in contexts
                else m[0]
            ),
            text,
        )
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


# Textbook pronunciation groups and inline superscript footnote indices.
# Keep offsets into the unmodified OCR, including the repeated consonant
# notation in e.g. вас_{з}зовут. Ordinary digits and identifiers stay intact.
_MARKUP = re.compile(
    r"(?<=[а-яёáéíóý\u0300\u0301])(?:[⁰¹²³⁴⁵⁶⁷⁸⁹]+(?!\w)|_\{([а-яё])\}(?=\1))",
    re.I,
)
_STRESS_GROUP = re.compile(
    r"(?<!\w)[а-яёáéíóý\u0300\u0301]+(?:_[а-яёáéíóý\u0300\u0301]+)+(?!\w)", re.I
)


@lru_cache(maxsize=2048)
def _possessive_group(raw):
    """Recognize textbook groups like мой_друг and моя_подруга.

    A bare underscore also occurs in identifiers. Require a Russian
    possessive or чей plus a noun agreeing in gender, case and number.
    """
    parts = raw.split("_")
    if parts[0].casefold() in {"это", "вот"}:
        parts = parts[1:]
    if not 2 <= len(parts) <= 4 or any(part.isupper() for part in parts):
        return False
    try:
        morph = analyzer()
    except ImportError:
        return False
    # An appositive place may follow the noun (наша_столица_Москва).
    # Require the entire construction, including nominative agreement.
    place = (
        len(parts) >= 3
        and parts[-1].istitle()
        and any(
            p.is_known
            and "Geox" in p.tag
            and p.tag.case == "nomn"
            and p.tag.number == "sing"
            and p.tag.POS == "NOUN"
            for p in morph.parse(parts[-1])
        )
    )
    if place:
        parts = parts[:-1]
    heads = [
        p.tag
        for p in morph.parse(parts[0])
        if p.is_known
        and p.tag.POS == "ADJF"
        and (not place or (p.tag.case == "nomn" and p.tag.number == "sing"))
        and p.normal_form in {"мой", "твой", "наш", "ваш", "свой", "чей"}
    ]
    for i, part in enumerate(parts[1:], 1):
        if not heads:
            return False
        pos = "NOUN" if i == len(parts) - 1 else "ADJF"
        tags = [p.tag for p in morph.parse(part) if p.is_known and p.tag.POS == pos]
        heads = [
            h
            for h in heads
            if any(
                h.case == t.case
                and h.number == t.number
                and (h.number == "plur" or h.gender == t.gender)
                for t in tags
            )
        ]
    return bool(heads)


def _read_group(match):
    raw = match[0]
    if any(c in ACCENTED or c in "\u0300\u0301" for c in raw):
        return raw.replace("_", " ")
    # Avoid recognizing an isolated part of a URL, path or identifier.
    text = match.string
    if (match.start() and text[match.start() - 1] in "/\\@#`-") or re.match(
        r"(?:[/\\`-]|\.\w)", text[match.end() :]
    ):
        return raw
    return raw.replace("_", " ") if _possessive_group(raw) else raw


def pronunciation_groups(text):
    if "_" not in text:
        return text
    return _STRESS_GROUP.sub(_read_group, text)


def textbook_groups(text):
    text = pronunciation_groups(text)
    # Pre-reform съ with an instrumental pronoun. Keep character offsets
    # and leave internal hard signs, identifiers and acronyms intact.
    if "ъ" in text:
        text = re.sub(
            r"(?<![\w‑-])([Сс])ъ(?=[ \t]+(?:тобой|тобою|нами|вами|ним|ней|нею|ними|собой|собою)(?![\w‑-]))",
            r"\1 ",
            text,
        )
    return text


def citation_text(text):
    # Footnotes must be separated before OCR repair, otherwise the mixed
    # token словáрь¹ cannot be recognized. Ignore unstressed identifiers.
    text = _MARKUP.sub(lambda m: " " * len(m[0]), text)
    return ocr_stress(textbook_groups(text))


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
