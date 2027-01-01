"""Read-only full OCR textbook pages, with separate access to original files."""

from __future__ import annotations

import re
from lexicon_core.russian_text import ocr_spellings
from .media import PAGE_IMAGES
from .query_helpers import book_reference_table, legacy_rows


def excerpt(markdown: str, surface: str) -> str:
    """A bounded original passage around an attested phrase; never invent text."""
    parts = surface.split()
    if not parts:
        return surface
    match = re.search(r"\s+".join(re.escape(part) for part in parts), markdown, re.I)
    if not match:
        return surface
    start, end = max(0, match.start() - 120), min(len(markdown), match.end() + 160)
    if start:
        boundary = re.search(r"\s", markdown[start : match.start()])
        start = start + boundary.end() if boundary else match.start()
    if end < len(markdown):
        boundaries = list(re.finditer(r"\s", markdown[match.end() : end]))
        end = match.end() + boundaries[-1].start() if boundaries else match.end()
    return (
        ("… " if start else "")
        + markdown[start:end].strip()
        + (" …" if end < len(markdown) else "")
    )


def highlight(page_id: int, params, *, reviewer: bool) -> dict | None:
    """Resolve a highlight only from saved evidence on this exact page.

    Full-page permission is enforced by the API before this function runs.
    Review source IDs allow navigation before an OCR form has a lexeme.
    """
    surface = params.get("surface", "")
    if not isinstance(surface, str) or len(surface) > 1000:
        return None
    kind = next(
        (key for key in ("word", "ocr_review", "construction") if params.get(key)), None
    )
    raw = params.get(kind, "") if kind else ""
    if (
        not isinstance(raw, str)
        or not raw.isdecimal()
        or len(raw) > 19
        or not 0 < int(raw) < 2**63
    ):
        return None
    record_id = int(raw)
    if kind == "word":
        matches = legacy_rows(
            """SELECT lp.surface,lp.context FROM lexeme_pages lp
               JOIN lexemes l ON l.id=lp.lexeme_id
               WHERE lp.page_id=%s AND l.id=%s AND l.human_status!='hidden'
               AND (%s='' OR lp.surface=%s) ORDER BY lp.surface LIMIT 1""",
            [page_id, record_id, surface, surface],
        )
        if not matches and book_reference_table() == "lexeme_book_occurrences":
            # A membership proof is not a published example. Resolve the
            # matched form only for a reader already allowed to see this page.
            matches = legacy_rows(
                """SELECT o.surface,p.markdown FROM lexeme_book_occurrences o
                   JOIN lexemes l ON l.id=o.lexeme_id JOIN pages p ON p.id=o.page_id
                   WHERE o.page_id=%s AND l.id=%s AND l.human_status!='hidden'
                   AND (%s='' OR o.surface=%s) ORDER BY o.surface LIMIT 1""",
                [page_id, record_id, surface, surface],
            )
            if matches:
                matches[0]["context"] = excerpt(matches[0].pop("markdown"),matches[0]["surface"])
    elif kind == "ocr_review":
        if not reviewer:
            return None
        matches = legacy_rows(
            """SELECT sp.surface,sp.context FROM reviews r
               JOIN pages p ON p.book_id=r.book_id
               JOIN surface_pages sp ON sp.page_id=p.id AND sp.surface=r.surface
               WHERE p.id=%s AND r.id=%s AND (%s='' OR sp.surface=%s) LIMIT 1""",
            [page_id, record_id, surface, surface],
        )
    else:
        if not legacy_rows(
            "SELECT 1 FROM sqlite_master WHERE name='construction_attestations'"
        ):
            return None
        matches = legacy_rows(
            """SELECT a.surface,p.markdown FROM construction_attestations a
               JOIN constructions c ON c.id=a.construction_id
               JOIN pages p ON p.id=a.page_id
               WHERE a.page_id=%s AND a.construction_id=%s AND c.human_status!='hidden'
               AND (%s='' OR a.surface=%s) ORDER BY a.id LIMIT 1""",
            [page_id, record_id, surface, surface],
        )
        if matches:
            matches[0]["context"] = excerpt(
                matches[0].pop("markdown"), matches[0]["surface"]
            )
    return matches[0] if matches else None


def book(book_id: int) -> dict:
    if type(book_id) is not int or not 0 < book_id < 2**63:
        raise ValueError("Invalid book ID")
    rows = legacy_rows("SELECT id,title,edition FROM books WHERE id=%s", [book_id])
    if not rows:
        raise LookupError("Book not found")
    result = rows[0]
    result["pages"] = legacy_rows(
        """SELECT id AS page_id,pdf_page,printed_page FROM pages
           WHERE book_id=%s ORDER BY pdf_page,id""",
        [book_id],
    )
    return result


def get(page_id: int, *, reviewer: bool) -> dict:
    if type(page_id) is not int or not 0 < page_id < 2**63:
        raise ValueError("Invalid textbook page ID")
    rows = legacy_rows(
        """SELECT p.id AS page_id,p.book_id,b.title,b.edition,
                  p.pdf_page,p.printed_page,p.markdown,p.source
           FROM pages p JOIN books b ON b.id=p.book_id
           WHERE p.id=%s""",
        [page_id],
    )
    if not rows:
        raise LookupError("Textbook page not found")
    result = rows[0]
    from django.db import connections
    from lexicon_core import repair

    conn = connections["lexicon"]
    conn.ensure_connection()
    if not reviewer:
        result.pop("source", None)
    from lexicon_core import proofreading
    layer = proofreading.Readings().page(
        result["title"], result["edition"], result["pdf_page"], result["markdown"]
    )
    if layer:
        result["proofread_markdown"] = proofreading.apply(result["markdown"], layer["edits"])
        result["corrections"] = [
            {"before": e["before"], "after": e["after"]} for e in layer["edits"]
        ]
    result["ocr_spellings"] = ocr_spellings(result["markdown"])
    result["images"] = {}
    result["original_pdf"] = None
    if repair.installed(conn.connection):
        attachments = legacy_rows(
            "SELECT id,page_id,source_key,mime FROM source_media WHERE book_id=%s AND (page_id=%s OR page_id IS NULL)",
            [result["book_id"], page_id],
        )
        for item in attachments:
            if reviewer and item["mime"] == "application/pdf" and item["page_id"] is None:
                result["original_pdf"] = (
                    f"/api/source-media/{item['id']}#page={result['pdf_page']}"
                )
            elif item["page_id"] == page_id and item["mime"] in PAGE_IMAGES:
                result["images"][item["source_key"]] = f"/api/source-media/{item['id']}"
    return result
