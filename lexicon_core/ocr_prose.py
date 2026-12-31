"""Reviewed reading suggestions for prose. Never used to prove a quotation."""

from functools import lru_cache
import re

# Explicit readings, not a global ё→е or ѣ→е substitution. Keep genuine
# historical inflections, names and ambiguous modern forms such as всё.
_REVIEWED = {
    "стройтельство": "строительство",
    "стройтельства": "строительства",
    "стройтельстве": "строительстве",
    "центр́": "це́нтр",
    "стать́я": "статья́",
    "стать́": "ста́ть",
    "ч́асто": "ча́сто",
    "поехать́": "пое́хать",
    "ёсли": "е́сли",
    "привёт": "приве́т",
    "мёсто": "ме́сто",
    "моёй": "мое́й",
    "своёй": "свое́й",
    "недёлю": "неде́лю",
    "дивёрсия": "диве́рсия",
    "намёрение": "наме́рение",
    "феде́ра́ции": "федера́ции",
    "тённис": "те́ннис",
    "кабинёт": "кабине́т",
    "дёлали": "де́лали",
    "крёсло": "кре́сло",
    "крёсла": "кре́сла",
    "поёхал": "пое́хал",
    "поёхала": "пое́хала",
    "поёхали": "пое́хали",
    "хотёл": "хоте́л",
    "архитёктор": "архите́ктор",
    "модельёр": "моделье́р",
    "бизнесмён": "бизнесме́н",
    "университете́т": "университе́т",
    "университете́те": "университе́те",
    "компю́тер": "компью́тер",
    "статы́ю": "статью́",
    "головя́": "голова́",
    "нельза́": "нельзя́",
    "де́ка́брь": "дека́брь",
    "прочи́та́ла": "прочита́ла",
    "ио́нь": "ию́нь",
    "ио́ль": "ию́ль",
    "французенка": "француженка",
    "рѣсский": "ру́сский",
}
# A single old Cyrillic letter can stand for very different accented vowels.
for ending in ("ю", "ешь", "ет", "ем", "ете", "ют", "й", "йте", "ть"):
    _REVIEWED["рабѣта" + ending] = "рабо́та" + ending

# Reviewed inflections only. Preserve the distinction between stressed and
# unstressed examples. OCR often doubles the stress on a spurious ё.
for _ending in ("", "а", "у", "ом", "е", "ов", "ам", "ами", "ах"):
    _REVIEWED["мультифильм" + _ending] = "мультфильм" + _ending
    _REVIEWED["мультифи́льм" + _ending] = "мультфи́льм" + _ending
    _REVIEWED["учёбник" + _ending] = "уче́бник" + _ending
_REVIEWED.update(
    {
        "учёбники": "уче́бники",
        "мультифильмы": "мультфильмы",
        "мультифи́льмы": "мультфи́льмы",
    }
)
_REVIEWED.update(
    {
        k.replace("ё", "ё́"): v
        for k, v in _REVIEWED.items()
        if "ё" in k and "ё́" not in k
    }
)

_LETTERS = r"а-яёѣіáéíóýú\u0300\u0301"
WRAP = re.compile(
    rf"(?<![\w‑\-́])([а-яёА-ЯЁ][{_LETTERS}]{{0,48}})"
    rf"(-(?:[ \t]*\r?\n[ \t]*|[ \t]+)|\u00ad(?:\r?\n[ \t]*)?)"
    rf"([{_LETTERS}]{{1,49}})(?![\w‑\-́])"
)
WORD = re.compile(r"(?<![\w‑\-́])[а-яёѣ́áéíó]{4,48}(?![\w‑\-́])", re.I)
# Bracketed pronunciation transcriptions, math, inline markup destinations,
# source media and code are not passages of ordinary Russian prose.
PROTECTED = re.compile(
    r"^ {0,3}(?:\x60{3}|~~~).*?^ {0,3}(?:\x60{3}|~~~)[^\n]*"
    r"|\x60[^\x60\n]*\x60|\$\$.*?\$\$|\$[^$\n]*\$|https?://\S+"
    r"|!\[[^\]\n]*\]\([^\n)]*\)|\]\([^\n)]*\)|\[[^\]\n]*\](?!\()|<[^>\n]*>",
    re.M | re.S,
)


def masked(text):
    return PROTECTED.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)


def bare(word):
    return word.lower().replace("́", "").replace("̀", "")


@lru_cache(maxsize=32768)
def known(word):
    from .russian_text import analyzer

    try:
        return analyzer().word_is_known(word, strict=True)
    except ImportError:
        return None


def join(left, separator, right):
    from .russian_text import corrected, ocr_options

    def fragment(part):
        if "ý" in part and len(options := ocr_options(part)) == 1:
            return options[0]
        return corrected(part)

    a, b = fragment(left), fragment(right)
    if a == "инте" and b == "рѣ́сные":
        return "интере́сные"
    if a == "Ан" and b == "то́н" and "\n" in separator:
        return "Анто́н"
    x, y = bare(a), bare(b)
    if not re.fullmatch("[а-яё]{4,48}", x + y) or len(x) < 2 or len(y) < 2:
        return
    if (a + b).count("́") > 1 or x in {
        "и",
        "но",
        "не",
        "да",
        "от",
        "на",
        "за",
        "из",
        "до",
        "со",
        "во",
    }:
        return
    solid, compound = known(x + y), known(x + "-" + y)
    if solid == compound:
        return
    if compound:
        # Explicitly hyphenated adverbs, never invent a new word boundary.
        if x == "по" and y.endswith(("ски", "цки", "ому", "ему")):
            return a + "-" + b
        return
    if x == "по" or (known(x) and known(y) and x + y not in {"футбол", "сериалы"}):
        return
    # A space can also indicate list punctuation, especially in exercises.
    if (
        separator.startswith("-")
        and "\n" not in separator
        and known(x)
        and x + y != "телевизору"
    ):
        return
    return a + b


_PHRASES = {
    "В и́ктор:": "Ви́ктор:",
    "журна-ли́ст": "журнали́ст",
    "препо-дава́тель": "преподава́тель",
    "Прослушите текст": "Прослушайте текст",
    "Мой друзья́ приéхали": "Мои друзья́ прие́хали",
    "Мой друзья́ прие́хали": "Мои друзья́ прие́хали",
    "мой ста́рые друзья́": "мои ста́рые друзья́",
    "мой стáрые друзья́": "мои ста́рые друзья́",
    "Мой друзья говорят": "Мои друзья говорят",
    "Мой друзья хорошо говорят": "Мои друзья хорошо говорят",
    "Мой друзья уже хорошо говорят": "Мои друзья уже хорошо говорят",
}
_PHRASE = re.compile(
    r"(?<![\w‑́-])(?:" + "|".join(map(re.escape, _PHRASES)) + r")(?![\w‑́-])"
)
_FUTURE = re.compile(
    r"(?<![\w‑-])(?:бѣду (?:дѣлать|учѣть|рѣшать)|бѣдетъ (?:говорѣть|рассказывать|показывать)|бѣдутъ (?:помогать|звонить|переводить))(?![\w‑-])"
)
_FUTURE_WORDS = {
    "бѣду": "бу́ду",
    "дѣлать": "де́лать",
    "учѣть": "учи́ть",
    "рѣшать": "реша́ть",
    "бѣдетъ": "бу́детъ",
    "говорѣть": "говори́ть",
    "бѣдутъ": "бу́дутъ",
}


def changes(text):
    """Yield exact non-overlapping spans, including the original separators."""
    if not re.search(
        r"[ёЁѣѢ́áéíó\u00ad]|[Сс]тройтел|французенка|Французенка|Прослушите|Мой друзья|[Мм]ультиф|-[ \t\r\n]",
        text,
    ):
        return
    from .russian_text import corrected

    visible = masked(text)
    covered = set()
    for m in _PHRASE.finditer(visible):
        if m[0] == text[m.start() : m.end()]:
            yield m, "reviewed_phrase", _PHRASES[m[0]]
    for m in _FUTURE.finditer(visible):
        if m[0] == text[m.start() : m.end()]:
            yield m, "reviewed_phrase", " ".join(
                _FUTURE_WORDS.get(w, w) for w in m[0].split()
            )
    for m in WRAP.finditer(visible):
        if m[0] != text[m.start() : m.end()]:
            continue
        replacement = join(*m.groups())
        if replacement:
            covered.update((m.start(1), m.start(3)))
            yield m, "line_wrap", replacement
    for m in WORD.finditer(visible):
        if m.start() in covered:
            continue
        word = m[0]
        value = _REVIEWED.get(corrected(word).lower())
        if value and word in (word.lower(), word.capitalize()):
            yield m, "reviewed_spelling", (
                value.capitalize() if word[0].isupper() else value
            )


def reviewed_words(text):
    """Narrow dictionary corrections. Never join fragments or rewrite exercises."""
    if not re.search(r"[ёЁ́]|[Мм]ультиф|[Сс]тройтел|[Фф]ранцузенка", text):
        return text
    parts = []
    start = 0
    for match in WORD.finditer(masked(text)):
        word = match[0]
        if "ѣ" in word.lower() or word not in (word.lower(), word.capitalize()):
            continue
        value = _REVIEWED.get(word.lower())
        if value:
            parts.extend(
                (
                    text[start : match.start()],
                    value.capitalize() if word[0].isupper() else value,
                )
            )
            start = match.end()
    return "".join(parts) + text[start:] if parts else text


def reading(text):
    parts = []
    start = 0
    for m, _, value in sorted(changes(text), key=lambda item: item[0].start()):
        parts.extend((text[start : m.start()], value))
        start = m.end()
    return "".join(parts) + text[start:] if parts else text
