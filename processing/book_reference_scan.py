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


def _scan(db):
    if not book_refs.has_table(db, book_refs.CHECKS):
        raise ValueError("Deploy the book reference schema upgrade first")
    missing = {row[0] for row in db.execute("""
        SELECT l.id FROM lexemes l
        WHERE l.human_status!='hidden'
          AND EXISTS (SELECT 1 FROM lexeme_book_refs r WHERE r.lexeme_id=l.id)
          AND NOT EXISTS (SELECT 1 FROM lexeme_book_occurrences o WHERE o.lexeme_id=l.id)
    """)}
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
    blocked_matches = set()
    pages_scanned = 0
    for page in db.execute("""
        SELECT p.id,p.book_id,p.printed_page,p.markdown,b.title
        FROM pages p JOIN books b ON b.id=p.book_id
        ORDER BY p.book_id,p.pdf_page
    """):
        pages_scanned += 1
        page_id, book_id, printed_page, markdown, title = page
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
            if wid not in targets or (wid, book_id) in accepted:
                continue
            if (wid, page_id) in blocked:
                blocked_matches.add((wid, page_id))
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
                "entry_id": wid, "lemma": word["lemma"], "book": title,
                "page_id": page_id, "printed_page": printed_page, "witness": row[10],
            })

    report = {
        "entries_scanned": len(missing),
        "pages_scanned": pages_scanned,
        "entries_with_exact_headword_hits": len(headword_matches),
        "entries_with_deterministic_proof": len({wid for wid, _ in accepted}),
        "previously_blocked_glossary_matches": len(blocked_matches),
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
