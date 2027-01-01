"""Reassign existing citations only with an independently verified destination."""

from collections import defaultdict
import json
import re

from lexicon_core import book_refs, lexical, reference_review, word_usage as usage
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


def _usable_position(page, start):
    line = page[page.rfind("\n", 0, start) + 1 : start]
    return not (
        line.rfind("«") > line.rfind("»")
        or line.count('"') % 2
        or page[:start].rstrip().endswith(("«", '"', "“", "„"))
        or reference_material.Material(page).at(start) == "drill"
    )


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
        if not _usable_position(page, start):
            continue
        matches.append((start, raw))
    if len(matches) == 1:
        return matches[0]


def _quotation_bounds(page, quote):
    if page.count(quote) != 1:
        return
    offset = page.index(quote)
    normalized = book_refs.citation_text(page)
    # A cut after работ in работал would manufacture a genitive plural.
    for edge in (offset, offset + len(quote)):
        if 0 < edge < len(page) and re.fullmatch(
            r"[\w‑-]{2}", normalized[edge - 1 : edge + 1]
        ):
            return
    return offset, offset + len(quote)


def _expression_span(page, surface, context):
    """Disambiguate a repeated phrase by a single verbatim source passage."""
    try:
        quote = book_refs.exact_proof(page, surface, context)
    except ValueError:
        return
    bounds = _quotation_bounds(page, quote)
    if not bounds:
        return
    span = _span(quote, surface)
    if span:
        start = bounds[0] + span[0]
        if _usable_position(page, start):
            return start, span[1]


def _quantity_span(page, surface, context, lemma, pos):
    """Verify the actual excerpt when a page contains several uses."""
    if usage.spelling(surface) != lemma:
        return
    try:
        quote = book_refs.exact_proof(page, surface, context)
    except ValueError:
        return
    bounds = _quotation_bounds(page, quote)
    if not bounds or usage.quantity_reading(lemma, quote) != pos:
        return
    span = None
    for token in search.TOKEN.finditer(book_refs.citation_text(page)):
        if usage.spelling(token[0]) != lemma:
            continue
        start, end = token.span()
        # Include the token itself while normalizing to preserve adjacent spaces.
        before = usage.spelling(page[:end])[: -len(lemma)]
        after = usage.spelling(page[start:])[len(lemma) :]
        role = usage.quantity_role(lemma, before, after)
        if role and role != pos:
            # A second occurrence may independently support the current owner.
            return
        if bounds[0] <= start and end <= bounds[1]:
            if role != pos or not _usable_position(page, start):
                return
            span = span or (start, page[start:end])
    return span


def quoted_inflection(page, context, lemma, pos, parse):
    """Recover the form in the stored quotation, never a nearby sentence."""
    if not context or len(context) > 1000 or page.count(context) != 1:
        return
    reading = book_refs.citation_text(context)
    exact = []
    for match in search.TOKEN.finditer(reading):
        form = usage.spelling(match[0])
        if parse(form) == {(lemma, pos, "ordinary")}:
            exact.append(form)
    if len(exact) != 1:
        return
    form = exact[0]
    # Reject clipped words, drill material and nearby names/titles. The
    # entire original quotation must be independently verifiable.
    if _expression_span(page, form, context):
        return form


def paradigm_excerpt(page, surface, context, lemma, parse):
    """Keep an attested past-tense key when the example quotes its imperative.

    Require a single past paradigm directly followed by that same imperative.
    Never use an arbitrary neighbouring occurrence or reconstruct OCR text.
    """
    span = _span(page, surface)
    if not span:
        return
    start, raw = span
    end = start + len(raw)
    match = re.match(
        r"\([ \t]*-ла,[ \t]*-ли\)[ \t|]*(?:\r?\n[ \t|]*)?"
        r"([а-яё\u0300\u0301]+)\(те\)!",
        book_refs.citation_text(page)[end:end + 90],
        re.I,
    )
    if not match:
        return
    other = usage.spelling(match[1])
    if not other or other != quoted_inflection(page, context, lemma, "VERB", parse):
        return
    if not any(t.POS == "VERB" and t.tense == "past" and t.gender == "masc"
               for t in usage._known_tags(usage.spelling(raw))):
        return
    if not any(t.POS == "VERB" and t.mood == "impr" for t in usage._known_tags(other)):
        return
    try:
        return book_refs.exact_proof(page, surface, page[start:end + match.end()])
    except ValueError:
        return


def extend_excerpt(page, surface, context):
    """Extend a verbatim fragment to the adjacent token in the same sentence.

    Only restore a missing edge. Never choose a different sentence from a
    page just because the surface occurs there.
    """
    if len(book_refs.surface_tokens(context)) < 3 or page.count(context) != 1:
        return
    found = _span(page, surface)
    if not found:
        return
    start, raw = found
    end = start + len(raw)
    left = page.index(context)
    right = left + len(context)
    if right <= start and context.rstrip().endswith((".", "?", "!", "…", "»")):
        return
    gap = page[right:start] if right <= start else page[end:left]
    if not re.fullmatch(r"[ \t,–—-]{0,6}", gap):
        return
    extended = page[min(left, start) : max(end, right)]
    if extended == context or "\n" in extended or "|" in extended:
        return
    try:
        return book_refs.exact_proof(page, surface, extended)
    except ValueError:
        return


class Destinations:
    def __init__(self, db, words, links, aliases=()):
        self.words = words
        self.links = links
        self.owners = defaultdict(list)
        for wid, w in words.items():
            if wid in aliases:
                continue
            self.owners[usage.key(w["lemma"])].append(wid)
        self.excluded = (
            set(aliases) | set(lexical.active(db)) | set(book_refs.name_kinds(db))
        )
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

    def independent_expression(self, db, wid, data, page, context):
        """Allow retirement when a different verb or pronoun has no entry.

        Keep the same book membership, backed by a literal citation to the
        requested expression on another page. Never create the missing lemma.
        """
        word = self.words[wid]
        lemma = word["lemma"]
        if wid in self.excluded or word["entry_type"] != "expression":
            return
        owner = expression_owner(lemma, data["surface"])
        if not owner or owner in self.owners or not context:
            return
        if not _expression_span(page, data["surface"], context):
            return
        # Use only published membership (including recovered attestations),
        # never a raw import or a stale checkpoint. Require the exact phrase
        # independently on the other page, with no competing occurrence.
        for pid, surface, markdown in db.execute(
            """SELECT p.id,e.surface,p.markdown
            FROM lexeme_book_occurrences e JOIN pages p ON p.id=e.page_id
            WHERE e.lexeme_id=? AND p.book_id=? AND p.id!=? ORDER BY p.id""",
            (wid, data["book_id"], data["page_id"]),
        ):
            if (wid, pid) in self.closed:
                continue
            if book_refs.surface_tokens(lemma) == book_refs.surface_tokens(
                surface
            ) and _span(markdown, lemma):
                return dict(supported_page=pid, other_expression=owner)

    def find(self, wid, data, page, reason, *, repeated_quote=None):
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
            pos = usage.quantity_reading(lemma, repeated_quote or page)
            if (
                lemma in {"хорошо", "это"}
                and not repeated_quote
                and usage.context_conflict(lemma, w["pos"], page)
            ):
                pos = "PRCL"
            elif not pos or w["pos"] not in {"ADVB", "NUMR"} or pos == w["pos"]:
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
        if repeated_quote is not None and reason == "different_expression":
            span = _expression_span(page, surface, repeated_quote)
        elif repeated_quote is not None:
            span = _quantity_span(
                page, surface, repeated_quote, dst["lemma"], dst["pos"]
            )
        else:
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


def recheck_quantity(db, move, key, destinations, occupied):
    """Read the actual saved passage. Never relabel a verdict with a new revision."""
    wid, pid, surface = key
    item, meta, prior, _ = reference_review.source(
        db, dict(lexeme_id=wid, page_id=pid, surface=surface)
    )
    word = item["word"]
    lemma = word["lemma"]
    page = item["page"]
    if (
        usage.spelling(surface) != lemma
        or reference_review.conflicts(prior)
        or (wid, pid) in occupied
        or wid in destinations.excluded
    ):
        return
    # Restrict the query to this exact active set of senses and this OCR.
    rows = db.execute(
        """SELECT proof,model FROM lexeme_book_checks c
        WHERE lexeme_id=? AND page_id=? AND surface=? AND decision='present'
        AND lemma=? AND pos='ADVB' AND entry_type='word' AND meanings=? AND page_text=?
        AND NOT EXISTS (SELECT 1 FROM lexeme_book_checks a WHERE a.lexeme_id=c.lexeme_id
            AND a.page_id=c.page_id AND a.surface=c.surface AND a.revision=c.revision
            AND a.decision!='present')""",
        (*key, lemma, book_refs.meanings_key(item["meanings"]), page),
    )
    quotes = set()
    for quote, model in rows:
        if not model or model.lower().startswith(("human", "manual", "editor")):
            return
        try:
            quotes.add(book_refs.exact_proof(page, surface, quote))
        except ValueError:
            return
    if len(quotes) != 1:
        return
    # Detect decisions for a previous version with the same final senses
    # before touching any examples or invalidating the current verdict.
    updated = dict(
        item, meanings=[s for s in item["meanings"] if s["id"] != move["sense_id"]]
    )
    revision = book_refs.revision(updated)
    if (
        any(r["fingerprint"] == revision for r in prior)
        or db.execute(
            """SELECT 1 FROM book_reference_review
        WHERE lexeme_id=? AND page_id=? AND surface=? AND snapshot=?
        AND status NOT IN ('pending','deferred')""",
            (*key, reference_review.snapshot(updated, meta, prior)),
        ).fetchone()
    ):
        return
    quote = quotes.pop()
    result = dict(entry_id=wid, page_id=pid, surface=surface, excerpt=quote)
    # Require a unique occurrence in the saved quote, not merely the same
    # spelling somewhere on the page. Repeated uses elsewhere can differ.
    span = _span(quote, surface)
    reading = None
    if span and page.count(quote) == 1:
        offset = page.index(quote)
        start = offset + span[0]
        normalized = book_refs.citation_text(page)
        match = search.TOKEN.match(normalized, start)
        if not match or match.end() != start + len(span[1]):
            return
        if not _quotation_bounds(page, quote):
            return dict(result, result="review")
        if _usable_position(page, start):
            if usage.quantity_conflict(lemma, "NUMR", quote):
                reading = wid
            elif usage.quantity_conflict(lemma, "ADVB", quote):
                # Require an unambiguous count noun as well as the saved
                # membership verdict. A loose genitive reading alone is a veto.
                after = re.split(
                    rf"(?<![\w-]){lemma}(?![\w-])", usage.spelling(quote), maxsplit=1
                )[1]
                if usage._plural_count(after) or usage.quantity_decomposition(
                    lemma, quote
                ):
                    reading = move["target"]
    if not reading:
        return dict(result, result="review")
    if (reading, pid) in destinations.closed or reading in destinations.excluded:
        return
    if reading != wid and (reading, pid, surface) in destinations.links:
        return dict(result, result="numeral_already_linked")
    if (reading, pid) in occupied:
        return
    dst = destinations.words[reading]
    proof = dict(
        lexeme_id=reading,
        page_id=pid,
        book_id=meta["book_id"],
        lemma=lemma,
        entry_type=dst["entry_type"],
        pos=dst["pos"],
        surface=surface,
        start=start,
        original=span[1],
        method="grammar",
    )
    return dict(result, result="adverb" if reading == wid else "numeral", proof=proof)


QUANTITY_REVIEW = "Quantity meaning moved to the numeral. Does this passage independently show the adverb?"


def pending_decompositions(db, destinations, protected):
    """Recheck untouched cards from a previous quantity consolidation."""
    for rid, wid, pid, surface, snapshot, passages in db.execute(
        """SELECT id,lexeme_id,page_id,surface,snapshot,passages
        FROM book_reference_review
        WHERE reason=? AND status='pending' AND actor='' ORDER BY id""",
        (QUANTITY_REVIEW,),
    ):
        key = wid, pid, surface
        word = destinations.words.get(wid)
        if (
            not word
            or word["pos"] != "ADVB"
            or word["entry_type"] != "word"
            or key in protected
            or key in destinations.links
            or wid in destinations.excluded
            or word["lemma"] not in usage.QUANTITY
            or usage.spelling(surface) != word["lemma"]
        ):
            continue
        quotes = json.loads(passages)
        if (
            not isinstance(quotes, list)
            or len(quotes) != 1
            or not usage.quantity_decomposition(word["lemma"], quotes[0])
        ):
            continue
        quote = quotes[0]
        item, meta, prior, current = reference_review.source(
            db, dict(lexeme_id=wid, page_id=pid, surface=surface)
        )
        page = item["page"]
        if (
            current != snapshot
            or reference_review.conflicts(prior)
            or page.count(quote) != 1
            or not usage.quantity_decomposition(word["lemma"], page)
        ):
            continue
        # Reuse only the original machine witness for the unchanged OCR.
        if not db.execute(
            """SELECT 1 FROM lexeme_book_checks
            WHERE lexeme_id=? AND page_id=? AND surface=? AND proof=? AND page_text=?
            AND decision='present' AND lemma=? AND pos='ADVB' AND entry_type='word'
            AND trim(model)!=''""",
            (*key, quote, page, word["lemma"]),
        ).fetchone():
            continue
        dest = destinations.find(
            wid,
            dict(page_id=pid, book_id=meta["book_id"], surface=surface),
            page,
            "reference_grammar",
        )
        yield dict(
            review_id=rid,
            entry_id=wid,
            page_id=pid,
            lemma=word["lemma"],
            surface=surface,
            excerpt=quote,
        ), dest


def queue_quantity(db, citation):
    """An inconclusive machine judgement remains inspectable after consolidation."""
    wid, pid, surface = citation["entry_id"], citation["page_id"], citation["surface"]
    key = (wid, pid, surface)
    item, _, prior, snapshot = reference_review.source(
        db, dict(lexeme_id=wid, page_id=pid, surface=surface)
    )
    if reference_review.conflicts(prior) or any(
        r["fingerprint"] == book_refs.revision(item) for r in prior
    ):
        raise RuntimeError("Conflicting review on the corrected meaning. Rolled back.")
    db.execute(
        """UPDATE book_reference_review SET status='stale',actor='dictionary-audit',decided_at=CURRENT_TIMESTAMP
        WHERE lexeme_id=? AND page_id=? AND surface=? AND snapshot!=? AND status='pending'""",
        (*key, snapshot),
    )
    db.execute(
        """INSERT INTO book_reference_review
        (lexeme_id,page_id,surface,snapshot,passages,reason,priority)
        VALUES(?,?,?,?,?,?,0) ON CONFLICT(lexeme_id,page_id,surface,snapshot) DO NOTHING""",
        (
            *key,
            snapshot,
            json.dumps([citation["excerpt"]], ensure_ascii=False),
            QUANTITY_REVIEW,
        ),
    )
    if not db.execute(
        """SELECT 1 FROM book_reference_review
        WHERE lexeme_id=? AND page_id=? AND surface=? AND snapshot=? AND status IN ('pending','deferred')""",
        (*key, snapshot),
    ).fetchone():
        raise RuntimeError("Prior decision on the corrected meaning. Rolled back.")
