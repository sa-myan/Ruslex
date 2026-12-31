"""Offline lexical occurrence proofs, independent of example or meaning review."""

from collections import Counter, defaultdict
from functools import lru_cache
import re

from lexicon_core import (
    book_refs,
    lexical,
    reference_review as review,
    russian_text,
    word_usage,
)
from . import (
    morphology_references as search,
    paradigms,
    reference_inference,
    reference_material,
)
from .pronunciations import _backup, _check
from .storage import read_database, write_database

# Require agreement across dictionary parses. In particular a guessed parse,
# a supplied inflection and a component link cannot independently prove a word.
CONTENT = {"NOUN", "ADJF", "VERB", "ADVB"}
CONTEXT_REQUIRED = (
    lexical.MIXED
    | lexical.PREDICATIVES
    | {"потому", "всего", "должный", "интересно", "холодно"}
)
NAMES = {"Name", "Surn", "Patr", "Orgn", "Abbr", "Trad"}
FACILITY = re.compile(
    r"\b(?:стадион(?:е|а)?|аэропорт(?:у|а)?|станци[ияю]|площад[ьи])\s*$"
)
LOCATION = re.compile(
    r"\b(?:город(?:а|е|ом|у)?|рек[аеуи]|озер[оае]|озёр[оае]|остров(?:е|а)?|"
    r"улиц[аеуы]|городе-герое|столиц[аеуы]|озеро|стран[аеуы])\s*$"
)
LANDMARK = re.compile(
    r"^(?:[—–-] |это )*(?:(?:старый|русский|красивый|большой|древний) )*(?:город|река|столица|озеро|страна)\b"
)
TITLE = re.compile(
    r"\b(?:аэс|гэс|тэс|электростанци\w*|журнал\w*|газет\w*|фильм\w*|роман\w*|магазин\w*|театр\w*|"
    r"компани\w*|машин\w*|отел\w*|гостиниц\w*|университет\w*|названием)\s*$"
)
LISTING = re.compile(r"^\s*(?:\d{1,2}[.:]\d\d\s+|!\[)")
# A past example objection is not an identity objection. Preserve explicit
# linguistic counterevidence even when an inflection looks unambiguous.
CONFLICT = re.compile(
    r"\b(?:homonym|homograph|ambiguous|surname|person(?:al)? name|title|brand|"
    r"company|organization|organisation|shop name|abbreviation|different (?:word|lexeme|lemma|meaning|sense)|"
    r"wrong (?:word|lemma|sense|pos)|ocr error|misspelling|typo|mismatch|"
    r"part of (?:the |a |an )?(?:fixed|larger|compound|expression|phrase)|"
    r"not (?:the |a )?(?:intended|supplied|requested|target))\b",
    re.I,
)


def _readings(morph):
    @lru_cache(maxsize=32768)
    def parse(token):
        result = set()
        for p in morph.parse(token):
            if not p.is_known:
                continue
            tags = p.tag.grammemes
            kind = "name" if tags & NAMES else "place" if "Geox" in tags else "ordinary"
            lemma = p.normal_form
            if lemma == "деньга" and token in lexical.MONEY:
                lemma = "деньги"
            result.add((lemma, search.POS.get(p.tag.POS, p.tag.POS), kind))
        return frozenset(result)

    return parse


def _phrase(lemma, surface, parse):
    """Keep function words fixed. Inflected slots must resolve to the same lexeme."""
    parts, tokens = lemma.split(), surface.split()
    if len(parts) != len(tokens):
        return False
    anchor = False
    for part, token in zip(parts, tokens):
        readings = parse(token)
        if any(kind != "ordinary" for _, _, kind in readings):
            # Lowercase любовь in первая любовь can also be the name Любовь.
            # Only the literal token next to another clear anchor qualifies.
            if token != part or not any(kind == "ordinary" for _, _, kind in readings):
                return False
        # A form with competing content readings can change the construction,
        # e.g. настоящее in в настоящее время vs a grammatical tense.
        if (
            len(
                {
                    (base, pos)
                    for base, pos, kind in readings
                    if kind == "ordinary" and pos in CONTENT
                }
            )
            > 1
        ):
            return False
        unambiguous = len(readings) == 1 and next(iter(readings))[1] in CONTENT
        if part != token and not (unambiguous and readings <= parse(part)):
            return False
        anchor |= unambiguous and len(token) >= 3
    return anchor


def _method(word, surface, text, start, end, parse, place, reviewed, *, grammar=False):
    lemma, pos = review.normalize(word["lemma"]), word["pos"]
    raw = text[start:end]
    # Do not reconstruct imaginary phrases across OCR columns, title marks or lines.
    if "\n" in raw or "\t" in raw or re.search(r" {2,}", raw):
        return
    line = text[text.rfind("\n", 0, start) + 1 : start]
    before = review.normalize(line[-95:]).rstrip('«"“„ ').strip()
    after = review.normalize(text[end : end + 95])
    quoted = (
        line.rfind("«") > line.rfind("»")
        or line.count('"') % 2
        or sum(line.count(mark) for mark in "„“”") % 2
    )
    if LISTING.match(line) or raw.isupper():
        return
    capital = raw[0].isupper()
    if capital and pos == "NOUN" and word["entry_type"] == "word" and " " not in lemma:
        readings = parse(surface)
        facility = FACILITY.search(before)
        if not (quoted and not facility) and not TITLE.search(before):
            geo = (lemma, "NOUN", "place") in readings
            exact = surface == lemma
            explicit = facility or LOCATION.search(before) or LANDMARK.match(after)
            # For a reviewed place, a directional/locative preposition and
            # capitalization can resolve a competing lowercase noun (Индии
            # also parses as a form of индий). Never resolve a person this way.
            locative = (
                place and geo and re.search(r"\b(?:из|в|во|на)\s*$", before)
                and all(kind != "name" for _, _, kind in readings)
                and sum(kind == "place" for _, _, kind in readings) == 1
                and not after.startswith(("имени", "университет"))
            )
            if (geo or (place and exact)) and (
                reviewed or explicit or locative or (geo and len(readings) == 1)
            ):
                return "geography"
    if place or quoted or (capital and TITLE.search(before)):
        return
    if grammar:
        return "grammar"
    if (
        capital
        and line.rstrip(" -*#\t")
        and not re.search(r"(?:[.!?]|^\s*\d+\))\s*[-—]*\s*$", line)
    ):
        return
    if any(c.isupper() for c in raw[1:]):
        return
    if " " in lemma:
        if capital and after.startswith(("и отдыха", "имени")):
            return
        if _phrase(lemma, surface, parse):
            return "expression"
        return
    if (
        word["entry_type"] != "word"
        or pos not in CONTENT
        or len(lemma) < 2
        or lemma in CONTEXT_REQUIRED
    ):
        return
    if "-" in lemma and not parse(surface) and pos == "NOUN":
        # Productive compounds such as студенты-иностранцы may be outside
        # the dictionary even though each half has a unique noun analysis.
        bases, tokens = lemma.split("-"), surface.split("-")
        if len(bases) == len(tokens) == 2 and all(
            parse(token) == {(base, "NOUN", "ordinary")}
            for base, token in zip(bases, tokens)
        ):
            return "compound"
    if parse(surface) == {(lemma, pos, "ordinary")}:
        return "headword" if surface == lemma else "inflection"


def _history(db):
    objections = defaultdict(list)
    for wid, pid, surface, reason, decision in db.execute("""
        SELECT lexeme_id,page_id,surface,reason,decision FROM lexeme_book_prior WHERE blocks
        UNION ALL SELECT lexeme_id,page_id,surface,reason,decision FROM lexeme_book_checks
            WHERE decision!='present'"""):
        objections[wid, pid, review.normalize(surface)].append((reason, decision))
    return objections


def closed_forms(db):
    """Skip disputed membership before choosing the first proof in a book."""
    return {
        (wid, pid, review.normalize(surface))
        for wid, pid, surface in db.execute("""
            SELECT lexeme_id,page_id,surface FROM lexeme_book_checks WHERE decision!='present'
            UNION SELECT lexeme_id,page_id,surface FROM book_reference_review
                WHERE status IN ('rejected','deferred')
            UNION SELECT lexeme_id,page_id,surface FROM _rx_retired_expression_checks
        """)
    }


def _scan(
    db, morph, book_id, new_entries, entry_ids, *,
    losing_last=(), skip_pages=(), planned_aliases=None,
):
    existing = set(
        map(
            tuple,
            db.execute("""SELECT DISTINCT o.lexeme_id,p.book_id
        FROM lexeme_book_occurrences o JOIN pages p ON p.id=o.page_id"""),
        )
    )
    # In an audit preview, the last invalid witness is still in the live view.
    # The caller has checked that no other link survives for these entries.
    if losing_last:
        existing = {pair for pair in existing if pair[0] not in losing_last}
    books = {r[0] for r in db.execute("SELECT id FROM books")}
    labels = book_refs.name_kinds(db)
    grouped = lexical.active(db)
    # During preview, use the same canonical identities as the post-write scan.
    if planned_aliases:
        grouped.update({src: (dst, "duplicate") for src, dst in planned_aliases.items()})
    words = lexical.entries(db)
    keys = Counter(
        search.key(review.normalize(w["lemma"]))
        for wid, w in words.items()
        if wid not in grouped or grouped[wid][1] not in ("spelling", "duplicate")
    )
    eligible = {}
    for wid, w in words.items():
        if (
            labels.get(wid) in book_refs.ASIDE_KINDS
            or wid in grouped
            or (entry_ids and wid not in entry_ids)
            or review.normalize(w["lemma"]) in lexical.PLANETS
        ):
            continue
        scope = books if book_id is None or wid in new_entries else {book_id}
        if any((wid, bid) not in existing for bid in scope):
            eligible[wid] = w
    places = {wid for wid, kind in labels.items() if kind == "geography"}
    reviewed = {
        (wid, pid): quote
        for wid, pid, quote in db.execute(
            """SELECT u.lexeme_id,u.page_id,u.witness FROM _rx_usage_labels u
        JOIN lexemes l ON l.id=u.lexeme_id WHERE u.kind='geography'
          AND (l.lemma,l.pos,l.entry_type)=(u.lemma,u.pos,u.entry_type)
          AND u.meanings=(SELECT json_group_array(json_array(id,meaning,description))
              FROM (SELECT id,meaning,description FROM senses
              WHERE lexeme_id=l.id AND active=1 ORDER BY id))"""
        )
        if wid in places
    }
    # Only one active owner of the inferred role can receive a grammar
    # proof. A competing existing link needs the audit first.
    owners = Counter(
        (w["lemma"], w["pos"])
        for w in words.values()
        if w["lemma"] in word_usage.QUANTIFIERS and w["entry_type"] == "word"
    )
    claimed, reserved = set(), set()
    if any(w["lemma"] in word_usage.QUANTIFIERS for w in eligible.values()):
        for wid, pid in db.execute(
            "SELECT lexeme_id,page_id FROM lexeme_book_occurrences"
        ):
            other = words.get(wid)
            if other and other["lemma"] in word_usage.QUANTIFIERS:
                claimed.add((pid, other["lemma"]))
        reserved = set(
            map(
                tuple, db.execute("SELECT lexeme_id,page_id FROM _rx_book_attestations")
            )
        )
    objections = _history(db)
    closed = closed_forms(db)
    # Recorded forms can locate productive compounds absent from the local
    # morphology dictionary. They still need independent validation below.
    local = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))
    for wid, pid, value in db.execute(
        "SELECT lexeme_id,page_id,surface FROM lexeme_book_refs WHERE instr(surface,'-')>0"
    ):
        if wid in eligible:
            form = review.normalize(value)
            if search.TOKEN.fullmatch(form):
                token = search.key(form)
                local[pid][token][(token,)][wid] = {form: "recorded"}

    parse = _readings(morph)
    # Include geographical paradigms for discovery. Only a capitalized place
    # reading is eligible and a competing personal reading needs local evidence.
    index, _, _ = search.form_index(db, eligible, morph, places=set(eligible))
    phrases = reference_inference.Phrases(eligible, morph)
    hits, proposed = set(), {}
    pages = 0
    for pid, bid, markdown in db.execute(
        "SELECT id,book_id,markdown FROM pages ORDER BY book_id,pdf_page,id"
    ):
        if book_id is not None and bid != book_id and not new_entries:
            continue
        pages += 1
        text = book_refs.ocr_stress(markdown)
        material = reference_material.Material(markdown)
        for (wid, surface), offsets in search.matches(
            markdown, index, local.get(pid, {}), phrases
        ).items():
            pair = wid, bid
            if (
                pair in existing
                or pair in proposed
                or (book_id is not None and bid != book_id and wid not in new_entries)
            ):
                continue
            hits.add(pair)
            w = eligible[wid]
            if not book_refs.compatible(w["lemma"], w["pos"], surface):
                continue
            grammar = w["lemma"] in word_usage.QUANTIFIERS
            if grammar:
                if (
                    w["entry_type"] != "word"
                    or w["pos"] not in {"ADVB", "NUMR"}
                    or owners[w["lemma"], w["pos"]] != 1
                    or surface != w["lemma"]
                    or len(offsets) != 1
                    or (pid, surface) in claimed
                    or (wid, pid) in reserved
                    or wid in labels
                    or objections.get((wid, pid, surface))
                    or word_usage.quantity_reading(surface, markdown) != w["pos"]
                ):
                    continue
            elif keys[search.key(review.normalize(w["lemma"]))] != 1:
                continue
            quote = reviewed.get((wid, pid))
            if (wid, pid) in skip_pages or (wid, pid, surface) in closed:
                continue
            history = objections.get((wid, pid, surface), [])
            for start, end in offsets:
                if material.at(start) == "drill":
                    continue
                # Extra OCR guesses are discovery-only, even if the guessed
                # spelling happens to be a plausible dictionary word.
                raw = markdown[start:end]
                if (
                    russian_text.FOREIGN.search(raw)
                    and russian_text.corrected(raw, preserve_stress=False)
                    != text[start:end]
                ):
                    continue
                checked = bool(
                    quote
                    and quote in markdown
                    and markdown[start:end] in quote
                    and markdown.find(quote)
                    <= start
                    < markdown.find(quote) + len(quote)
                )
                method = _method(
                    w,
                    surface,
                    text,
                    start,
                    end,
                    parse,
                    wid in places,
                    checked,
                    grammar=grammar,
                )
                if not method:
                    continue
                if any(
                    decision == "uncertain"
                    or CONFLICT.search(reason)
                    or (
                        method != "geography"
                        and review.LEXICAL_REJECTION.search(reason.lower())
                    )
                    for reason, decision in history
                ):
                    continue
                proposed[pair] = dict(
                    lexeme_id=wid,
                    book_id=bid,
                    page_id=pid,
                    lemma=w["lemma"],
                    pos=w["pos"],
                    entry_type=w["entry_type"],
                    surface=surface,
                    start=start,
                    original=markdown[start:end],
                    method=method,
                    prior_objections=len(history),
                )
                break
    if book_id is not None:
        # New imports may contain only the reviewed variant. Keep a literal span
        # and never let a spelling guess outrank an ordinary dictionary proof.
        from .ocr_variants import plan as variant_plan
        for witness in variant_plan(db, book_id)[1]:
            wid = witness["lexeme_id"]
            pair = wid, book_id
            if wid in eligible and pair not in existing and (wid, witness["page_id"]) not in skip_pages:
                proposed.setdefault(pair, witness)
                hits.add(pair)
    return proposed, existing, hits, pages, len(eligible)


def store_proofs(db, rows):
    db.executemany(
        """INSERT OR REPLACE INTO _rx_book_attestations
        (lexeme_id,page_id,book_id,lemma,pos,entry_type,surface,page_text,start,original,method)
        SELECT :lexeme_id,id,book_id,:lemma,:pos,:entry_type,:surface,markdown,:start,:original,:method
        FROM pages WHERE id=:page_id AND book_id=:book_id""",
        rows,
    )


def associate(
    live,
    backups,
    *,
    confirmed=False,
    book_id=None,
    new_entries=(),
    entry_ids=(),
    details=False
):
    """One independently checkable witness per missing pair. No writes on replay."""
    with (write_database if confirmed else read_database)(live) as db:
        version = db.execute("PRAGMA data_version").fetchone()[0]
        if not book_refs.has_table(db, book_refs.ATTESTATIONS):
            raise ValueError("Deploy the v10 core upgrade before associating books")
        before, gaps = search.exclusion_snapshot(db)
        proposals, existing, hits, pages, total = _scan(
            db, paradigms.analyzer(), book_id, set(new_entries), set(entry_ids)
        )
        rows = list(proposals.values())
        linked = {wid for wid, _ in existing}
        first = {wid for wid, _ in proposals} - linked
        defined = {
            r[0]
            for r in db.execute(
                "SELECT DISTINCT lexeme_id FROM senses WHERE active=1 AND trim(meaning)!=''"
            )
        }
        report = dict(
            linked_without_meanings=len({wid for wid, _ in proposals} - defined),
            entries_scanned=total,
            pages_scanned=pages,
            already_linked_pairs=len(existing),
            proposed_pairs=len(rows),
            first_links=len(first),
            first_links_in_filter=len(first & gaps.keys()),
            by_method=dict(Counter(r["method"] for r in rows)),
            pairs_with_prior_objections=sum(bool(r["prior_objections"]) for r in rows),
            unresolved_pairs_with_hits=len(hits - proposals.keys()),
            unresolved_in_filter_with_hits=len(
                (gaps.keys() - first) & {wid for wid, _ in hits}
            ),
            filter_before=before["visible_after_excluding_all_books"],
            ai_calls=0,
            live_mutation="none",
        )
        if details:
            report["proposals"] = rows
        if not confirmed:
            return report
        if not rows:
            return dict(
                report,
                applied_pairs=0,
                filter_after=report["filter_before"],
                left_filter=0,
                entered_filter=0,
            )
        backup = _backup(live, backups, "reference-reconciliation")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA data_version").fetchone()[0] != version:
            raise RuntimeError("Dictionary changed during scan. Run again.")
        store_proofs(db, rows)
        current = set(
            map(
                tuple,
                db.execute("""SELECT DISTINCT o.lexeme_id,p.book_id
            FROM lexeme_book_occurrences o JOIN pages p ON p.id=o.page_id"""),
            )
        )
        if current != existing | proposals.keys():
            raise RuntimeError("Unexpected book membership change")
        after, remaining = search.exclusion_snapshot(db)
        _check(db)
        return dict(
            report,
            filter_after=after["visible_after_excluding_all_books"],
            left_filter=len(gaps.keys() - remaining.keys()),
            entered_filter=len(remaining.keys() - gaps.keys()),
            applied_pairs=len(rows),
            backup=str(backup),
            live_mutation="backup_guarded_additive",
        )
