"""Recover page provenance from already promoted immutable book candidates.

No AI calls. Do not restore discarded evidence. Check book, page text and
entry identity before reading historical associations from a workspace.
"""

import json
from pathlib import Path

from lexicon_core import book_refs
from .storage import read_database, write_database
from .pronunciations import _backup, _check


def _collect(db, work_root):
    if not book_refs.has_table(db):
        raise RuntimeError("Deploy the book reference schema upgrade first")
    live_words = {
        row[0]: tuple(row[1:])
        for row in db.execute(
            "SELECT id,lemma,pos,entry_type FROM lexemes WHERE human_status!='hidden'"
        )
    }
    live_pages = {
        row[0]: tuple(row[1:])
        for row in db.execute(
            """SELECT p.id,b.title,b.edition,p.pdf_page,p.printed_page,p.markdown
        FROM pages p JOIN books b ON b.id=p.book_id"""
        )
    }
    existing = {
        tuple(row)
        for row in db.execute(
            "SELECT lexeme_id,page_id,surface,kind FROM lexeme_book_refs"
        )
    }
    refs = set()
    priors = set()
    sources = []
    for work in sorted(work_root.iterdir()):
        promotion, candidate, settings = (
            work / x
            for x in ("promotion.json", "candidate.db", "book-run-settings.json")
        )
        if not all(p.is_file() for p in (promotion, candidate, settings)):
            continue
        receipt = json.loads(promotion.read_text())
        if not receipt.get("promoted") and receipt.get("reason") != "no new data":
            continue
        book = json.loads(settings.read_text())["book"]
        accepted = set()
        skipped = set()
        with read_database(candidate) as old:
            pages = {
                r[0]
                for r in old.execute(
                    """SELECT p.id,b.title,b.edition,p.pdf_page,p.printed_page,p.markdown
                FROM pages p JOIN books b ON b.id=p.book_id WHERE b.title=?""",
                    (book,),
                )
                if live_pages.get(r[0]) == tuple(r[1:])
            }
            words = {
                r[0]
                for r in old.execute(
                    "SELECT id,lemma,pos,entry_type FROM lexemes WHERE human_status!='hidden'"
                )
                if live_words.get(r[0]) == tuple(r[1:])
            }
            for table in (
                "lexeme_pages",
                "_rx_evidence",
                "_rx_evidence_candidates",
                book_refs.TABLE,
            ):
                if not book_refs.has_table(old, table):
                    continue
                extra = " AND r.kind='import'" if table == book_refs.TABLE else ""
                for wid, pid, surface in old.execute(
                    f"""SELECT r.lexeme_id,r.page_id,r.surface
                    FROM {table} r JOIN pages p ON p.id=r.page_id JOIN books b ON b.id=p.book_id
                    WHERE b.title=?{extra}""",
                    (book,),
                ):
                    key = (wid, pid, surface, "import")
                    if pid in pages and wid in words:
                        accepted.add(key)
                    else:
                        skipped.add(key)
            if book_refs.has_table(old, "_rx_evidence"):
                for wid, pid, surface, fingerprint, decision, reason, model in old.execute(
                    "SELECT lexeme_id,page_id,surface,fingerprint,decision,reason,model FROM _rx_evidence"
                ):
                    if (wid, pid, surface, "import") in accepted:
                        priors.add(book_refs.prior_row((wid,pid,surface), fingerprint, decision, reason, model))
        refs.update(accepted)
        sources.append(
            {
                "workspace": work.name,
                "book": book,
                "matched_references": len(accepted),
                "missing_references": len(accepted - existing),
                "identity_or_page_conflicts_skipped": len(skipped),
            }
        )
    existing_priors = set(map(tuple, db.execute("SELECT * FROM lexeme_book_prior")))
    return refs - existing, priors - existing_priors, sources


def _coverage(db, root):
    report = book_refs.report(db)
    for book in report["books"]:
        params = (book["id"],)
        associated = dict(
            db.execute(
                """SELECT DISTINCT l.id,l.lemma || '/' || l.pos
            FROM lexemes l JOIN lexeme_book_occurrences r ON r.lexeme_id=l.id JOIN pages p ON p.id=r.page_id
            WHERE p.book_id=? AND l.entry_type='word' AND l.human_status!='hidden'""",
                params,
            )
        )
        # A family decision can be an abstention, not a family membership.
        # Do not mistake those deliberately reviewed words for skipped work.
        if book_refs.has_table(db, "family_review_items"):
            reviewed = {
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT lexeme_id FROM family_review_items"
                )
            }
            members = {
                r[0]
                for r in db.execute("SELECT DISTINCT lexeme_id FROM family_members")
            }
            book["words_without_saved_family_decision_or_membership"] = len(
                set(associated) - reviewed - members
            )
        relation_scopes = []
        for work in sorted(root.iterdir()):
            completion = work / "book_completion.json"
            frozen = work / "relationships" / "source.db"
            if (
                not completion.is_file()
                or not frozen.is_file()
                or not (work / "promotion.json").is_file()
            ):
                continue
            record = json.loads(completion.read_text())
            if record.get("book") != book["title"] or not record.get(
                "relationships_completed"
            ):
                continue
            with read_database(frozen) as old:
                scope = book_refs.table(old)
                scanned = dict(
                    old.execute(
                        f"""SELECT DISTINCT l.id,l.lemma || '/' || l.pos
                    FROM lexemes l JOIN {scope} r ON r.lexeme_id=l.id JOIN pages p ON p.id=r.page_id
                    JOIN books b ON b.id=p.book_id WHERE b.title=? AND l.entry_type='word'
                    AND l.human_status!='hidden'""",
                        (book["title"],),
                    )
                )
            relation_scopes.append(
                {
                    "workspace": work.name,
                    "current_words_not_in_original_relationship_scope": sum(
                        scanned.get(wid) != identity
                        for wid, identity in associated.items()
                    ),
                }
            )
        book["completed_relationship_scan_scopes"] = relation_scopes
        book["associated_words_without_family"] = (
            db.execute(
                """SELECT COUNT(DISTINCT l.id) FROM lexemes l
                JOIN lexeme_book_occurrences r ON r.lexeme_id=l.id JOIN pages p ON p.id=r.page_id
                WHERE p.book_id=? AND l.entry_type='word' AND NOT EXISTS(
                    SELECT 1 FROM family_members m WHERE m.lexeme_id=l.id)""",
                params,
            ).fetchone()[0]
            if book_refs.has_table(db, "family_members")
            else None
        )
        book["associated_words_without_reading"] = (
            db.execute(
                """SELECT COUNT(DISTINCT l.id) FROM lexemes l
                JOIN lexeme_book_occurrences r ON r.lexeme_id=l.id JOIN pages p ON p.id=r.page_id
                WHERE p.book_id=? AND l.entry_type IN ('word','abbreviation') AND NOT EXISTS(
                    SELECT 1 FROM lexeme_pronunciations pr WHERE pr.lexeme_id=l.id
                    AND pr.verification IN ('verified','source_backed'))""",
                params,
            ).fetchone()[0]
            if book_refs.has_table(db, "lexeme_pronunciations")
            else None
        )
    return report


def recover(live: Path, work_root: Path, backups: Path, *, confirmed=False):
    with read_database(live) as db:
        additions, priors, sources = _collect(db, work_root)
        before = _coverage(db, work_root)
    result = {
        "workspaces": sources,
        "additional_private_provenance_records": len(additions),
        "additional_import_references": len(additions),
        "additional_historical_decisions": len(priors),
        "coverage": before,
        "live_mutation": "none",
        "note": "Raw provenance and historical rejections are private. Only accepted evidence or a validated membership witness is public. Family/reading counts are diagnostic, not proof of missed AI calls.",
    }
    if not confirmed:
        return result
    backup = _backup(live, backups, "book-references")
    with write_database(live) as db:
        db.execute("BEGIN IMMEDIATE")
        current, current_priors, sources = _collect(db, work_root)
        if current != additions or current_priors != priors:
            raise RuntimeError(
                "Book references or source identities changed; run the preview again"
            )
        count = db.executemany(
            "INSERT OR IGNORE INTO lexeme_book_refs VALUES(?,?,?,?)", sorted(current)
        ).rowcount
        db.executemany("INSERT OR IGNORE INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)", sorted(current_priors))
        # Recover only exact, high-confidence old saved decisions, never a
        # rejected excerpt or a bare admission.
        from .book_membership import reuse
        reused = reuse(db, work_root)
        derived = book_refs.derived(db)
        _check(db)
        after = _coverage(db, work_root)
    return {
        **result,
        "import_references_added": count,
        "derived_private_provenance_added": derived,
        "derived_references_added": derived,
        "confirmed_from_saved_ai_without_new_calls": reused,
        "coverage": after,
        "backup": str(backup),
        "live_mutation": "backup_guarded_additive",
    }
