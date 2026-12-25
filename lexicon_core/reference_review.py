"""Private, passage-based membership review. No changes to textbook examples."""

import json
import re
import unicodedata

from . import book_refs, repair

TABLE = "book_reference_review"
HUMAN = "human:book-reference"


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS book_reference_review(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lexeme_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
        page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        surface TEXT NOT NULL, snapshot TEXT NOT NULL, passages TEXT NOT NULL,
        reason TEXT NOT NULL, priority INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN ('pending','deferred','approved','rejected','stale')),
        actor TEXT NOT NULL DEFAULT '', decided_at TEXT NOT NULL DEFAULT '',
        UNIQUE(lexeme_id,page_id,surface,snapshot))""")
    db.execute("""CREATE INDEX IF NOT EXISTS book_reference_queue
                  ON book_reference_review(status,lexeme_id,page_id)""")
    db.execute("""CREATE TABLE IF NOT EXISTS book_reference_no_hits(
        lexeme_id INTEGER PRIMARY KEY REFERENCES lexemes(id) ON DELETE CASCADE,
        lemma TEXT NOT NULL, pos TEXT NOT NULL, entry_type TEXT NOT NULL,
        page_count INTEGER NOT NULL)""")
    # A human can resolve an uncertain membership check. Explicit negative
    # decisions and all other publication guards still take precedence.
    book_refs.refresh_occurrences(db)


def normalize(value):
    text = (
        unicodedata.normalize("NFC", book_refs.ocr_stress(value))
        .lower()
        .replace("‑", "-")
    )
    return " ".join(text.replace("\u0301", "").replace("\u0300", "").split())


TEACHING_FORMAT = re.compile(
    r"\b(?:pronunciation (?:example|drill|exercise|list)|"
    r"stress (?:drill|exercise|list)|form drill|(?:inflection|conjugation|declension) (?:drill|exercise|table)|"
    r"list of (?:inflected )?forms)\b"
)
EXAMPLE_LIMITATION = re.compile(
    r"\b(?:does not illustrate|no (?:use|usage|context|contextual|subject|sentence|example)|"
    r"without (?:a |any )?(?:use|usage|context|sentence|example))\b"
)
LEXICAL_REJECTION = re.compile(
    r"\b(?:homograph|ambiguous|proper name|personal name|person['’]s name|surname|"
    r"title|program|programme|demonstrative|different (?:word|lexeme|lemma|meaning|sense|part of speech)|"
    r"wrong|incorrect|ocr|typo|unrelated|absent|no (?:occurrence|match)|"
    r"not as|not (?:the|this) (?:word|lexeme|lemma|intended|noun|verb|adjective|adverb)|"
    r"does not (?:mean|refer to|identify|establish|distinguish))\b"
)


def conflicts(history):
    return [r for r in history if r["blocks"] and not example_only(r)]


# Restricted to an explicit positive statement about the sense and a separate
# complaint about example quality. Never infer a gloss from an old removal.
_GLOSS_OBJECTION = re.compile(
    r"(?:the )?(?:gloss(?:ary)?|translation) (?:gives|confirms|identifies|establishes|shows) "
    r"(?:the )?(?:(?P<label>[a-z-]+) )?(?:sense|meaning),? but "
    r"(?:(?:(?:the )?(?:page|exercise|text) (?:gives|provides|has|contains) )?no "
    r"(?:contextual )?(?:example|sentence)(?: of [a-z -]+)?|"
    r"(?:the )?sentence(?: about [a-z -]+)? leaves the (?:adjective|verb|noun|word) blank)\.?"
)


def acknowledged_gloss(row, gloss):
    text = " ".join(row["reason"].casefold().split())
    match = _GLOSS_OBJECTION.fullmatch(text)
    return (
        row["decision"] == "remove"
        and bool(row["model"].strip())
        and not row["model"].strip().casefold().startswith(("human", "manual", "editor"))
        and not LEXICAL_REJECTION.search(text)
        and bool(
            match
            and match["label"]
            in (
                None,
                "intended",
                "correct",
                "listed",
                gloss.casefold().removeprefix("to "),
            )
        )
    )


def example_only(row):
    reason = row["reason"].lower()
    return (
        row["decision"] == "remove"
        and bool(row["model"].strip())
        and not row["model"].strip().casefold().startswith(("human", "manual", "editor"))
        and not LEXICAL_REJECTION.search(reason)
        and bool(EXAMPLE_LIMITATION.search(reason))
    )


def history(db, wid, pid, surface):
    rows = repair.rows(
        db,
        """SELECT surface,decision,reason,model,blocks,fingerprint
        FROM lexeme_book_prior WHERE lexeme_id=? AND page_id=?
        UNION ALL SELECT surface,decision,reason,model,decision='rejected',revision
        FROM lexeme_book_checks WHERE lexeme_id=? AND page_id=?
        ORDER BY 1,2,3,4,5,6""",
        (wid, pid, wid, pid),
    )
    return [r for r in rows if normalize(r["surface"]) == surface]


def snapshot(item, page_meta, prior):
    return repair.fingerprint([book_refs.revision(item), page_meta, prior])


# Membership and example quality are separate decisions. Only the dedicated
# editor card can supersede an old example removal, never a rejected link.
EDITOR_PREFIX = "membership:"


def can_reconsider(prior):
    return all(r["decision"] == "remove" for r in conflicts(prior))


def editor_snapshot(revision, quotes):
    return EDITOR_PREFIX + repair.fingerprint([revision, quotes])


def current_card(row, prior, revision):
    if row["snapshot"].startswith(EDITOR_PREFIX):
        return can_reconsider(prior) and row["snapshot"] == editor_snapshot(
            revision, json.loads(row["passages"])
        )
    return revision == row["snapshot"] and not conflicts(prior)


# Count one unresolved question per entry and book. A confirmation via any
# route retires every alternative for that pair without deleting their history.
OPEN = """WITH confirmed AS MATERIALIZED (
    SELECT DISTINCT o.lexeme_id,p.book_id FROM lexeme_book_occurrences o
    JOIN pages p ON p.id=o.page_id
), available AS (
    SELECT r.id,r.lexeme_id,r.status,r.priority,p.book_id FROM book_reference_review r
    JOIN pages p ON p.id=r.page_id JOIN lexemes l ON l.id=r.lexeme_id
    LEFT JOIN confirmed c ON c.lexeme_id=r.lexeme_id AND c.book_id=p.book_id
    WHERE r.status IN ('pending','deferred') AND l.human_status!='hidden'
      AND c.lexeme_id IS NULL
), groups AS (
    SELECT lexeme_id,book_id,MIN(id) cursor,
           CASE WHEN MAX(status='pending') THEN 'pending' ELSE 'deferred' END queue
    FROM available GROUP BY lexeme_id,book_id
) """


NO_HITS = """SELECT h.lexeme_id FROM book_reference_no_hits h JOIN lexemes l ON l.id=h.lexeme_id
    WHERE h.lemma=l.lemma AND h.pos=l.pos AND h.entry_type=l.entry_type
      AND h.page_count=(SELECT COUNT(*) FROM pages)
      AND NOT EXISTS (SELECT 1 FROM lexeme_book_occurrences o WHERE o.lexeme_id=h.lexeme_id)"""


def counts(db):
    return dict(db.execute(OPEN + "SELECT queue,COUNT(*) FROM groups GROUP BY queue"))


def source(db, row):
    wid, pid, surface = row["lexeme_id"], row["page_id"], row["surface"]
    word = repair.rows(
        db,
        "SELECT id,lemma,pos,entry_type FROM lexemes WHERE id=? AND human_status!='hidden'",
        (wid,),
    )[0]
    meanings = repair.rows(
        db,
        "SELECT id,meaning,description FROM senses WHERE lexeme_id=? AND active=1 ORDER BY id",
        (wid,),
    )
    meta = repair.rows(
        db,
        """SELECT p.book_id,p.pdf_page,p.printed_page,b.title,b.edition,p.markdown
        FROM pages p JOIN books b ON b.id=p.book_id WHERE p.id=?""",
        (pid,),
    )[0]
    item = {
        "word": word,
        "meanings": meanings,
        "page": meta.pop("markdown"),
        "link": {"lexeme_id": wid, "page_id": pid, "surface": surface},
    }
    prior = history(db, wid, pid, surface)
    return item, meta, prior, snapshot(item, meta, prior)


def next_item(db, queue, after, offset=0):
    if (
        queue not in ("pending", "deferred")
        or min(after, offset) < 0
        or max(after, offset) >= 2**63
    ):
        raise ValueError("Invalid book reference cursor")
    found = repair.rows(
        db,
        OPEN + """SELECT r.*,g.cursor,COUNT(*) OVER () alternatives
        FROM available a JOIN groups g USING(lexeme_id,book_id) JOIN book_reference_review r ON r.id=a.id
        WHERE g.cursor=(SELECT cursor FROM groups WHERE queue=? ORDER BY cursor<=?,cursor LIMIT 1)
        ORDER BY a.status='deferred',a.priority,a.id LIMIT 1 OFFSET ?""",
        (queue, after, offset),
    )
    if not found:
        return None
    row = found[0]
    item, meta, prior, revision = source(db, row)
    return {
        **row,
        **meta,
        **item["word"],
        "id": row["id"],
        "meanings": item["meanings"],
        "passages": json.loads(row["passages"]),
        "prior": [r["reason"] for r in prior],
        "stale": not current_card(row, prior, revision),
    }


def decide(db, review_id, payload, actor):
    """Caller holds a write transaction. Never accept client-provided OCR."""
    action = payload.get("action")
    if action not in ("approve", "reject", "defer"):
        raise ValueError("Invalid reference decision")
    found = repair.rows(
        db,
        OPEN
        + "SELECT * FROM book_reference_review WHERE id=? AND id IN (SELECT id FROM available)",
        (review_id,),
    )
    if not found:
        raise ValueError("This reference was already resolved. Refresh the queue.")
    row = found[0]
    item, meta, prior, revision = source(db, row)
    if (
        not current_card(row, prior, revision)
        or row["snapshot"] != payload.get("snapshot")
        or row["status"] != payload.get("status")
    ):
        raise ValueError("Source or decision changed. Refresh the queue or rescan.")
    wid, pid, surface = row["lexeme_id"], row["page_id"], row["surface"]
    if action == "defer":
        db.execute(
            """UPDATE book_reference_review SET status='deferred',actor=?,decided_at=?
              WHERE lexeme_id=? AND page_id IN (SELECT id FROM pages WHERE book_id=?)
                AND status='pending'""",
            (actor, repair.now(), wid, meta["book_id"]),
        )
        return {"status": "deferred"}
    approved = action == "approve"
    excerpt = ""
    if approved:
        passages = json.loads(row["passages"])
        index = payload.get("passage")
        if type(index) is not int or not 0 <= index < len(passages):
            raise ValueError("Select a source passage")
        excerpt = passages[index]
        for r in prior:
            if r["blocks"] and (
                example_only(r) or row["snapshot"].startswith(EDITOR_PREFIX)
            ):
                db.execute(
                    """UPDATE lexeme_book_prior SET blocks=0 WHERE lexeme_id=? AND page_id=?
                    AND surface=? AND fingerprint=? AND decision=? AND reason=? AND model=?""",
                    (
                        wid,
                        pid,
                        r["surface"],
                        r["fingerprint"],
                        r["decision"],
                        r["reason"],
                        r["model"],
                    ),
                )
    check = book_refs.check_row(
        item,
        {
            "decision": "present" if approved else "rejected",
            "confidence": "high",
            "excerpt": excerpt,
            "reason": "Editor reviewed textbook membership.",
        },
        HUMAN,
    )
    db.execute(
        "INSERT INTO lexeme_book_checks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", check
    )
    if (
        approved
        and not db.execute(
            """SELECT 1 FROM lexeme_book_occurrences
              WHERE lexeme_id=? AND page_id=? AND surface=?""",
            (wid, pid, surface),
        ).fetchone()
    ):
        raise ValueError("Conflicting decision prevented publication")
    status = "approved" if approved else "rejected"
    db.execute(
        "UPDATE book_reference_review SET status=?,actor=?,decided_at=? WHERE id=?",
        (status, actor, repair.now(), review_id),
    )
    return {"status": status}
