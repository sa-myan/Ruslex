"""Read-only full OCR textbook pages, available to authorized reviewers only."""
from __future__ import annotations

from .query_helpers import legacy_rows


def get(page_id: int) -> dict:
    if type(page_id) is not int or page_id < 1:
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
    return rows[0]
