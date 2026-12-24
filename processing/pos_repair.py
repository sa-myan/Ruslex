"""Guarded POS repair for legacy infinitives misclassified as participles.

Corrections are transacted under an online backup. No existing lexeme/sense/
pronunciation is deleted. On a duplicate canonical lemma, content is COPIED
to the real verb entry and the legacy record is removed with recovery/redirect. Historical pre-upgrade snapshots retain their old archive representation.
Ambiguous links, additional foreign-key dependents or incompatible metadata
block the proposed action. This is intentionally not a general-purpose merger.
"""

from __future__ import annotations

from lexicon_core import repair

from collections import Counter
from pathlib import Path

from .lexical_pos import SHORT_ONLY_ADJECTIVES, is_infinitive_shape
from .pronunciations import _backup, _check
from .storage import read_database, write_database

BAD_VERB_POS = {"PRTF", "PRTS", "GRND"}

# Optional tables in older Ruslex snapshots are deliberately supported.
ALLOWED_REFERENCES = {
    "senses",
    "lexeme_pages",
    "lexeme_book_refs",
    "lexeme_pronunciations",
    "lexeme_forms",
    "external_links",
    "pronunciation_review_candidates",
    "expression_components",
}
# The source must not be referenced by a relation, expression component,
# pronunciation queue, construction link or other independent entity.
# Those cases are left for deliberate manual repair instead.
_BLOCK_ASSOCIATIONS = (
    ("lexeme_relations", "source_lexeme_id"),
    ("lexeme_relations", "target_lexeme_id"),
    ("expression_components", "expression_id"),
    ("participial_links", "participle_id"),
    ("participial_links", "verb_id"),
    ("participial_links", "full_participle_id"),
    ("construction_expression_links", "expression_id"),
    ("pronunciation_review_queue", "lexeme_id"),
)


def _tables(db) -> set[str]:
    return {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def _unexpected_references(db, tables: set[str], source_id: int) -> list[str]:
    problems = []
    for name in sorted(tables):
        if name.startswith("sqlite_"):
            continue
        for ref in db.execute(f'PRAGMA foreign_key_list("{name}")'):
            # columns: id,seq,table,from,to,on_update,on_delete,match
            if ref["table"] != "lexemes" or ref["to"] not in {"id", ""}:
                continue
            if name in ALLOWED_REFERENCES or (name, ref["from"]) in _BLOCK_ASSOCIATIONS:
                continue
            if db.execute(
                f'SELECT 1 FROM "{name}" WHERE "{ref["from"]}"=? LIMIT 1',
                (source_id,),
            ).fetchone():
                problems.append(f"unhandled_reference:{name}.{ref['from']}")
    return problems


def _candidate(row):
    if row["entry_type"] != "word" or row["human_status"] == "hidden":
        return None
    if row["pos"] in BAD_VERB_POS and is_infinitive_shape(row["lemma"]):
        return "VERB"
    if row["pos"] == "ADJF" and row["lemma"] in SHORT_ONLY_ADJECTIVES:
        return "ADJS"
    return None


def _proposals(db, *, book: str | None = None):
    tables = _tables(db)
    if book is not None:
        matched = db.execute(
            "SELECT id FROM books WHERE title=?",
            (book,),
        ).fetchall()
        if len(matched) != 1:
            raise ValueError(f"Expected one edition of {book!r}")
        rows = db.execute(
            """SELECT DISTINCT l.* FROM lexemes l
               JOIN lexeme_pages lp ON lp.lexeme_id=l.id
               JOIN pages p ON p.id=lp.page_id
               WHERE p.book_id=? ORDER BY l.id""",
            (matched[0][0],),
        )
    else:
        rows = db.execute("SELECT * FROM lexemes ORDER BY id")
    result = []
    for row in rows:
        pos = _candidate(row)
        if not pos:
            continue
        target = db.execute(
            "SELECT * FROM lexemes WHERE lemma=? AND pos=?",
            (row["lemma"], pos),
        ).fetchone()
        blockers = []
        if target:
            if target["entry_type"] != "word" or target["human_status"] == "hidden":
                blockers.append("target_unusable")
            if (
                row["aspect"] is not None
                and target["aspect"] is not None
                and row["aspect"] != target["aspect"]
            ):
                blockers.append("aspect_conflict")
            if (
                row["animacy"] is not None
                and target["animacy"] is not None
                and row["animacy"] != target["animacy"]
            ):
                blockers.append("animacy_conflict")
            for table, column in _BLOCK_ASSOCIATIONS:
                if (
                    table in tables
                    and db.execute(
                        f'SELECT 1 FROM "{table}" WHERE "{column}"=? LIMIT 1',
                        (row["id"],),
                    ).fetchone()
                ):
                    blockers.append(f"linked:{table}.{column}")
            if "lexeme_pronunciations" in tables:
                src_primary = {
                    r[0]
                    for r in db.execute(
                        """SELECT stressed FROM lexeme_pronunciations
                           WHERE lexeme_id=? AND is_primary=1""",
                        (row["id"],),
                    )
                }
                dst_primary = {
                    r[0]
                    for r in db.execute(
                        """SELECT stressed FROM lexeme_pronunciations
                           WHERE lexeme_id=? AND is_primary=1""",
                        (target["id"],),
                    )
                }
                if src_primary and dst_primary and src_primary != dst_primary:
                    blockers.append("conflicting_primary_pronunciations")
            if (
                "expression_components" in tables
                and db.execute(
                    "SELECT 1 FROM expression_components WHERE word_id=? AND expression_id=?",
                    (row["id"], target["id"]),
                ).fetchone()
            ):
                blockers.append("expression_self_reference")
            blockers.extend(_unexpected_references(db, tables, row["id"]))
        senses = db.execute(
            "SELECT COUNT(*) FROM senses WHERE lexeme_id=?",
            (row["id"],),
        ).fetchone()[0]
        pronunciations = (
            db.execute(
                "SELECT COUNT(*) FROM lexeme_pronunciations WHERE lexeme_id=?",
                (row["id"],),
            ).fetchone()[0]
            if "lexeme_pronunciations" in tables
            else 0
        )
        existing_senses = 0
        target_has_active_senses = False
        new_active_senses = 0
        if target:
            target_has_active_senses = bool(
                db.execute(
                    "SELECT 1 FROM senses WHERE lexeme_id=? AND active=1 LIMIT 1",
                    (target["id"],),
                ).fetchone()
            )
            existing_senses = db.execute(
                """SELECT COUNT(*) FROM senses s
                   WHERE s.lexeme_id=? AND EXISTS(
                       SELECT 1 FROM senses other
                       WHERE other.lexeme_id=?
                         AND other.meaning=s.meaning
                         AND other.description=s.description
                         AND other.active=s.active
                   )""",
                (row["id"], target["id"]),
            ).fetchone()[0]
            if not target_has_active_senses:
                new_active_senses = db.execute(
                    """SELECT COUNT(*) FROM senses s
                       WHERE s.lexeme_id=? AND s.active=1
                         AND NOT EXISTS(
                             SELECT 1 FROM senses other
                             WHERE other.lexeme_id=? AND other.meaning=s.meaning
                               AND other.description=s.description
                               AND other.active=s.active
                         )""",
                    (row["id"], target["id"]),
                ).fetchone()[0]
        result.append(
            {
                "id": row["id"],
                "lemma": row["lemma"],
                "old_pos": row["pos"],
                "correct_pos": pos,
                "target_id": target["id"] if target else None,
                "action": (
                    "blocked"
                    if blockers
                    else "copy_and_archive" if target else "relabel"
                ),
                "blockers": blockers,
                "senses": senses,
                "exact_senses_already_at_target": existing_senses,
                "distinct_senses_to_copy": senses - existing_senses if target else 0,
                "new_senses_kept_active": new_active_senses,
                "new_senses_staged_inactive": (
                    db.execute(
                        """SELECT COUNT(*) FROM senses s
                       WHERE s.lexeme_id=? AND s.active=1
                         AND NOT EXISTS(
                             SELECT 1 FROM senses other
                             WHERE other.lexeme_id=? AND other.meaning=s.meaning
                               AND other.description=s.description
                               AND other.active=s.active
                         )""",
                        (row["id"], target["id"]),
                    ).fetchone()[0]
                    - new_active_senses
                    if target
                    else 0
                ),
                "pronunciations": pronunciations,
            }
        )
    return result


def plan(live: Path, *, book: str | None = None, limit: int = 30) -> dict:
    if not 1 <= limit <= 1000:
        raise ValueError("--limit must be between 1 and 1000")
    with read_database(live) as db:
        _check(db)
        proposals = _proposals(db, book=book)
    return {
        "book": book,
        "candidates": len(proposals),
        "actions": dict(Counter(p["action"] for p in proposals)),
        "exact_senses_already_at_targets": sum(
            p["exact_senses_already_at_target"]
            for p in proposals
            if p["action"] == "copy_and_archive"
        ),
        "distinct_senses_to_copy": sum(
            p["distinct_senses_to_copy"]
            for p in proposals
            if p["action"] == "copy_and_archive"
        ),
        "new_senses_kept_active": sum(
            p["new_senses_kept_active"]
            for p in proposals
            if p["action"] == "copy_and_archive"
        ),
        "new_senses_staged_inactive": sum(
            p["new_senses_staged_inactive"]
            for p in proposals
            if p["action"] == "copy_and_archive"
        ),
        "sample": proposals[:limit],
        "truncated": max(len(proposals) - limit, 0),
        "data_mutation": "none",
        "policy": "Only verified shape errors; no automatic participle renaming.",
    }


def _copy_children(db, source: int, destination: int, tables: set[str]) -> Counter:
    from .sense_cleanup import register

    changes = Counter()
    sense_id_map = {}
    # A canonical entry that already has published meanings must not
    # suddenly acquire dozens of near-duplicate public senses. Keep the
    # original meanings intact in the archived source, and copy new meanings
    # to the canonical entry as inactive proposals for editor review.
    destination_has_active_sense = bool(
        db.execute(
            "SELECT 1 FROM senses WHERE lexeme_id=? AND active=1 LIMIT 1",
            (destination,),
        ).fetchone()
    )
    for old in db.execute(
        "SELECT * FROM senses WHERE lexeme_id=? ORDER BY id",
        (source,),
    ).fetchall():
        # Only collapse EXACT duplicate senses. Similar translations with
        # different descriptions/statuses are intentionally left distinct.
        match = db.execute(
            """SELECT id FROM senses WHERE lexeme_id=?
                 AND meaning=? AND description=? AND active=?
               ORDER BY id LIMIT 1""",
            (destination, old["meaning"], old["description"], old["active"]),
        ).fetchone()
        if match:
            new_id = match["id"]
            changes["identical_senses_reused"] += 1
        else:
            new_active = 0 if destination_has_active_sense else old["active"]
            new_id = db.execute(
                """INSERT INTO senses(lexeme_id,meaning,active,description)
                   VALUES(?,?,?,?)""",
                (destination, old["meaning"], new_active, old["description"]),
            ).lastrowid
            changes["senses_copied"] += 1
            register(
                db,
                new_sense_id=new_id,
                old_sense_id=old["id"],
                word_id=destination,
                old_word_id=source,
                inherited_active=old["active"],
            )
            changes["semantic_reviews_created"] += 1
            if old["active"] and not new_active:
                changes["new_senses_staged_inactive"] += 1
            elif new_active:
                changes["new_senses_kept_active"] += 1
        sense_id_map[old["id"]] = new_id
        for ex in db.execute(
            "SELECT russian,english,active FROM examples WHERE sense_id=?",
            (old["id"],),
        ).fetchall():
            if not db.execute(
                """SELECT 1 FROM examples WHERE sense_id=? AND russian=?
                      AND english=? AND active=? LIMIT 1""",
                (new_id, ex["russian"], ex["english"], ex["active"]),
            ).fetchone():
                db.execute(
                    "INSERT INTO examples(sense_id,russian,english,active) VALUES(?,?,?,?)",
                    (new_id, ex["russian"], ex["english"], ex["active"]),
                )
                changes["examples_copied"] += 1
        for pat in db.execute(
            "SELECT pattern,active FROM patterns WHERE sense_id=?",
            (old["id"],),
        ).fetchall():
            if not db.execute(
                "SELECT 1 FROM patterns WHERE sense_id=? AND pattern=? AND active=? LIMIT 1",
                (new_id, pat["pattern"], pat["active"]),
            ).fetchone():
                db.execute(
                    "INSERT INTO patterns(sense_id,pattern,active) VALUES(?,?,?)",
                    (new_id, pat["pattern"], pat["active"]),
                )
                changes["patterns_copied"] += 1
        for tag in db.execute(
            "SELECT tag_id FROM sense_tags WHERE sense_id=?",
            (old["id"],),
        ).fetchall():
            db.execute(
                "INSERT OR IGNORE INTO sense_tags(sense_id,tag_id) VALUES(?,?)",
                (new_id, tag["tag_id"]),
            )
            changes["sense_tags_copied"] += 1

    for ref in db.execute(
        "SELECT page_id,surface,context,count FROM lexeme_pages WHERE lexeme_id=?",
        (source,),
    ).fetchall():
        cur = db.execute(
            """INSERT OR IGNORE INTO lexeme_pages(lexeme_id,page_id,surface,context,count)
               VALUES(?,?,?,?,?)""",
            (destination, *tuple(ref)),
        )
        changes["attestations_copied"] += cur.rowcount

    if "lexeme_book_refs" in tables:
        db.execute("""INSERT OR IGNORE INTO lexeme_book_refs
            SELECT ?,page_id,surface,kind FROM lexeme_book_refs WHERE lexeme_id=?""",
            (destination, source))

    if "external_links" in tables:
        for ref in db.execute(
            "SELECT label,url FROM external_links WHERE lexeme_id=?",
            (source,),
        ).fetchall():
            cur = db.execute(
                "INSERT OR IGNORE INTO external_links(lexeme_id,label,url) VALUES(?,?,?)",
                (destination, ref["label"], ref["url"]),
            )
            changes["external_links_copied"] += cur.rowcount

    if "pronunciation_review_candidates" in tables:
        for option in db.execute(
            """SELECT reading,reference_ids,reference_types,reference_glosses,
                      source_warnings,fingerprint
               FROM pronunciation_review_candidates WHERE lexeme_id=?""",
            (source,),
        ).fetchall():
            cur = db.execute(
                """INSERT OR IGNORE INTO pronunciation_review_candidates(
                       lexeme_id,reading,reference_ids,reference_types,reference_glosses,
                       source_warnings,fingerprint)
                   VALUES(?,?,?,?,?,?,?)""",
                (destination, *tuple(option)),
            )
            changes["pronunciation_candidates_copied"] += cur.rowcount

    if "expression_components" in tables:
        moved = db.execute(
            "UPDATE expression_components SET word_id=? WHERE word_id=?",
            (destination, source),
        )
        changes["expression_component_links_retargeted"] += moved.rowcount

    # Preserve source pronunciation records (and all original associations);
    # attach equivalent destination readings to the new destination senses.
    if "lexeme_pronunciations" in tables:
        for record in db.execute(
            "SELECT * FROM lexeme_pronunciations WHERE lexeme_id=? ORDER BY id",
            (source,),
        ).fetchall():
            existing = db.execute(
                """SELECT id FROM lexeme_pronunciations
                   WHERE lexeme_id=? AND stressed=?""",
                (destination, record["stressed"]),
            ).fetchone()
            if existing:
                new_id = existing["id"]
            else:
                cols = [col for col in record.keys() if col not in {"id", "lexeme_id"}]
                params = [destination] + [record[col] for col in cols]
                sql = (
                    f"INSERT INTO lexeme_pronunciations(lexeme_id,{','.join(cols)})"
                    f" VALUES({','.join('?' for _ in params)})"
                )
                new_id = db.execute(sql, params).lastrowid
                changes["pronunciations_copied"] += 1
            if "sense_pronunciations" in tables:
                for old_sense in db.execute(
                    "SELECT sense_id FROM sense_pronunciations WHERE pronunciation_id=?",
                    (record["id"],),
                ).fetchall():
                    if old_sense["sense_id"] in sense_id_map:
                        db.execute(
                            """INSERT OR IGNORE INTO sense_pronunciations(
                               sense_id,pronunciation_id) VALUES(?,?)""",
                            (sense_id_map[old_sense["sense_id"]], new_id),
                        )
                        changes["sense_pronunciation_links_copied"] += 1
    return changes


def apply(
    live: Path, backups: Path, *, book: str | None = None, confirmed: bool = False
) -> dict:
    if not confirmed:
        raise ValueError("Explicit --confirm required")
    with read_database(live) as db:
        _check(db)
        proposed = _proposals(db, book=book)
        if not any(p["action"] != "blocked" for p in proposed):
            return {
                "actions": dict(Counter(p["action"] for p in proposed)),
                "data_mutation": "none",
            }
    backup = _backup(live, backups, "pos-repair")
    changes = Counter()
    with write_database(live) as db:
        db.execute("BEGIN IMMEDIATE")
        tables = _tables(db)
        relabelled_ids = set()
        from .sense_cleanup import install_in_transaction

        install_in_transaction(db)
        for item in _proposals(db, book=book):
            if item["action"] == "blocked":
                changes["blocked"] += 1
                continue
            source = db.execute(
                "SELECT * FROM lexemes WHERE id=?",
                (item["id"],),
            ).fetchone()
            if item["action"] == "relabel":
                db.execute(
                    "UPDATE lexemes SET pos=? WHERE id=?",
                    (item["correct_pos"], item["id"]),
                )
                changes["relabelled"] += 1
                relabelled_ids.add(item["id"])
                continue
            target = db.execute(
                "SELECT * FROM lexemes WHERE id=?",
                (item["target_id"],),
            ).fetchone()
            changes.update(_copy_children(db, source["id"], target["id"], tables))
            if source["notes"].strip():
                separator = "\n\n" if target["notes"].strip() else ""
                note = (
                    f"Legacy {source['pos']} entry #{source['id']} notes:\n"
                    f"{source['notes']}"
                )
                db.execute(
                    "UPDATE lexemes SET notes=? WHERE id=?",
                    (target["notes"] + separator + note, target["id"]),
                )
            if source["aspect"] and not target["aspect"]:
                db.execute(
                    "UPDATE lexemes SET aspect=? WHERE id=?",
                    (source["aspect"], target["id"]),
                )
            if repair.installed(db):
                repair.remove(
                    db,
                    "lexemes",
                    "id=?",
                    (source["id"],),
                    actor="pos-repair",
                    reason="Merged malformed POS into canonical entry",
                )
                db.execute(
                    "INSERT INTO lexeme_redirects VALUES(?,?)",
                    (source["id"], target["id"]),
                )
                changes["duplicates_removed_with_recovery"] += 1
            else:
                # Historical snapshots retain their original pre-upgrade format.
                archive_note = (
                    f"POS duplicate archived; canonical entry #{target['id']}."
                )
                db.execute(
                    "UPDATE lexemes SET human_status='hidden',notes=? WHERE id=?",
                    (
                        source["notes"]
                        + ("\n\n" if source["notes"] else "")
                        + archive_note,
                        source["id"],
                    ),
                )
                changes["duplicates_archived"] += 1
        from .paradigms import for_new_lexemes

        # Newly canonicalized headwords need paradigms tied to the new POS.
        # Old rows remain historical, but no longer match pos_at_generation.
        generated_forms = for_new_lexemes(db, relabelled_ids)
        _check(db)
    return {
        "changes": dict(changes),
        "generated_forms": generated_forms,
        "backup": str(backup),
        "data_mutation": "guarded_pos_repair",
    }
