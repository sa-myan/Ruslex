"""Identity constraints shared by book imports, saved verdicts and editor review."""

from functools import lru_cache
import re
import unicodedata

from .russian_text import analyzer, citation_text, ocr_stress

QUANTITY = {"мало", "много"}
QUANTIFIERS = QUANTITY | {"сколько"}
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


# Use dictionary parses only. A missing analysis (names, specialist terms,
# compounds) is not evidence against a spelling. Never walk a relation graph.
POS = {"INFN": "VERB", "GRND": "VERB", "ADJS": "ADJF", "PRON": "NPRO"}
WORD = re.compile(r"[а-яё]+(?:-[а-яё]+)*")
INFLECTED = {"NOUN", "VERB", "ADJF", "NPRO", "NUMR", "PREP"}


@lru_cache(maxsize=32768)
def readings(token):
    try:
        morph = analyzer()
    except ImportError:
        return frozenset()
    return frozenset(
        (p.normal_form.replace("ё", "е"), POS.get(p.tag.POS, p.tag.POS))
        for p in morph.parse(token)
        if p.is_known
    )


def key(value):
    return " ".join(spelling(value).replace("ё", "е").split())


def _different(base, pos, form):
    if base == form:
        return False
    if pos == "ADVB" or (pos == "NUMR" and base in QUANTITY):
        return True
    if not WORD.fullmatch(base) or not WORD.fullmatch(form):
        return False
    left, right = readings(base), readings(form)
    if not left or not right:
        return False
    if (
        (base, pos) in left
        and pos in INFLECTED
        and all(
            w == base and p in INFLECTED and p != pos and (base, p) in left
            for w, p in right
        )
    ):
        return True
    if left & right:
        return False
    if pos is None:
        return True
    # Do not treat productive participles or comparative degrees as disjoint
    # merely because their tag differs from the headword's tag.
    if any(w == base for w, _ in right):
        return False
    if pos in {"CONJ", "PRCL", "INTJ", "PRED"}:
        return (base, pos) in left and not (base == "давай" and form == "давайте")
    return pos in INFLECTED and (base, pos) in left


def _slot_matches(base, form):
    if base == form:
        return True
    left, right = readings(base), readings(form)
    return bool(left & right) or any(
        (verb, "VERB") in left and tag in {"PRTF", "PRTS"} for verb, tag in right
    )


def reversible_pair(parts):
    """One verbal head and one noun or the reflexive object себя."""
    return len(parts) == 2 and any(
        any(pos == "VERB" for _, pos in readings(head))
        and (obj == "себя" or any(pos == "NOUN" for _, pos in readings(obj)))
        for head, obj in (parts, parts[::-1])
    )


# Productive reflexives can also have unrelated meanings. Permit a passive
# only for reviewed verb/object pairs with an agreeing nominative subject.
PASSIVE_HEADS = {"принимать решение": "приниматься", "принимать меры": "приниматься"}


def passive_pair(lemma, tokens):
    head = PASSIVE_HEADS.get(lemma)
    if not head or len(tokens) != 2:
        return False
    subject = lemma.split()[1]
    for verb, noun in (tokens, tokens[::-1]):
        if readings(verb) != {(head, "VERB")} or not (
            readings(subject) & readings(noun)
        ):
            continue
        verbs = [
            t
            for t in _known_tags(verb)
            if t.POS == "VERB"
            and t.mood == "indc"
            and (t.person == "3per" or t.tense == "past")
        ]
        if any(
            n.POS == "NOUN"
            and n.case == "nomn"
            and n.animacy == "inan"
            and v.number == n.number
            and (not v.gender or v.gender == n.gender)
            for v in verbs
            for n in _known_tags(noun)
        ):
            return True
    return False


def expression_parts(text):
    return key(citation_text(text)).strip(" .?!,;:«»").split()


def conflict(lemma, pos, surface):
    """A veto, never proof of membership. Preserve unknown and ambiguous forms."""
    base, form = key(lemma), key(surface)
    if base == form:
        return None
    parts, tokens = base.split(), form.split()
    if len(parts) > 1:
        tokens = expression_parts(surface)
        if base == "и так далее" and re.fullmatch(r"и\s+т\.\s*д\.?[!?]?", form):
            return None
        if len(tokens) < len(parts):
            return "partial_expression"
        if len(parts) == len(tokens) and any(
            not _slot_matches(a, b) and _different(a, None, b)
            for a, b in zip(parts, tokens)
        ):
            if passive_pair(base, tokens):
                return None
            if reversible_pair(parts) and all(
                _slot_matches(a, b) for a, b in zip(parts, reversed(tokens))
            ):
                return None
            return "different_expression"
        return None
    pos = POS.get(pos, pos)
    if len(tokens) > 1:
        if pos == "ADVB" or all(_different(base, pos, t) for t in tokens):
            return "different_word"
        return None
    if _different(base, pos, form):
        return "different_word"
    return None


def compatible(lemma, pos, surface):
    return conflict(lemma, pos, surface) is None


def comparative_component(lemma, pos, surface, expression, position):
    """An expression can explain a comparative without attesting its positive."""
    if (lemma, pos, position) != ("хорошо", "ADVB", 1) or key(surface) != "лучше":
        return False
    # Only the two reviewed comparisons. Elsewhere лучше can be a particle
    # or compare adjectives. Do not broaden compatible() for page citations.
    return key(expression).replace(",", "") in {
        "лучше поздно чем никогда",
        "лучше один раз увидеть чем сто раз услышать",
    }


def component_lemma(lemma, pos, surface, *, expression="", position=None):
    """An independent literal adverb can replace a spurious degree expansion."""
    if compatible(lemma, pos, surface) or comparative_component(
        lemma, pos, surface, expression, position
    ):
        return lemma
    token = spelling(surface)
    if pos == "ADVB" and (
        COMPARATIVES.get(lemma) == token or readings(token) == {(key(token), "ADVB")}
    ):
        return token
    return None


def sibling_evidence(lemma, pos, alternatives, text):
    """Flag e.g. пекут under печь NOUN when печь VERB exists. Literal or
    ambiguous tokens and missing parses never prove which sense is intended."""
    if not alternatives or not WORD.fullmatch(key(lemma)):
        return False
    base = key(lemma)
    target = POS.get(pos, pos)
    other = {POS.get(p, p) for p in alternatives} - {target}
    if not other or (base, target) not in readings(base):
        return False
    exclusive = False
    for token in WORD.findall(key(text)):
        parsed = readings(token)
        if token == base or (base, target) in parsed:
            return False
        if parsed and all(w == base and p in other for w, p in parsed):
            exclusive = True
    return exclusive


def quantity_pattern(lemma, patterns):
    if lemma not in QUANTITY and lemma != "сколько":
        return False
    return any(
        re.match(rf"^{lemma}\s+(?:кого/чего|чего/кого|чего|кого)\s*\?", spelling(p))
        for p in patterns
    )


def quantity_decomposition(lemma, quote):
    """Explicit textbook analysis, e.g. многоступенчатое = много + ступеней.

    The word on the left is never the witness. Require exactly one free
    quantifier on the right and an unambiguous plural genitive noun.
    """
    if (
        lemma not in QUANTITY
        or not isinstance(quote, str)
        or "=" not in quote
        or "+" not in quote
    ):
        return False
    text = spelling(quote).replace("*", "")
    if len(re.findall(rf"(?<![\w-]){lemma}(?![\w-])", text)) != 1:
        return False
    match = re.search(
        rf"(?m)^[ \t|]*(?:(?:\d+[.)]|[-•])[ \t]*)?{lemma}[а-яё]{{3,}}"
        rf"(?:[ \t]+\([а-яё -]+\))?[ \t]*=[ \t]*{lemma}[ \t]*\+[ \t]*"
        r"([а-яё]+)[ \t|.,;!]*\r?$",
        text,
    )
    return bool(match and _plural_count(" " + match[1]))


@lru_cache(maxsize=4096)
def _known_tags(token):
    try:
        return tuple(p.tag for p in analyzer().parse(token) if p.is_known)
    except ImportError:
        return ()


_AMOUNT = re.compile(r"[ \t]+([а-яё]+)[ \t]+([а-яё]+)(?![\w-])")
_PRICE = re.compile(
    r"[ \t]+(?:(?:он|она|оно|они|это)[ \t]+)?(?:стоит|стоят|стоил[аои]?)(?![\w-])"
)
_TIME_UNITS = {"лет", "часов", "минут", "дней", "недель", "месяцев", "секунд"}


def quantity_role(lemma, before, after, *, mass=False):
    """Classify one use, given stress-free text on either side of the token."""
    if lemma == "сколько":
        # Number practice tables, not "Сколько стоит?" price lists.
        table = re.match(
            r"[ \t]*\?[ \t]*(?:\r?\n[ \t]*)?\|[ \t]*\d+[ \t]+[–—-][ \t]+([а-яё]+)"
            r"[ \t]*\|[ \t]*\d+[ \t]+[–—-][ \t]+([а-яё]+)\b",
            after,
        )
        if table and all(
            any(t.POS == "NUMR" for t in _known_tags(word)) for word in table.groups()
        ):
            return "NUMR"
        price = _PRICE.match(after)
        if price:
            # Сколько стоит билет? vs Сколько стоит книг на полке?
            if len(price[0].split()) == 2:
                return "ADVB"
            rest = after[price.end() :]
            following = re.match(r"[ \t]+([а-яё]+)(?![\w-])", rest)
            if not following:
                return
            tags = _known_tags(following[1])
            if any(t.POS == "ADJF" and t.case == "nomn" for t in tags):
                phrase = _AMOUNT.match(rest)
                if not phrase:
                    return
                tags = _known_tags(phrase[2])
            if any(t.POS == "NOUN" and t.case == "nomn" for t in tags) and not any(
                t.case == "gent" for t in tags
            ):
                return "ADVB"
            return
        after = re.sub(r"^[ \t]+(?:здесь|там)(?=[ \t])", "", after)
    elif lemma not in QUANTITY:
        return
    elif re.match(r"[ \t]*[.!?]", after):
        # Fronted genitive with a parenthetical, e.g. Работы, как всегда, много.
        # Do not extend this to free word order with a governing verb.
        topic = re.search(
            r"(?:^|[.!?\n—])[ \t]*([а-яё]+),[ \t]+как[ \t]+всегда,[ \t]+$", before
        )
        if topic:
            tags = _known_tags(topic[1])
            if (
                tags
                and all(t.POS == "NOUN" for t in tags)
                and any(t.case == "gent" for t in tags)
            ):
                return "NUMR"
    first = re.match(r"[ \t]+([а-яё]+)(?![\w-])", after)
    if not first:
        return
    tags = _known_tags(first[1])
    if not tags:
        return
    if (
        lemma in QUANTITY
        and all(t.POS == "VERB" for t in tags)
        and re.search(r"\b(?:я|ты|он|она|мы|вы|они)[ \t]+$", before)
    ):
        return "ADVB"
    # Genitive and accusative often coincide for animate count nouns
    # (людей, гостей). The position after a quantifier selects the genitive.
    noun = first[1]
    modifiers = []
    if all(t.POS == "ADJF" for t in tags):
        phrase = _AMOUNT.match(after)
        if not phrase:
            return
        modifiers = [t for t in tags if t.case == "gent"]
        if not modifiers:
            return
        noun = phrase[2]
        tags = _known_tags(noun)
    if lemma == "сколько" and noun in _TIME_UNITS | {"времени"}:
        return
    if not modifiers and any(t.POS != "NOUN" for t in tags):
        return
    for tag in tags:
        if tag.POS != "NOUN" or tag.case != "gent":
            continue
        if modifiers and not any(
            m.number == tag.number and (tag.number == "plur" or m.gender == tag.gender)
            for m in modifiers
        ):
            continue
        if lemma == "сколько" and tag.number != "plur" and not mass:
            # Ambiguous singulars need independent evidence in the example.
            continue
        return "NUMR"


def quantity_reading(lemma, quote, *, mass=False):
    """Every occurrence in the selected passage must support the same reading."""
    if lemma not in QUANTIFIERS or not isinstance(quote, str) or not quote:
        return
    # Stress explicitly distinguishes стои́т (stands) from сто́ит (costs).
    if lemma == "сколько" and re.search(r"\bстои́т\b", ocr_stress(quote), re.I):
        return
    text = spelling(quote)
    roles = set()
    for hit in re.finditer(rf"(?<![\w-]){lemma}(?![\w-])", text):
        role = quantity_role(lemma, text[: hit.start()], text[hit.end() :], mass=mass)
        if not role:
            return "NUMR" if quantity_decomposition(lemma, quote) else None
        roles.add(role)
    if len(roles) == 1:
        return roles.pop()


def quantity_conflict(lemma, pos, quote, *, english=""):
    if lemma not in QUANTIFIERS or pos not in {"ADVB", "NUMR"}:
        return False
    mass = bool(
        lemma == "сколько" and re.search(r"\b(?:how|so) much\b", english or "", re.I)
    )
    reading = quantity_reading(lemma, quote, mass=mass)
    return reading is not None and reading != pos


def _plural_count(after):
    """A number of countable things, excluding idiomatic questions of time."""
    noun = re.match(r"[ \t]+([а-яё]+)(?![\w-])", after)
    if not noun or noun[1] in _TIME_UNITS:
        return False
    tags = _known_tags(noun[1])
    return bool(tags) and all(
        t.POS == "NOUN" and t.number == "plur" and t.case == "gent" for t in tags
    )


def _reply_particle(lemma, text):
    """A standalone acceptance followed by a first-person commitment."""
    if lemma != "хорошо" or not isinstance(text, str):
        return False
    passage = spelling(text)
    return len(re.findall(r"(?<![\w-])хорошо(?![\w-])", passage)) == 1 and bool(
        re.search(
            r"(?:^|[\n.!?:])[ \t]*[—–-][ \t]*хорошо(?:[,.!])[ \t]+(?:я[ \t]+)?(?:жду|буду|приду|согласен|согласна)\b",
            passage,
        )
    )


def _linking_particle(lemma, text):
    """Nominal identification: Плёс — это мой родной город."""
    if lemma != "это" or not isinstance(text, str):
        return False
    passage = spelling(text)
    if len(re.findall(r"(?<![\w-])это(?![\w-])", passage)) != 1:
        return False
    pair = re.search(
        r"\b([а-яё]+)[ \t]+[–—][ \t]+это[ \t]+"
        r"([а-яё]+)[ \t]+(?:([а-яё]+)[ \t]+)?([а-яё]+)[.!?]",
        passage,
    )
    if not pair or not any(
        t.POS == "NOUN" and t.case == "nomn" for t in _known_tags(pair[1])
    ):
        return False
    if not any(base in {"мой", "твой", "наш", "ваш"} for base, _ in readings(pair[2])):
        return False

    def agreement(word, pos):
        return {
            (t.number, t.gender)
            for t in _known_tags(word)
            if t.POS == pos and t.case == "nomn"
        }

    heads = agreement(pair[2], "ADJF") & agreement(pair[4], "NOUN")
    if pair[3]:
        heads &= agreement(pair[3], "ADJF")
    return bool(heads)


def repeated_instruction(text):
    """Repeated textbook task with an unambiguous imperative and ещё раз."""
    if not isinstance(text, str):
        return False
    passage = spelling(text)
    if len(re.findall(r"(?<![\w-])ещ[её](?![\w-])", passage)) != 1:
        return False
    return bool(re.search(
        r"(?<![\w-])(?:прочитайте|прослушайте|послушайте|прочитай|прослушай|послушай|повторите|повтори)"
        r"(?:[ \t]+(?:этот|эту|это|текст|историю|рассказ|диалог|задание|диалоги)){0,2}"
        r"[ \t]+ещ[её][ \t]+раз(?![\w-])",
        passage,
    ))


def context_conflict(lemma, pos, quote, *, page=None, english=""):
    """Mixed passages cannot disqualify an independently supported reading."""
    if pos == "PRCL" and lemma in ("ещё", "еще") and (
        repeated_instruction(quote) or repeated_instruction(page)
    ):
        return True
    if pos == "NPRO" and (
        _linking_particle(lemma, quote) or _linking_particle(lemma, page)
    ):
        return True
    if pos == "ADVB" and (
        _reply_particle(lemma, quote) or _reply_particle(lemma, page)
    ):
        return True
    if quantity_conflict(lemma, pos, quote, english=english):
        return True
    # Short quotes can omit a governing word or a textbook equation.
    if page and quantity_conflict(lemma, pos, page):
        return True
    if not quote or not isinstance(quote, str):
        return False
    base = key(lemma)
    if base != "нет" and pos != "PRED":
        return False
    text = spelling(quote)
    hits = list(re.finditer(rf"(?<![\w-]){re.escape(base)}(?![\w-])", text))
    if len(hits) != 1:
        return False
    before, after = text[: hits[0].start()], text[hits[0].end() :]
    if base == "нет" and pos == "PRED":
        return bool(
            re.search(r"(?:^|[?!:.\n])\s*(?:-\s+)?[—–-][ \t]*$", before)
            and re.match(r"[,!.?]", after)
        )
    if pos == "PRED" and re.search(r"\b(?:я|ты|он|она|мы|вы|они)\s+$", before):
        following = re.match(r"[ \t]+([а-яё]+)(?![\w-])", after)
        if following:
            try:
                known = [p for p in analyzer().parse(following[1]) if p.is_known]
            except ImportError:
                return False
            return bool(known and all(p.tag.POS == "VERB" for p in known))
    return False
