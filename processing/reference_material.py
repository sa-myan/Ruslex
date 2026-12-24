"""Recognize textbook structures. Classification alone never confirms membership."""

from bisect import bisect_right
import re

from lexicon_core import reference_review

# Require the entire row. A slash alone (e.g. alternatives in ordinary prose)
# is insufficient. Only consider aspect pairs with two infinitives and a gloss.
_INFINITIVE = r"[а-яё-]+(?:ть|ти|чь)(?:ся|сь)?"
_GRAMMAR = r"(?:[ \t]+(?:I{1,2}|\((?:НСВ|СВ|[кчо][а-яё? ,/]+\?)\)))*"
_PAIR = re.compile(
    rf"({_INFINITIVE}){_GRAMMAR}\s*/\s*({_INFINITIVE}){_GRAMMAR}"
    r"(?:\s*[–—]\s*|\s+)(?:\(([a-zA-Z][a-zA-Z '\-]+)\)|([a-zA-Z][a-zA-Z '\-]+))"
)
_QUESTION = re.compile(
    r"\((?:кого|кому|кем|ком|чего|что|чему|чем|о ком|о чём)\?(?:[, /]+(?:кого|что|кем|чем|кому)\?)*\)"
)
_ALPHA = re.compile(r"(?:^|\|)\s*([а-яё])\1\s*\([^)]{1,10}\)", re.I)
_CASE = re.compile(
    r"^(?:[ирдвтп]\s*\.?\s*п\.?|(?:именительн|родительн|дательн|винительн|творительн|предложн)ый(?: падеж)?)(?=[\s|:–—-])"
)
_PERSON = re.compile(r"^(я|ты|он|она|оно|мы|вы|они)(?=[\s|/])")
_LETTER = re.compile(r"([а-яё])\1\s*\[[^\]]{1,8}\]")
_SYLLABLE = re.compile(r"[а-яё]{1,3}(?:\s*(?:[-–—]\s*|\s+)[а-яё]{1,3}){1,}")


def clean_line(line):
    return " ".join(line.replace("*", "").strip().strip("|").split())


def verb_gloss(line):
    """Parse a bilingual aspect row, preserving the raw line elsewhere."""
    line = clean_line(line)
    if "|" in line:
        if not re.fullmatch(r"[^|]+\s*\|\s*[A-Za-z][^|]+", line):
            return None
        line = line.replace("|", " ")
    # Reject unrecognized parenthesized Cyrillic annotations.
    if any(
        not _QUESTION.fullmatch(label) and label not in ("(НСВ)", "(СВ)")
        for label in re.findall(r"\([^)]*[А-Яа-яЁё][^)]*\)", line)
    ):
        return None
    match = _PAIR.fullmatch(line)
    if match and match[1] != match[2]:
        return (match[1], match[2]), (match[3] or match[4]).strip()
    return None


def drill(line):
    """Suppress clear letter names and repeated syllable patterns, not whole pages."""
    if len(_ALPHA.findall(line)) >= 2 or _LETTER.fullmatch(line):
        return True
    if not _SYLLABLE.fullmatch(line):
        return False
    tokens = re.findall("[а-яё]+", line)
    if not re.search(r"[-–—]", line):
        return False
    if len(tokens) == 2:
        return len(tokens[0]) == 2 and tokens[0] == tokens[1][::-1]
    if len(tokens) == 3:
        first, middle, last = tokens
        return (first == last and len(middle) == 1 and middle in first) or (
            len(first) == len(middle) == 2
            and first[-1] == middle[-1]
            and last == first[0] + middle
        )
    return tokens[0] == tokens[1] and tokens[2] == tokens[0][::-1]


class Material:
    """Line classifications at original OCR offsets, shared by every entry on a page."""

    def __init__(self, text):
        self.starts = [0]
        self.kinds = {}
        labels = []
        lines = text.splitlines(keepends=True)
        for n, raw in enumerate(lines):
            self.starts.append(self.starts[-1] + len(raw))
            line = clean_line(reference_review.normalize(raw))
            if not line:
                continue
            if drill(line):
                self.kinds[n] = "drill"
            elif verb_gloss(clean_line(raw)):
                self.kinds[n] = "bilingual verb pair"
            elif _CASE.match(line):
                labels.append((n, "declension", _CASE.match(line)[0][0]))
            elif _PERSON.match(line):
                labels.append((n, "conjugation", _PERSON.match(line)[1]))
            elif re.search(r"\((?:нсв|св)\)", line):
                self.kinds[n] = "grammatical heading"
        # Avoid treating isolated sentences beginning with a pronoun as tables.
        for i, (n, kind, label) in enumerate(labels):
            for j, other, next_label in labels[i + 1 : i + 4]:
                if j - n > 3:
                    break
                if kind != other or label == next_label:
                    continue
                if kind == "conjugation" and not (
                    any("|" in lines[k] for k in (n, j))
                    or any(
                        self.kinds.get(k) == "grammatical heading"
                        for k in range(max(0, n - 8), n)
                    )
                    or any(
                        re.search(r"спряжение|инфинитив", lines[k], re.I)
                        for k in range(max(0, n - 6), n)
                    )
                ):
                    continue
                self.kinds[n] = self.kinds[j] = kind

    def at(self, offset):
        return self.kinds.get(bisect_right(self.starts, offset) - 1)


def non_drill_tokens(markdown):
    from lexicon_core.book_refs import surface_tokens

    tokens = []
    for line in markdown.splitlines():
        if drill(clean_line(reference_review.normalize(line))):
            tokens.append(None)  # Prevent a match across a removed line.
        else:
            tokens.extend(surface_tokens(line))
    return tokens
