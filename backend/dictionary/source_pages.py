"""Read-only full OCR textbook pages, available to authorized reviewers only."""

from __future__ import annotations

from .query_helpers import legacy_rows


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


def get(page_id: int) -> dict:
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
    result["images"] = {}
    result["original_pdf"] = None
    if repair.installed(conn.connection):
        attachments = legacy_rows(
            "SELECT id,page_id,source_key,mime FROM source_media WHERE book_id=%s AND (page_id=%s OR page_id IS NULL)",
            [result["book_id"], page_id],
        )
        for item in attachments:
            if item["mime"] == "application/pdf" and item["page_id"] is None:
                result["original_pdf"] = (
                    f"/api/source-media/{item['id']}#page={result['pdf_page']}"
                )
            elif item["page_id"] == page_id:
                result["images"][item["source_key"]] = f"/api/source-media/{item['id']}"
    return result
