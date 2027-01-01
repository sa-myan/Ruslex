"""Select source windows without using a generated definition or example."""

from collections import defaultdict
from functools import lru_cache
import re

from . import book_refs, repair, proofreading
from .russian_text import citation_text, ocr_reading

LIMIT = 12


@lru_cache(maxsize=32768)
def _tokens(surface):
    return tuple(book_refs.surface_tokens(surface))


@lru_cache(maxsize=4096)
def _pattern(surface):
    parts = _tokens(surface)
    if not parts:
        return None
    token = r"[\w\u0300\u0301‑-]"
    body = r"\s+".join(
        "".join(
            ("[‑-]" if c == "-" else re.escape(c)) + r"[\u0300\u0301]*" for c in part
        )
        for part in parts
    )
    return re.compile(r"(?<!" + token + ")" + body + "(?!" + token + ")", re.I)


def _books(db, readings):
    if readings.index:
        return {
            bid: (title, edition)
            for bid, title, edition in db.execute("SELECT id,title,edition FROM books")
        }
    return {}


def sources(db, only=None, extra=None, *, exhaustive=False):
    """One page lookup per page, including current attestation-only references.

    Extra locations come from the existing morphology scan for missing meanings.
    They stay provisional. Neither a stored excerpt nor a model's quote is input.
    """
    table = book_refs.occurrence_table(db)
    by_page = defaultdict(set)
    args = () if only is None else (only,)
    clause = "" if only is None else " WHERE lexeme_id=?"
    for wid, pid, surface in db.execute(
        f"SELECT lexeme_id,page_id,surface FROM {table}" + clause, args
    ):
        by_page[pid].add((wid, surface))
    for wid, locations in (extra or {}).items():
        for pid, form in locations:
            by_page[pid].add((wid, form))
    # Prefer breadth across books, then across forms, before repeated contexts.
    found = defaultdict(list)
    readings = proofreading.Readings()
    books = _books(db, readings)
    for pid in sorted(by_page):
        row = db.execute(
            "SELECT book_id,pdf_page,printed_page,markdown FROM pages WHERE id=?",
            (pid,),
        ).fetchone()
        if not row:
            continue
        book, pdf, printed, raw = row
        layer = readings.page(*books[book], pdf, raw) if book in books else None
        plain = citation_text(raw)
        forms = defaultdict(list)
        for m in re.finditer(
            r"(?<![\w‑-])[а-яё0-9\u0300\u0301]+(?:[-‑][а-яё0-9\u0300\u0301]+)*(?![\w‑-])",
            plain,
            re.I,
        ):
            key = (
                m[0]
                .lower()
                .replace("\u0300", "")
                .replace("\u0301", "")
                .replace("‑", "-")
            )
            forms[key].append(m)
        for wid, surface in sorted(by_page[pid]):
            tokens = _tokens(surface)
            if not tokens:
                continue
            matches = (
                forms.get(tokens[0], [])
                if len(tokens) == 1
                else _pattern(surface).finditer(plain)
            )
            covered = -1
            for m in matches:
                if exhaustive and m.end() + 100 <= covered:
                    continue
                start, end = max(0, m.start() - 165), min(len(raw), m.end() + 165)
                while start and start < m.start() and not raw[start - 1].isspace():
                    start += 1
                while end < len(raw) and end > m.end() and not raw[end].isspace():
                    end -= 1
                excerpt = raw[start:end].strip()
                if not excerpt or len(excerpt) > 560 or len(excerpt.split()) < 2:
                    continue
                # Each proposed quote still needs a literal whole-form proof
                # against this raw window before the draft can be retained.
                if layer:
                    reading = proofreading.apply(
                        raw, layer["edits"], start, end
                    ).strip()
                else:
                    reading = ocr_reading(excerpt)
                window = dict(
                    page=pid,
                    book=book,
                    pdf=pdf,
                    printed=printed,
                    surface=surface,
                    raw=excerpt,
                    **({"suggested_reading": reading} if reading != excerpt else {}),
                )
                if not exhaustive or not found[wid] or found[wid][-1] != window:
                    found[wid].append(window)
                if not exhaustive:
                    break
                covered = end
    if exhaustive:
        return dict(found)
    result = {}
    for wid, passages in found.items():
        chosen = []
        seen = set()
        for key in ("book", "surface", "page"):
            for p in passages:
                if len(chosen) >= LIMIT:
                    break
                if (key, p[key]) in seen or p in chosen:
                    continue
                seen.update((k, p[k]) for k in ("book", "surface", "page"))
                chosen.append(p)
        result[wid] = chosen
    return result


def dependencies(db, only=None, *, components=False):
    """Cheap release guard for web requests. Never run OCR on a word page."""
    table = book_refs.occurrence_table(db)
    args = () if only is None else (only,)
    clause = "" if only is None else " WHERE lexeme_id=?"
    parts = defaultdict(list)
    digests = {}
    readings = proofreading.Readings()
    books = _books(db, readings)
    for wid, pid, surface in db.execute(
        f"SELECT lexeme_id,page_id,surface FROM {table}"
        + clause
        + " ORDER BY page_id,surface",
        args,
    ):
        if pid not in digests:
            row = db.execute(
                "SELECT book_id,pdf_page,printed_page,markdown FROM pages WHERE id=?",
                (pid,),
            ).fetchone()
            digests[pid] = repair.fingerprint(tuple(row) if row else None)
            if row and row[0] in books:
                identity = proofreading.key(*books[row[0]], row[1], row[3])
                if identity in readings.index:
                    digests[pid] = repair.fingerprint(
                        [digests[pid], readings.index[identity]]
                    )
        parts[wid].append((pid, surface, digests[pid]))
    if components:
        return {
            wid: [repair.fingerprint(item) for item in items]
            for wid, items in parts.items()
        }
    return {wid: repair.fingerprint(items) for wid, items in parts.items()}


def blind(word, passages):
    # This allowlist is also the entire input to the fresh cache key.
    return dict(
        lemma=word["lemma"],
        pos=word["pos"],
        entry_type=word["entry_type"],
        passages=passages,
    )


def source_key(word, passages):
    return repair.fingerprint(blind(word, passages))
