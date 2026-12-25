"""Reassign existing citations only with an independently verified destination."""

from collections import defaultdict
import re

from lexicon_core import book_refs, lexical, word_usage as usage
from . import morphology_references as search, reference_material


def expression_owner(lemma, surface):
    """A pronoun substitution, or a finite verb of a different infinitive.

    Keep the other slots fixed. A reflexive passive, ambiguous analysis or
    speculative word order cannot decide which expression owns a quotation.
    """
    source = usage.expression_parts(lemma)
    tokens = usage.expression_parts(surface)
    if len(source) != len(tokens) or not all(usage.WORD.fullmatch(t) for t in tokens):
        return
    pronouns = {"его", "ее", "тебя", "вас", "меня", "вы", "ты"}
    candidate = []
    substitutions = 0
    for part, token in zip(source, tokens):
        if part == token:
            candidate.append(part)
            continue
        parsed = usage.readings(token)
        if (
            len(parsed) == 1
            and next(iter(parsed))[1] == "VERB"
            and (part, "VERB") in usage.readings(part)
        ):
            verb = next(iter(parsed))[0]
            if verb.endswith(("сь", "ся")) != part.endswith(("сь", "ся")):
                return
            candidate.append(verb)
            substitutions += verb != part
        elif part in pronouns and token in pronouns:
            substitutions += 1
            candidate.append(token)
        elif (
            len(parsed) == 1
            and next(iter(parsed))[1] == "VERB"
            and parsed == usage.readings(part)
        ):
            # Person/number agreement follows the new pronoun (ты думаешь).
            candidate.append(token)
        elif (
            any(tag == "NOUN" and base == part for base, tag in parsed)
            and len(parsed) == 1
        ):
            candidate.append(part)
        else:
            return
    if substitutions == 1:
        return " ".join(candidate)


def _span(page, surface):
    """Require one contiguous exact use, preserving stress and original offsets."""
    parts = usage.expression_parts(surface)
    reading = book_refs.citation_text(page)
    tokens = list(search.TOKEN.finditer(reading))
    keys = [usage.key(m[0]) for m in tokens]
    matches = []
    for i, m in enumerate(tokens):
        if keys[i : i + len(parts)] != parts:
            continue
        start, end = m.start(), tokens[i + len(parts) - 1].end()
        raw = page[start:end]
        if re.search(r"[\t\n]| {2,}", raw) or not search.PHRASE.fullmatch(
            reading[start:end]
        ):
            continue
        if book_refs.surface_tokens(raw) != book_refs.surface_tokens(surface):
            continue
        line = page[page.rfind("\n", 0, start) + 1 : start]
        if (
            line.rfind("«") > line.rfind("»")
            or line.count('"') % 2
            or page[:start].rstrip().endswith(("«", '"', "“", "„"))
            or reference_material.Material(page).at(start) == "drill"
        ):
            continue
        matches.append((start, raw))
    if len(matches) == 1:
        return matches[0]


class Destinations:
    def __init__(self, db, words, links):
        self.words = words
        self.links = links
        self.owners = defaultdict(list)
        for wid, w in words.items():
            self.owners[usage.key(w["lemma"])].append(wid)
        self.excluded = set(lexical.active(db)) | set(book_refs.name_kinds(db))
        self.reserved = {
            tuple(k)
            for k in db.execute("SELECT lexeme_id,page_id FROM _rx_book_attestations")
        }
        self.closed = {
            tuple(k)
            for k in db.execute(
                """
          SELECT lexeme_id,page_id FROM lexeme_book_prior WHERE blocks
          UNION SELECT lexeme_id,page_id FROM lexeme_book_checks WHERE decision!='present'
          UNION SELECT lexeme_id,page_id FROM book_reference_review WHERE status IN ('rejected','deferred')
          UNION SELECT lexeme_id,page_id FROM _rx_retired_expression_checks
          UNION SELECT lexeme_id,page_id FROM _rx_evidence WHERE decision IN ('human_remove','remove')"""
            )
        }

    def find(self, wid, data, page, reason):
        w = self.words[wid]
        pid, surface = data["page_id"], data["surface"]
        if wid in self.excluded:
            return
        if reason == "different_expression" and w["entry_type"] == "expression":
            owner = expression_owner(w["lemma"], surface)
            if not owner:
                return
            options = self.owners.get(owner, [])
        elif reason == "reference_grammar" and w["entry_type"] == "word":
            lemma = w["lemma"]
            if lemma in usage.QUANTITY | {"сколько"} and w["pos"] == "ADVB":
                pos = "NUMR"
            elif (
                lemma == "сколько"
                and w["pos"] == "NUMR"
                and re.search(
                    r"\bсколько\s+сто(?:ит|ят)\s+(?:этот|эта|это|эти)\b",
                    usage.key(page),
                )
            ):
                pos = "ADVB"
            else:
                return
            options = [i for i in self.owners[lemma] if self.words[i]["pos"] == pos]
        else:
            return
        if len(options) != 1 or options[0] in self.excluded:
            return
        target = options[0]
        dst = self.words[target]
        if (
            target == wid
            or dst["entry_type"] != w["entry_type"]
            or (target, pid) in self.closed
            or not usage.compatible(dst["lemma"], dst["pos"], surface)
            or usage.context_conflict(dst["lemma"], dst["pos"], page)
        ):
            return
        span = _span(page, surface)
        if not span:
            return
        start, raw = span
        key = (target, pid, surface)
        if key in self.links:
            return dict(target=target)
        if (target, pid) in self.reserved:
            return
        self.reserved.add((target, pid))
        return dict(
            target=target,
            proof=dict(
                lexeme_id=target,
                page_id=pid,
                book_id=data["book_id"],
                lemma=dst["lemma"],
                pos=dst["pos"],
                entry_type=dst["entry_type"],
                surface=surface,
                start=start,
                original=raw,
                method="expression" if reason == "different_expression" else "grammar",
            ),
        )
