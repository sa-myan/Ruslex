"""Persistent book provenance, independent of curated textbook evidence.

A reference records *why a book is associated with an entry*, not proof that
the entry has a valid usage on the page. Only lexeme_pages proves that.
"""

import json

TABLE = "lexeme_book_refs"
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS lexeme_book_refs(
       lexeme_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
       page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
       surface TEXT NOT NULL,
       kind TEXT NOT NULL CHECK(kind IN ('import','derived')),
       PRIMARY KEY(lexeme_id,page_id,surface,kind))""",
    "CREATE INDEX IF NOT EXISTS lexeme_book_refs_page ON lexeme_book_refs(page_id,lexeme_id)",
    """CREATE TRIGGER IF NOT EXISTS book_ref_evidence AFTER INSERT ON lexeme_pages
       BEGIN INSERT OR IGNORE INTO lexeme_book_refs VALUES(NEW.lexeme_id,NEW.page_id,NEW.surface,'import'); END""",
    """CREATE TRIGGER IF NOT EXISTS book_ref_candidate AFTER INSERT ON _rx_evidence_candidates
       BEGIN INSERT OR IGNORE INTO lexeme_book_refs VALUES(NEW.lexeme_id,NEW.page_id,NEW.surface,'import'); END""",
)


def has_table(db, name=TABLE):
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    )


def table(db):
    """Old frozen workspaces keep their original selection and batch order."""
    return TABLE if has_table(db) else "lexeme_pages"


def derived(db):
    if not has_table(db):
        return 0
    changed = db.execute("""INSERT OR IGNORE INTO lexeme_book_refs
        SELECT c.word_id,r.page_id,c.surface,'derived'
        FROM expression_components c JOIN lexeme_book_refs r ON r.lexeme_id=c.expression_id
        WHERE r.kind='import'""").rowcount
    if has_table(db, "participial_links"):
        changed += db.execute("""INSERT OR IGNORE INTO lexeme_book_refs
            SELECT pl.verb_id,r.page_id,r.surface,'derived'
            FROM participial_links pl JOIN lexeme_book_refs r ON r.lexeme_id=pl.participle_id
            WHERE r.kind='import'""").rowcount
    return changed


def install(db):
    """Versioned, deterministic and additive. Never republish removed excerpts."""
    for sql in SCHEMA:
        db.execute(sql)
    imported = 0
    for name in ("lexeme_pages", "_rx_evidence_candidates", "_rx_evidence"):
        if not has_table(db, name):
            continue
        # Adjudications are deliberately retained even when an excerpt was
        # rejected; use them only as provenance, never as evidence.
        imported += db.execute(f"""INSERT OR IGNORE INTO lexeme_book_refs
            SELECT l.id,r.page_id,r.surface,'import' FROM {name} r
            JOIN lexemes l ON l.id=r.lexeme_id
            JOIN pages p ON p.id=r.page_id WHERE l.human_status!='hidden'""").rowcount
        if has_table(db, "lexeme_redirects"):
            imported += db.execute(f"""INSERT OR IGNORE INTO lexeme_book_refs
                SELECT l.id,r.page_id,r.surface,'import' FROM {name} r
                JOIN lexeme_redirects d ON d.old_id=r.lexeme_id
                JOIN lexemes l ON l.id=d.new_id JOIN pages p ON p.id=r.page_id
                WHERE l.human_status!='hidden'""").rowcount
    # Legacy quality removal records contain the exact old page and form.
    # Only quality-audit removals, not unrelated manual deletions.
    if has_table(db, "_rx_recovery"):
        for (raw,) in db.execute("""SELECT snapshot FROM _rx_recovery
                WHERE subject='lexeme_pages' AND actor='quality-audit'"""):
            for record in json.loads(raw).get("lexeme_pages", []):
                link = record["values"]
                imported += db.execute(
                    """INSERT OR IGNORE INTO lexeme_book_refs
                    SELECT l.id,p.id,?,'import' FROM lexemes l JOIN pages p ON p.id=?
                    WHERE l.id=COALESCE((SELECT new_id FROM lexeme_redirects WHERE old_id=?),?)
                    AND l.human_status!='hidden'""",
                    (
                        link["surface"],
                        link["page_id"],
                        link["lexeme_id"],
                        link["lexeme_id"],
                    ),
                ).rowcount
    # An admitted form is an association with the book, not a disambiguated
    # occurrence on every page. Match the saved identity, not bare spelling.
    words = {
        (lemma, pos): (wid, kind)
        for wid, lemma, pos, kind in db.execute(
            "SELECT id,lemma,pos,entry_type FROM lexemes WHERE human_status!='hidden'"
        )
    }
    aliases = {"INFN": "VERB", "VERB": "INFN", "PRON": "NPRO", "NPRO": "PRON"}
    pages = {}
    for book, surface, page in db.execute("""SELECT p.book_id,sp.surface,p.id
        FROM surface_pages sp JOIN pages p ON p.id=sp.page_id"""):
        pages.setdefault((book, surface), []).append(page)
    malformed = 0
    for book, surface, raw in db.execute(
        "SELECT book_id,surface,entries_json FROM reviews WHERE status='admitted'"
    ):
        try:
            entries = json.loads(raw)
        except (ValueError, TypeError):
            malformed += 1
            continue
        if not isinstance(entries, list):
            malformed += 1
            continue
        for entry in entries:
            if (
                not isinstance(entry, list)
                or len(entry) < 2
                or not all(isinstance(x, str) for x in entry[:2])
            ):
                malformed += 1
                continue
            lemma, pos = entry[:2]
            match = words.get((lemma, pos)) or words.get((lemma, aliases.get(pos)))
            if not match or (len(entry) >= 3 and entry[2] != match[1]):
                continue
            imported += db.executemany(
                "INSERT OR IGNORE INTO lexeme_book_refs VALUES(?,?,?,'import')",
                [(match[0], page, surface) for page in pages.get((book, surface), [])],
            ).rowcount
    return {
        "import_references_added": imported,
        "derived_references_added": derived(db),
        "malformed_admissions_skipped": malformed,
    }


def report(db):
    """Counts for filters and diagnostic followup, with no claim of exact corpus coverage."""
    if not has_table(db):
        raise RuntimeError("Deploy the book reference schema upgrade first")
    return {
        "books": [
            dict(
                zip(
                    (
                        "id",
                        "title",
                        "associated_entries",
                        "verified_entries",
                        "without_verified_evidence",
                    ),
                    row,
                )
            )
            for row in db.execute("""WITH associated AS (
                SELECT DISTINCT p.book_id,r.lexeme_id FROM lexeme_book_refs r JOIN pages p ON p.id=r.page_id
            ), verified AS (
                SELECT DISTINCT p.book_id,e.lexeme_id FROM lexeme_pages e JOIN pages p ON p.id=e.page_id
            )
            SELECT b.id,b.title,COUNT(a.lexeme_id),COUNT(v.lexeme_id),COUNT(a.lexeme_id)-COUNT(v.lexeme_id)
            FROM books b LEFT JOIN associated a ON a.book_id=b.id
            LEFT JOIN verified v ON v.book_id=a.book_id AND v.lexeme_id=a.lexeme_id
            GROUP BY b.id ORDER BY b.id""")
        ],
        "entries_without_book_association": db.execute("""SELECT COUNT(*) FROM lexemes l
            WHERE l.human_status!='hidden' AND NOT EXISTS(
            SELECT 1 FROM lexeme_book_refs r WHERE r.lexeme_id=l.id)""").fetchone()[0],
    }
