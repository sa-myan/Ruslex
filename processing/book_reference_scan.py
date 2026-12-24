"""Scan saved OCR for explicit bilingual glossary evidence without a model."""

from collections import defaultdict
import re
import unicodedata

from lexicon_core import book_refs, repair
from .pronunciations import _backup, _check
from .storage import read_database, write_database

HEADWORD = r"[А-Яа-яЁё́̀]+(?:[ \-‑][А-Яа-яЁё́̀]+)*"
GLOSS = r"[A-Za-z][^|]*"
GLOSSARY_ROWS = (
    re.compile(rf"\|\s*({HEADWORD})\s*\|\s*({GLOSS})\s*\|"),
    re.compile(rf"({HEADWORD})[ \t]+[—–][ \t]+({GLOSS})"),
)


def _source_headword(text):
    # Preserve Russian case and ё. Dropping stress marks only lets a stressed
    # glossary headword match the same unstressed dictionary headword.
    return unicodedata.normalize("NFC", text).replace("\u0301", "").replace("\u0300", "")


def _glossary_key(line):
    # Whole rows only. In particular, do not mine substrings from sentences,
    # a multi-column unrelated table, or a bare list of pronunciations.
    for pattern in GLOSSARY_ROWS:
        match = pattern.fullmatch(line)
        if match:
            headword, gloss = match.groups()
            if re.search(r"[А-Яа-яЁё]", gloss):
                return None
            return _source_headword(headword), " ".join(gloss.split())
    return None


def _unconfirmed_entries(db):
    if not book_refs.has_table(db, book_refs.CHECKS):
        raise ValueError("Deploy the book reference schema upgrade first")
    return {row[0] for row in db.execute("""
        SELECT l.id FROM lexemes l
        WHERE l.human_status!='hidden'
          AND EXISTS (SELECT 1 FROM lexeme_book_refs r WHERE r.lexeme_id=l.id)
          AND NOT EXISTS (SELECT 1 FROM lexeme_book_occurrences o WHERE o.lexeme_id=l.id)
    """)}


def _scan(db, *, targets=None, books=None, confirmed=()):
    missing = _unconfirmed_entries(db) if targets is None else targets
    words = repair.rows(db, """
        SELECT id,lemma,pos,entry_type FROM lexemes WHERE human_status!='hidden'
    """)
    by_headword = defaultdict(list)
    targets = {word["id"]: word for word in words if word["id"] in missing}
    for wid, word in targets.items():
        tokens = book_refs.surface_tokens(word["lemma"])
        if tokens:
            by_headword[tokens[0]].append((wid, tokens))

    by_gloss = defaultdict(set)
    meanings = defaultdict(list)
    headwords = {word["id"]: _source_headword(word["lemma"]) for word in words}
    for sense in repair.rows(db, """
        SELECT lexeme_id,id,meaning,description FROM senses WHERE active=1 ORDER BY id
    """):
        wid = sense.pop("lexeme_id")
        if wid in headwords:
            by_gloss[headwords[wid], " ".join(sense["meaning"].split())].add(wid)
        if wid in missing:
            meanings[wid].append(sense)

    # A positive structured match never supersedes a previous objection on
    # the same page. Previously evaluated uncertainty also remains excluded.
    blocked = {tuple(row) for row in db.execute("""
        SELECT lexeme_id,page_id FROM lexeme_book_prior WHERE blocks=1
        UNION
        SELECT lexeme_id,page_id FROM lexeme_book_checks WHERE decision!='present'
    """)}

    headword_matches = set()
    accepted = {}
    blocked_matches = {}
    pages_scanned = 0
    only_book = next(iter(books)) if books and len(books) == 1 else None
    for page in db.execute("""
        SELECT p.id,p.book_id,p.printed_page,p.markdown,b.title
        FROM pages p JOIN books b ON b.id=p.book_id
        WHERE (? IS NULL OR p.book_id=?)
        ORDER BY p.book_id,p.pdf_page
    """, (only_book,only_book)):
        page_id, book_id, printed_page, markdown, title = page
        if books is not None and book_id not in books:
            continue
        pages_scanned += 1
        tokens = book_refs.surface_tokens(markdown)
        for offset, token in enumerate(tokens):
            for wid, wanted in by_headword.get(token, ()):
                if tokens[offset:offset + len(wanted)] == wanted:
                    headword_matches.add(wid)

        for raw_line in markdown.splitlines():
            witness = raw_line.strip()
            key = _glossary_key(witness)
            if not key:
                continue
            matching = by_gloss.get(key, set())
            if len(matching) != 1:
                continue
            wid = next(iter(matching))
            if wid not in targets or (wid, book_id) in accepted or (wid, book_id) in confirmed:
                continue
            if (wid, page_id) in blocked:
                blocked_matches[wid, page_id] = {
                    "entry_id": wid, "lemma": targets[wid]["lemma"], "book": title,
                    "page_id": page_id, "printed_page": printed_page, "witness": witness,
                    "prior_decisions": [
                        dict(row) for row in db.execute("""
                            SELECT surface,decision,reason FROM lexeme_book_prior
                            WHERE lexeme_id=? AND page_id=? AND blocks=1
                            UNION
                            SELECT surface,decision,reason FROM lexeme_book_checks
                            WHERE lexeme_id=? AND page_id=? AND decision!='present'
                        """, (wid, page_id, wid, page_id))
                    ],
                }
                continue
            word = targets[wid]
            item = {
                "word": word,
                "meanings": meanings[wid],
                "link": {"lexeme_id": wid, "page_id": page_id, "surface": key[0]},
                "page": markdown,
            }
            try:
                row = book_refs.check_row(item, {
                    "decision": "present", "confidence": "high", "excerpt": witness,
                    "reason": "Exact bilingual glossary row matches one dictionary entry and its stored gloss.",
                }, "deterministic:glossary-row-v1")
            except ValueError:
                continue
            accepted[wid, book_id] = (row, {
                "entry_id": wid, "lemma": word["lemma"], "book": title, "book_id":book_id,
                "page_id": page_id, "printed_page": printed_page, "witness": row[10],
            })

    report = {
        "entries_scanned": len(missing),
        "pages_scanned": pages_scanned,
        "entries_with_exact_headword_hits": len(headword_matches),
        "entries_with_deterministic_proof": len({wid for wid, _ in accepted}),
        "previously_blocked_glossary_matches": len(blocked_matches),
        "blocked_glossary_details": list(blocked_matches.values()),
        "proposed_references": [detail for _, detail in accepted.values()],
        "ai_calls": 0,
        "live_mutation": "none",
    }
    return report, [row for row, _ in accepted.values()]


def scan(source, backups, *, confirmed=False):
    with read_database(source) as db:
        report, proofs = _scan(db)
    if not confirmed or not proofs:
        return report

    backup = _backup(source, backups, "deterministic-book-references")
    with write_database(source) as db:
        db.execute("BEGIN IMMEDIATE")
        _, current = _scan(db)
        if current != proofs:
            raise RuntimeError("Book reference proposals changed during apply; run the preview again")
        applied = db.executemany("""
            INSERT OR IGNORE INTO lexeme_book_checks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, proofs).rowcount
        _check(db)
    return {
        **report, "applied_references": applied,
        "backup": str(backup), "live_mutation": "backup_guarded_additive",
    }


def fresh_candidates(db, *, record=None, entry_ids=()):
    """Find new exact headword candidates in saved OCR, excluding assessed pages."""
    missing = _unconfirmed_entries(db)
    if entry_ids:
        missing.intersection_update(entry_ids)
    if not missing:
        return {}, 0, 0
    words = {row["id"]: row for row in repair.rows(db, """
        SELECT id,lemma,pos,entry_type FROM lexemes WHERE human_status!='hidden'
    """) if row["id"] in missing}
    meanings = defaultdict(list)
    for row in repair.rows(db, """
        SELECT lexeme_id,id,meaning,description FROM senses WHERE active=1 ORDER BY id
    """):
        wid = row.pop("lexeme_id")
        if wid in words:
            meanings[wid].append(row)
    by_headword = defaultdict(list)
    for wid, word in words.items():
        headword = " ".join(_source_headword(word["lemma"]).split())
        if meanings[wid] and re.fullmatch(HEADWORD, headword):
            by_headword[headword].append(wid)
    if not by_headword:
        return {}, 0, 0

    reviewed = {tuple(row) for row in db.execute("""
        SELECT lexeme_id,page_id FROM lexeme_book_prior
        UNION SELECT lexeme_id,page_id FROM lexeme_book_checks
        UNION SELECT lexeme_id,page_id FROM _rx_evidence
    """)}
    provenance = {tuple(row) for row in db.execute("""
        SELECT lexeme_id,page_id FROM lexeme_book_refs
    """)}
    # Long phrases take priority at the same text offset. Preserve case,
    # stress-normalized spelling and token boundaries, including hyphens.
    names = sorted(by_headword, key=lambda value: (-len(value), value))
    headwords = re.compile(
        r"(?<![\w‑-])(?=(" + "|".join(re.escape(name) for name in names) + r")(?![\w‑-]))"
    )
    matches = defaultdict(list)
    for page_id, book_id, markdown in db.execute("""
        SELECT id,book_id,markdown FROM pages ORDER BY book_id,pdf_page
    """):
        best_by_word = {}
        for raw_line in markdown.splitlines():
            line = " ".join(_source_headword(raw_line).split())
            if len(line) < 16 or "|" in line or line.startswith("#"):
                continue
            for match in headwords.finditer(line):
                surface = match.group(1)
                context_size = len(book_refs.surface_tokens(line)) - len(surface.split())
                if context_size < 3:
                    continue
                for wid in by_headword[surface]:
                    if (wid, page_id) not in reviewed:
                        best_by_word[wid] = max(context_size, best_by_word.get(wid, 0))
        for wid, context_size in best_by_word.items():
            word = words[wid]
            surface = " ".join(_source_headword(word["lemma"]).split())
            item = {
                "key": f"{wid}-{page_id}-{repair.fingerprint(surface)[:12]}",
                "link": {"lexeme_id": wid, "page_id": page_id, "surface": surface},
                "word": word, "meanings": meanings[wid], "page": markdown, "prior": [],
                "fresh_ocr_review": True,
            }
            rank = ((wid, page_id) not in provenance, -min(context_size, 12), page_id)
            matches[wid, book_id].append((rank, item))

    groups = {}
    for group, items in sorted(matches.items(), key=lambda pair: (min(r for r, _ in pair[1]), pair[0])):
        groups[group] = [item for _, item in sorted(items, key=lambda pair: pair[0])[:2]]
        if record is not None:
            for item in groups[group]:
                record(group, item["link"]["page_id"], item["link"]["surface"], "eligible", (), ())
    return groups, 0, 0
