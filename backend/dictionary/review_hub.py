"""Read-only, permission-scoped exception inbox counts.

Counts reflect open *human* decisions, not all imported words or unverified
automatic operations. The UI can embed existing purpose-built editors under
one navigation entry without weakening their individual authorization.
"""
from __future__ import annotations

from django.db import connections
from .query_helpers import LEXICON, legacy_rows

def _has(name: str) -> bool:
    with connections[LEXICON].cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=%s", [name]
        )
        return cursor.fetchone() is not None

def summary(*, can_review: bool, can_edit: bool) -> dict:
    categories = []
    if can_review:
        rows = legacy_rows(
            """SELECT human_status,COUNT(*) n FROM lexemes
               WHERE entry_type IN ('word','abbreviation','expression')
                 AND human_status IN ('unreviewed','followup')
               GROUP BY human_status"""
        )
        counts = {row["human_status"]: row["n"] for row in rows}
        categories.append({
            "id": "lexemes", "label": "Vocabulary",
            "pending": counts.get("unreviewed", 0),
            "deferred": counts.get("followup", 0),
            "available": True,
        })
        if _has("constructions"):
            rows = legacy_rows(
                """SELECT human_status,COUNT(*) n FROM constructions
                   WHERE human_status IN ('unreviewed','followup')
                   GROUP BY human_status"""
            )
            counts = {r["human_status"]: r["n"] for r in rows}
        else:
            counts = {}
        categories.append({
            "id": "constructions", "label": "Constructions",
            "pending": counts.get("unreviewed", 0),
            "deferred": counts.get("followup", 0),
            "available": _has("constructions"),
        })
    if can_edit:
        forms = {row["status"]: row["n"] for row in legacy_rows(
            "SELECT status, COUNT(*) AS n FROM reviews GROUP BY status"
        )}
        categories.append({
            "id": "ocr", "label": "OCR form exceptions",
            "pending": forms.get("needs_review", 0),
            "deferred": 0, "available": True,
        })
        if _has("pronunciation_review_queue") and _has("lexeme_pronunciations"):
            rows = legacy_rows(
                """SELECT COUNT(*) AS pending,
                    SUM(CASE WHEN q.lexeme_id IS NOT NULL THEN 1 ELSE 0 END) AS deferred
                   FROM lexemes l
                   LEFT JOIN pronunciation_review_queue q ON q.lexeme_id=l.id
                   WHERE l.entry_type IN ('word','abbreviation')
                     AND l.human_status!='hidden'
                     AND NOT EXISTS (
                       SELECT 1 FROM lexeme_pronunciations p
                       WHERE p.lexeme_id=l.id
                       AND p.verification IN ('verified','source_backed')
                     )"""
            )[0]
            total, deferred = rows["pending"] or 0, rows["deferred"] or 0
        else:
            total, deferred = 0, 0
        categories.append({
            "id": "pronunciations", "label": "Stress and ё",
            "pending": total - deferred, "deferred": deferred,
            "available": _has("pronunciation_review_queue"),
        })
        if _has("sense_cleanup_items"):
            counts = {row["status"]: row["n"] for row in legacy_rows(
                """SELECT status,COUNT(*) n FROM sense_cleanup_items
                   WHERE status IN ('pending','deferred') GROUP BY status"""
            )}
        else:
            counts = {}
        categories.append({
            "id": "meanings", "label": "Meaning conflicts",
            "pending": counts.get("pending", 0), "deferred": counts.get("deferred", 0),
            "available": _has("sense_cleanup_items"),
        })
        if _has("relationship_review_items"):
            from .relationship_review import counts as relationship_counts
            counts = relationship_counts()
        else:
            counts = {}
        categories.append({
            "id": "relationships", "label": "Relationships",
            "pending": counts.get("pending", 0), "deferred": counts.get("deferred", 0),
            "available": _has("relationship_review_items"),
        })
        counts = {row["review_status"]: row["n"] for row in legacy_rows(
            "SELECT review_status,COUNT(*) n FROM paronym_review_items GROUP BY review_status"
        )} if _has("paronym_review_items") else {}
        categories.append({
            "id": "paronyms", "label": "Paronyms",
            "pending": counts.get("pending", 0), "deferred": counts.get("deferred", 0),
            "available": _has("paronym_review_items"),
        })
    if can_edit and _has("book_reference_review"):
        from lexicon_core import reference_review
        counts = reference_review.counts(connections[LEXICON].connection)
        categories.append({
            "id": "references", "label": "Book references",
            "pending": counts.get("pending", 0), "deferred": counts.get("deferred", 0),
            "available": True,
        })
    if can_edit and _has("family_review_items"):
        from .family_api import review_counts
        connection = connections[LEXICON]
        connection.ensure_connection()
        counts = review_counts(connection.connection)
        categories.append({
            "id": "families", "label": "Word families",
            "pending": counts.get("pending", 0), "deferred": counts.get("deferred", 0),
            "available": True,
        })
    return {
        "categories": categories,
        "pending": sum(row["pending"] for row in categories),
        "deferred": sum(row["deferred"] for row in categories),
        "note": "Counts are by review category; a word can appear in more than one type until those decisions are independently resolved.",
    }
