"""Conservative corrections for OCR and pasted Russian. Never transliterate prose."""

from functools import lru_cache
import re
import unicodedata

from . import ocr_prose

TOKEN = re.compile(r"[\w\u0300\u0301\u0308\u0306]+")
CYR = re.compile("[а-яА-ЯёЁ]")
LATIN = re.compile(r"[A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f\u1e00-\u1eff]")
# і is Cyrillic, but is not a letter in the modern Russian alphabet.
# Also flag nearby alphabet variants in Russian tokens without guessing them.
FOREIGN = re.compile(LATIN.pattern + r"|[іІїЇєЄґҐўЎΙιӀӏⅠⅰ]")
ACCENTED = dict(zip("ÁÉÍÓáéíó", "АЕИОаеио"))
BASE = str.maketrans("AEIOaeio", "АЕИОаеио")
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
        "[ÁÉÍÓáéíó]",
        lambda m: ACCENTED[m[0]] + ("\u0301" if preserve_stress else ""),
        raw,
    )
    fixed = re.sub(r"[AEIOaeio](?=\u0301)", lambda m: m[0].translate(BASE), fixed)
    # Require substantial Cyrillic context for a single unaccented lookalike.
    if (
        len(CYR.findall(raw)) >= 2
        and len(LATIN.findall(fixed)) == 1
        and not re.search("[yY](?=\u0301)", fixed)
    ):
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


# These substitutions require lexical evidence. Only the vowel subset below
# is considered for modern dictionary fields. Broader guesses are OCR-only.
_OCR_EXTRA = re.compile(r"ikt|[iIіІdòúýÝ]|[yY](?=\u0301)")
# A printed acute over a Latin y was used for BOTH ы and у in the OCR.
# Only a unique known whole form is usable. Keep ambiguous readings explicit.
_RUSSIAN_VOWELS = re.compile(r"[іІiIýÝ]|[yY](?=\u0301)")
_OCR_FORMS = {
    "ikt": ("икт",),
    "i": ("и", "ы"),
    "I": ("И", "Ы"),
    "і": ("и", "ы"),
    "І": ("И", "Ы"),
    "ý": ("у́", "ы́"),
    "Ý": ("У́", "Ы́"),
    "y": ("у", "ы"),
    "Y": ("У", "Ы"),
    "d": ("д",),
    "ò": ("о̀",),
    "ú": ("и́", "у́"),
}


# Reviewed collocations. A Latin vowel can have multiple Russian readings.
# Match the entire phrase, never a page ID or every copy of the same token.
_CONTEXT = (
    (r"зн(?:á|а́?)(?:ет|ть) Москвý", {"Москвý": "Москву́"}),
    (r"при(?:é|е́?)хал[аи]? в Москвý", {"Москвý": "Москву́"}),
    (r"муз(?:é|е́?)е Москвý", {"Москвý": "Москвы́"}),
    (r"берег(?:ý|у́?) Москвý[-‑]рек(?:í|и́?)", {"Москвý": "Москвы́"}),
    (
        r"[Вв] (?:[0-9]{3,4}|как(?:ó|о́?)м|э́?том|пр(?:ó|о́?)шлом) годý",
        {"годý": "году́"},
    ),
    # A mechanical ó → о́ can leave an entirely Cyrillic but wrong reading.
    (r"лóбишь б(?:ó|о́?)льше всег(?:ó|о́?)", {"лóбишь": "лю́бишь"}),
    (r"[Вв] óтот муз(?:é|е́?)й", {"óтот": "э́тот"}),
    (r"[Вв] óтом годý", {"óтом": "э́том", "годý": "году́"}),
    (r"[Вв] прошлóм годý", {"прошлóм": "про́шлом", "годý": "году́"}),
    (r"(?:настоя́?щую|[Ээ]́?ту|свою́?) звездý", {"звездý": "звезду́"}),
    (r"комý[-‑]нибудь звездý", {"комý": "кому́", "звездý": "звезду́"}),
    (r"[Кк]омý и где пост(?:á|а́?)вили", {"Комý": "Кому́", "комý": "кому́"}),
    (r"р(?:ý|у́?)чка, часý, очк(?:í|и́?)", {"часý": "часы́"}),
    (r"[Кк]ак(?:í|и́?)е часý", {"часý": "часы́"}),
    (r"часý с кук(?:ý|у́?)шкой", {"часý": "часы́"}),
    (r"твоем(?:ý|у́?) отцý", {"отцý": "отцу́"}),
    (r"[Вв] аэропортý", {"аэропортý": "аэропорту́"}),
    (r"кат(?:á|а́?)ться на лýжах", {"лýжах": "лы́жах"}),
    (r"[Мм](?:ó|о́?)йте рýки", {"рýки": "ру́ки"}),
    (r"освобод(?:í|и́?)ть странý", {"странý": "страну́"}),
    (r"мнѣ нýженъ", {"нýженъ": "ну́женъ"}),
    (r"соврем(?:é|е́?)нном искýстве", {"искýстве": "иску́сстве"}),
    # In the aspect drill the prefix по is printed separately in two cells.
    (
        r"слýшать по слýшать\s*\|\s*слýшал\s*\|\s*по слýшал",
        {"слýшать": "слу́шать", "слýшал": "слу́шал"},
    ),
    (r"слýшала л[еѣ]́?кцию", {"слýшала": "слу́шала"}),
    (r"[Вв] лесý", {"лесý": "лесу́"}),
    (r"[Яя] идý", {"идý": "иду́"}),
    (r"бýла д(?:ó|о́?)ма", {"бýла": "была́"}),
    (r"бýла в(?:\s+|_)к(?:ó|о́?)мнате", {"бýла": "была́"}),
    (r"рýсско[-‑]кит(?:á|а́?)йский", {"рýсско": "ру́сско"}),
    (r"[Рр](?:ý|ы́?)ба или мýсо", {"мýсо": "мя́со"}),
    (r"сал(?:á|а́?)т сыр мýсо", {"мýсо": "мя́со"}),
    (
        r"послýшали м(?:ý|у́?)зыку(?:\? [—–-] Да, послýшала)?",
        {"послýшали": "послу́шали", "послýшала": "послу́шала"},
    ),
    (r"[Мм]енíо", {"Менíо": "Меню́", "менíо": "меню́"}),
    (r"[Оо]лимп(?:í|и́?)йские úгры", {"úгры": "и́гры"}),
    (r"ключú от к(?:ó|о́?)мнаты", {"ключú": "ключи́"}),
    (
        r"поздравлúтельные откр(?:ý|ы́?)тки",
        {"поздравлúтельные": "поздрави́тельные", "открýтки": "откры́тки"},
    ),
)


def _phrase(pattern):
    # Match OCR line wraps and lists without collapsing source offsets.
    pattern = pattern.replace(" ", r"\s+")
    return re.compile(rf"(?<![\w\u0300\u0301‑-]){pattern}(?![\w\u0300\u0301‑-])")


_CONTEXT_RULES = tuple((_phrase(pattern), words) for pattern, words in _CONTEXT)
_DRILL = _phrase(r"(?:ýни [-–] унь|ýри [-–] урь)")
_GAP = _phrase(r"вýста(?:\.{3}|…)ка")
_OLD_SPELLING = re.compile(r"[ѣѢ]|[а-яё]ъ\b")


def exercise_token_starts(text):
    """Exclude both parts of these drills and blanks from vocabulary intake."""
    if "ý" not in text:
        return set()
    return {
        token.start()
        for rule in (_DRILL, _GAP)
        for phrase in rule.finditer(text)
        for token in TOKEN.finditer(text, phrase.start(), phrase.end())
    }


def preserved_reason(match):
    """Explain mixed spellings left verbatim after all reading checks."""
    token, text, start = match[0], match.string, match.start()
    if token in {"ýни", "ýри"} and _DRILL.match(text, start):
        return "pronunciation_drill"
    if token == "вýста" and _GAP.match(text, start):
        return "exercise_gap"
    if re.search("[іІ]", token) and (
        _OLD_SPELLING.search(token)
        or (
            token.endswith("ніе")
            and _OLD_SPELLING.search(text, max(0, start - 150), match.end() + 150)
        )
    ):
        return "historical_spelling"
    return None


def context_readings(text):
    """Index each correction by its original offset and retain its full context."""
    if not any(key in text for key in ("ú", "ý", "енíо", "лóбишь", "óтот")):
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
    bare = reading.replace("\u0301", "")
    # A supplied missing letter (искýстве) belongs to the suggested reading.
    # It cannot be part of a length-preserving witness in the original page.
    return bare if len(bare) == len(token) else token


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
    if any(c not in ACCENTED for c in FOREIGN.findall(rest)):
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
            len(bare) == len(token.replace("\u0300", "").replace("\u0301", ""))
            and re.fullmatch("[а-яА-ЯёЁ]+", bare)
            and morph.word_is_known(bare.lower(), strict=True)
        ):
            found.append(candidate)
    return tuple(found)


@lru_cache(maxsize=2048)
def alternative_i(token):
    """In OCR í usually represents и. Require a unique counterexample for ы."""
    if not re.fullmatch("[а-яА-ЯёЁ]*[íÍ][а-яА-ЯёЁ]*", token) or len(token) < 4:
        return None
    regular = token.lower().replace("í", "и")
    alternative = token.lower().replace("í", "ы")
    try:
        morph = analyzer()
    except ImportError:
        return None
    if morph.word_is_known(alternative, strict=True) and not morph.word_is_known(
        regular, strict=True
    ):
        return token.replace("í", "ы́").replace("Í", "Ы́")
    return None


def ocr_spellings(text):
    """Return whole phrases for local readings and single words for unique forms."""
    prose = {m[0]: reading for m, _, reading in ocr_prose.changes(text)}
    if not FOREIGN.search(text):
        return prose
    contexts = context_readings(text)
    spellings = {
        token: choices[0]
        for token in {
            m[0]
            for m in TOKEN.finditer(text)
            if m.start() not in contexts and CYR.search(m[0]) and FOREIGN.search(m[0])
        }
        if len(choices := ocr_options(token)) == 1
    }
    for token in set(mixed_tokens(text)):
        if alternative := alternative_i(token):
            spellings[token] = alternative
    for phrase in {phrase for phrase, _ in contexts.values()}:
        spellings[phrase] = ocr_reading(phrase)
    return {**spellings, **prose}


def ocr_reading(text, *, preserve_stress=True):
    """Leave technical codes, unknown words and competing forms untouched."""
    # Never silently promote a prose suggestion to a literal citation.
    if preserve_stress:
        text = ocr_prose.reading(text)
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
    if "í" in text or "Í" in text:

        def substitute_i(match):
            alternative = alternative_i(match[0])
            if not alternative:
                return match[0]
            return alternative if preserve_stress else alternative.replace("\u0301", "")

        text = TOKEN.sub(substitute_i, text)
    value = corrected(text, preserve_stress=preserve_stress)
    if (
        not FOREIGN.search(value)
        or not CYR.search(value)
        or not _OCR_EXTRA.search(value)
    ):
        return value

    def substitute(match):
        token = match[0]
        if not CYR.search(token) or not FOREIGN.search(token):
            return token
        options = ocr_options(token)
        if len(options) != 1:
            return token
        return (
            options[0]
            if preserve_stress
            else (
                options[0]
                if len(options[0]) == len(token)
                else options[0].replace("\u0300", "").replace("\u0301", "")
            )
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
    return [s for s in TOKEN.findall(text) if CYR.search(s) and FOREIGN.search(s)]


def dictionary_reading(text):
    """Restrict stored corrections to Russian words with one supported reading.

    Unlike OCR, never correct arbitrary consonant sequences or ambiguous ú,
    and never interpret an unaccented i as ы without editorial evidence.
    """
    # Never write a known counterexample as a mechanically converted и.
    if "í" in text or "Í" in text:
        text = TOKEN.sub(lambda m: alternative_i(m[0]) or m[0], text)
    value = corrected(text)
    if not _RUSSIAN_VOWELS.search(value) or not CYR.search(value):
        return value

    def fix(match):
        token = match[0]
        vowel = _RUSSIAN_VOWELS.search(token)
        if not vowel or not CYR.search(token) or token.isupper():
            return token
        options = ocr_options(token)
        if len(options) != 1:
            return token
        if vowel[0] in "iIіІ" and options[0][vowel.start()].lower() != "и":
            return token
        return options[0]

    return TOKEN.sub(fix, value)


def checked(text, *, lexical=False):
    value = dictionary_reading(text)
    if (lexical and FOREIGN.search(value)) or mixed_tokens(value):
        raise ValueError("Check the non-Russian letters in the Russian spelling")
    return value


def generated(text):
    """Normalize generated learning material without editing manual input or proof."""
    return ocr_prose.reviewed_words(checked(text))


def plain(text):
    return (
        unicodedata.normalize("NFC", dictionary_reading(text))
        .replace("\u0301", "")
        .replace("\u0300", "")
    )
