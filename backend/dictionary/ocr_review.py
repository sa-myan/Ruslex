"""Human review of ambiguous OCR surface forms after book promotion.

Only choices present in the stored morphological analyses can be admitted.
Uncertain forms remain source-backed review records; this endpoint never
accepts invented headwords or overwrites existing lexeme content.
"""

from __future__ import annotations

import json

from django.db import connections, transaction
from lexicon_core import lexical, repair

from .query_helpers import LEXICON, legacy_rows
from .services import BadRequest
from .validation import identity


def counts() -> dict:
    return {
        row["status"]: row["n"]
        for row in legacy_rows(
            "SELECT status, COUNT(*) AS n FROM reviews GROUP BY status"
        )
    }


def next_review(queue: str = "pending", after: int = 0) -> dict:
    groups = {
        "pending": ("needs_review",),
        "done": ("admitted", "excluded"),
    }
    if queue not in groups or type(after) is not int or after < 0:
        raise BadRequest("Invalid OCR review queue or cursor")
    statuses = groups[queue]
    slots = ",".join("%s" for _ in statuses)
    sql = (
        "SELECT r.id,r.surface,r.analyses_json,r.status,r.reason,r.model,"
        "b.title AS book_title,b.edition AS book_edition,r.book_id "
        "FROM reviews r JOIN books b ON b.id=r.book_id "
        f"WHERE r.status IN ({slots})"
    )
    rows = legacy_rows(sql + " AND r.id>%s ORDER BY r.id LIMIT 1", [*statuses, after])
    # Cursor wrap is intentional so skipping can cycle through proposals.
    if not rows:
        rows = legacy_rows(sql + " ORDER BY r.id LIMIT 1", list(statuses))
    item = rows[0] if rows else None
    if item:
        item["analyses"] = json.loads(item.pop("analyses_json"))
        pages = legacy_rows(
            """SELECT p.id AS page_id,p.pdf_page,p.printed_page,sp.context
               FROM surface_pages sp JOIN pages p ON p.id=sp.page_id
               WHERE p.book_id=%s AND sp.surface=%s
               ORDER BY p.pdf_page LIMIT 3""",
            [item["book_id"], item["surface"]],
        )
        item["evidence"] = pages
        del item["book_id"]
    totals = counts()
    return {
        "item": item,
        "counts": totals,
        "total": sum(totals.get(status, 0) for status in statuses),
    }


def _selected_identity(analyses: object, index: object) -> dict:
    if (
        type(index) is not int
        or not isinstance(analyses, list)
        or not 0 <= index < len(analyses)
    ):
        raise BadRequest("Choose one of the recorded analyses")
    choice = analyses[index]
    if not isinstance(choice, dict):
        raise BadRequest("Invalid recorded morphology")
    pos = choice.get("pos")
    if pos in {"PRTF", "PRTS", "GRND"}:
        raise BadRequest("Participles and gerunds must be reviewed as verb forms")
    try:
        proposed = identity(
            {
                "lemma": choice["lemma"],
                "pos": pos,
                "entry_type": choice.get("entry_type", "word"),
            }
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise BadRequest("Selected analysis cannot create a canonical lexeme") from exc
    # A canonical headword may not be a standalone short/participle form
    # unless the reviewer edits it through the normal entry editor.
    return proposed


@transaction.atomic(using=LEXICON)
def decide(
    review_id: int,
    action: object,
    analysis_index: object = None,
    note: object = "",
    manual_identity: object = None,
) -> dict:
    if type(review_id) is not int or review_id < 1:
        raise BadRequest("Invalid OCR review ID")
    if action not in {"admit", "exclude"}:
        raise BadRequest("Invalid OCR review action")
    if not isinstance(note, str) or len(note) > 1000:
        raise BadRequest("Review note must be up to 1000 characters")
    with connections[LEXICON].cursor() as cur:
        cur.execute(
            """SELECT book_id,surface,analyses_json,status,reason
               FROM reviews WHERE id=%s""",
            [review_id],
        )
        record = cur.fetchone()
        if not record:
            raise BadRequest("OCR review no longer exists")
        book_id, surface, raw, status, reason = record
        if status != "needs_review":
            raise BadRequest("OCR review was already decided")
        chosen = None
        if action == "admit":
            if manual_identity is not None:
                if analysis_index is not None or not isinstance(manual_identity, dict):
                    raise BadRequest("Select one identity source")
                if set(manual_identity) != {"lemma", "pos", "entry_type"}:
                    raise BadRequest(
                        "Manual identity requires lemma, POS and entry type"
                    )
                if manual_identity["pos"] in {"PRTF", "PRTS", "GRND"}:
                    raise BadRequest("Use canonical verb identity for participles")
                try:
                    chosen = identity(manual_identity)
                except (TypeError, ValueError, KeyError) as exc:
                    raise BadRequest("Invalid manual dictionary identity") from exc
            else:
                try:
                    analyses = json.loads(raw)
                except (TypeError, ValueError) as exc:
                    raise BadRequest("Invalid stored morphological analyses") from exc
                chosen = _selected_identity(analyses, analysis_index)
                if chosen["lemma"] in lexical.REVIEW_SPELLINGS:
                    raise BadRequest("Check the source spelling and supply the correct headword manually")
            conn = connections[LEXICON]
            conn.ensure_connection()
            if repair.suppressed(conn.connection, chosen["lemma"], chosen["pos"]):
                raise BadRequest(
                    "This identity was deleted; restore it through Undo first"
                )
            cur.execute(
                """SELECT id,entry_type,human_status FROM lexemes
                   WHERE lemma=%s AND pos=%s""",
                [chosen["lemma"], chosen["pos"]],
            )
            existing = cur.fetchone()
            if existing:
                lexeme_id, kind, human_status = existing
                if kind != chosen["entry_type"] or human_status == "hidden":
                    raise BadRequest("Existing entry conflicts with this analysis")
            else:
                cur.execute(
                    """INSERT INTO lexemes(lemma,pos,entry_type,human_status)
                       VALUES(%s,%s,%s,'unreviewed')""",
                    [chosen["lemma"], chosen["pos"], chosen["entry_type"]],
                )
                lexeme_id = cur.lastrowid
            cur.execute(
                """SELECT p.id,sp.context,sp.count
                   FROM surface_pages sp JOIN pages p ON p.id=sp.page_id
                   WHERE p.book_id=%s AND sp.surface=%s""",
                [book_id, surface],
            )
            sources = cur.fetchall()
            if not sources:
                raise BadRequest("OCR form has no matching textbook evidence")
            for page_id, context, frequency in sources:
                table = (
                    "_rx_evidence_candidates"
                    if repair.installed(conn.connection)
                    else "lexeme_pages"
                )
                cur.execute(
                    f"""INSERT OR IGNORE INTO {table}
                       (lexeme_id,page_id,surface,context,count)
                       VALUES(%s,%s,%s,%s,%s)""",
                    [lexeme_id, page_id, surface, context, frequency],
                )
        outcome = "admitted" if action == "admit" else "excluded"
        details = f"Manual {action}" + (f": {note.strip()}" if note.strip() else "")
        new_reason = (str(reason or "")[:800] + "\n" + details)[:1200]
        entries = (
            [chosen["lemma"], chosen["pos"], chosen["entry_type"]] if chosen else None
        )
        cur.execute(
            """UPDATE reviews SET status=%s,entries_json=%s,reason=%s,
                      updated_at=CURRENT_TIMESTAMP WHERE id=%s""",
            [
                outcome,
                json.dumps([entries], ensure_ascii=False) if entries else "[]",
                new_reason,
                review_id,
            ],
        )
    return {
        "id": review_id,
        "status": outcome,
        "lexeme_id": lexeme_id if chosen else None,
    }
