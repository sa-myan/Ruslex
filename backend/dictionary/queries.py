"""Stable read-only dictionary query interface.

The API and smoke tests continue importing from ``dictionary.queries``.
Implementation is separated into focused modules:
- query_search.py: filtering, relevance, results previews
- query_detail.py: entry serialization, including notes and relationships
- query_helpers.py: parameterized legacy SQLite helpers
This file retains references, books, tags, statistics, and review navigation.
"""

from .catalog import STATUSES
from .models import Book, Lexeme, Tag
from .query_detail import detail, source_readings
from .query_helpers import LEXICON, legacy_rows, one, paginate, tags_for_senses, book_reference_table
from .query_search import search, summaries


def _check_entry_exists(word_id: int) -> None:
    if (
        not Lexeme.objects.using(LEXICON)
        .filter(pk=word_id)
        .exclude(human_status="hidden")
        .exists()
    ):
        raise LookupError("Entry not found")


def references(
    word_id: int,
    page: int = 1,
    size: int = 40,
    book_id: int | None = None,
    pdf_page: int | None = None,
) -> dict:
    _check_entry_exists(word_id)
    conditions = ["lp.lexeme_id=%s"]
    arguments = [word_id]
    if book_id:
        conditions.append("p.book_id=%s")
        arguments.append(book_id)
    if pdf_page:
        conditions.append("p.pdf_page=%s")
        arguments.append(pdf_page)

    rows = legacy_rows(
        """SELECT b.id book_id, b.title, b.edition, p.id page_id, p.pdf_page,
                  p.printed_page, lp.surface, lp.context, lp.count
           FROM lexeme_pages lp
           JOIN pages p ON p.id = lp.page_id
           JOIN books b ON b.id = p.book_id WHERE """
        + " AND ".join(conditions)
        + " ORDER BY b.title, b.id, p.pdf_page, lp.surface",
        arguments,
    )
    result = paginate(rows, page, size)
    source_readings(result["items"])
    return result


def reference_pages(word_id: int, page: int = 1, size: int = 60) -> dict:
    _check_entry_exists(word_id)
    table = book_reference_table()
    derived = ("MIN(CASE WHEN lp.kind='derived' THEN 1 ELSE 0 END)"
               if table != "lexeme_pages" else "0")
    rows = legacy_rows(
        f"""SELECT b.id book_id, b.title, b.edition, p.id page_id, p.pdf_page,
                  p.printed_page, (SELECT COUNT(*) FROM lexeme_pages e
                    WHERE e.lexeme_id=lp.lexeme_id AND e.page_id=p.id) occurrence_count,
                  GROUP_CONCAT(DISTINCT lp.surface) AS matched_forms, {derived} derived_only
           FROM {table} lp
           JOIN pages p ON p.id = lp.page_id
           JOIN books b ON b.id = p.book_id
           WHERE lp.lexeme_id=%s GROUP BY p.id
           ORDER BY b.title, b.id, p.pdf_page""",
        [word_id],
    )
    return paginate(rows, page, size)


def books() -> list[dict]:
    counts = {
        row["book_id"]: row["n"]
        for row in legacy_rows("SELECT book_id, COUNT(*) n FROM pages GROUP BY book_id")
    }
    return [
        {
            "id": book.id,
            "title": book.title,
            "edition": book.edition,
            "page_count": counts.get(book.id, 0),
        }
        for book in Book.objects.using(LEXICON).order_by("title", "edition", "id")
    ]


def tags() -> list[dict]:
    counts = {row["id"]: row for row in legacy_rows("""SELECT t.id,
                      COUNT(DISTINCT CASE WHEN l.id IS NOT NULL THEN s.lexeme_id END) word_count,
                      COUNT(CASE WHEN l.id IS NOT NULL THEN st.sense_id END) sense_count
               FROM tags t
               LEFT JOIN sense_tags st ON st.tag_id=t.id
               LEFT JOIN senses s ON s.id=st.sense_id AND s.active=1
               LEFT JOIN lexemes l ON l.id=s.lexeme_id AND l.human_status!='hidden'
               GROUP BY t.id""")}
    return [
        {
            "id": tag.id,
            "name": tag.name,
            "category": tag.category,
            "word_count": counts[tag.id]["word_count"],
            "sense_count": counts[tag.id]["sense_count"],
        }
        for tag in Tag.objects.using(LEXICON).order_by("category", "name")
    ]


def stats() -> dict:
    tables = ("books", "pages")
    counts = {table: one(f"SELECT COUNT(*) n FROM {table}")["n"] for table in tables}
    counts["lexemes"] = one(
        "SELECT COUNT(*) n FROM lexemes WHERE human_status!='hidden'"
    )["n"]
    counts["senses"] = one(
        "SELECT COUNT(*) n FROM senses s JOIN lexemes l ON l.id=s.lexeme_id WHERE s.active=1 AND l.human_status!='hidden'"
    )["n"]
    for table in ("examples", "patterns"):
        counts[table] = one(
            f"SELECT COUNT(*) n FROM {table} r JOIN senses s ON s.id=r.sense_id JOIN lexemes l ON l.id=s.lexeme_id WHERE r.active=1 AND s.active=1 AND l.human_status!='hidden'"
        )["n"]
    return {
        "counts": counts,
        "entry_types": {
            row["entry_type"]: row["n"]
            for row in legacy_rows(
                "SELECT entry_type, COUNT(*) AS n FROM lexemes "
                "WHERE human_status!='hidden' GROUP BY entry_type"
            )
        },
        "word_status": {
            row["human_status"]: row["n"]
            for row in legacy_rows(
                "SELECT human_status, COUNT(*) n FROM lexemes WHERE human_status!='hidden' GROUP BY human_status"
            )
        },
        "review_status": {
            row["status"]: row["n"]
            for row in legacy_rows(
                "SELECT status, COUNT(*) n FROM reviews GROUP BY status"
            )
        },
    }


def next_review(status: str = "unreviewed", after: int = 0) -> dict:
    if status not in ((STATUSES - {"hidden"}) | {"all"}):
        raise ValueError("Invalid review status")

    queryset = Lexeme.objects.using(LEXICON).exclude(human_status="hidden")
    if status != "all":
        queryset = queryset.filter(human_status=status)
    total = queryset.count()
    entry = queryset.filter(id__gt=after).order_by("id").first()
    if entry is None:
        entry = queryset.order_by("id").first()
    if entry is None:
        return {"word": None, "total": total, "sources": []}

    return {
        "word": {
            "id": entry.id,
            "lemma": entry.lemma,
            "pos": entry.pos,
            "human_status": entry.human_status,
        },
        "total": total,
        "sources": detail(entry.id)["sources"],
    }
