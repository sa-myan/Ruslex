"""Attested Russian participles as searchable, verb-linked lexical entries.

Only surfaces already admitted by the OCR review are eligible. Morphological
ambiguities are excluded from AUTOMATIC creation, with reasons in the preview.
No model calls, translations, or fabricated textbook citations.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .lexical_pos import is_infinitive_shape
from .pronunciations import _backup, _check
from .storage import read_database, write_database

SCHEMA = """
CREATE TABLE IF NOT EXISTS participial_links (
    participle_id INTEGER PRIMARY KEY REFERENCES lexemes(id) ON DELETE CASCADE,
    verb_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
    full_participle_id INTEGER REFERENCES lexemes(id) ON DELETE SET NULL,
    tense TEXT NOT NULL DEFAULT '',
    voice TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK(participle_id != verb_id),
    CHECK(full_participle_id IS NULL OR full_participle_id != participle_id)
);
CREATE INDEX IF NOT EXISTS idx_participial_links_verb ON participial_links(verb_id);
"""

TENSES = ("past", "pres", "futr")
VOICES = ("actv", "pssv")
KINDS = {"PRTF", "PRTS"}


def installed(db: sqlite3.Connection) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='participial_links'"
    ).fetchone() is not None


def morph_analyzer():
    import pymorphy3
    return pymorphy3.MorphAnalyzer(lang="ru")


def grammemes(parse) -> set[str]:
    return {str(tag) for tag in parse.tag.grammemes}


def _choose_form(parse, kind: str, features: set[str]) -> str | None:
    """Extract the nominative masculine lemma of one participial subparadigm."""
    required = {"masc", "sing", "nomn"} if kind == "PRTF" else {"masc", "sing"}
    options = {
        str(form.word).casefold()
        for form in parse.lexeme
        if str(form.tag.POS or "") == kind
        and required <= grammemes(form)
        and all(feature in grammemes(form) for feature in features)
    }
    return next(iter(options)) if len(options) == 1 else None


def _candidates(surface: str, morph) -> tuple[list[dict], str]:
    """Return possible readings, deferring non-verbal homographs to review."""
    parsed = list(morph.parse(surface))
    alternate = any(
        bool(getattr(item, "is_known", False))
        and str(item.tag.POS or "") not in KINDS
        for item in parsed
    )
    options = set()
    for item in parsed:
        kind = str(item.tag.POS or "")
        if kind not in KINDS or not bool(getattr(item, "is_known", False)):
            continue
        parent = str(item.normal_form).casefold()
        if not is_infinitive_shape(parent):
            continue
        if not any(
            str(base.tag.POS or "") == "INFN"
            and str(base.normal_form).casefold() == parent
            and bool(getattr(base, "is_known", False))
            for base in morph.parse(parent)
        ):
            continue
        tags = grammemes(item)
        features = {tag for tag in tags if tag in TENSES + VOICES}
        lemma = _choose_form(item, kind, features)
        if not lemma:
            continue
        full = _choose_form(item, "PRTF", features) if kind == "PRTS" else None
        if kind == "PRTS" and not full:
            # A short participle can be linked directly to the verb even if
            # a corresponding full form cannot be identified confidently.
            full = ""
        options.add((
            lemma, kind, parent,
            next((tag for tag in TENSES if tag in features), ""),
            next((tag for tag in VOICES if tag in features), ""),
            full or "",
        ))
    if not options:
        return [], "no_verified_participial_analysis"
    if len(options) != 1 or alternate:
        return [], "ambiguous_with_other_reading"
    lemma, kind, parent, tense, voice, full = next(iter(options))
    return [{
        "lemma": lemma, "pos": kind, "verb": parent,
        "tense": tense, "voice": voice, "full": full,
    }], ""


def _scan(db, morph, book: str | None = None) -> tuple[list[dict], Counter, list[dict]]:
    if book is not None:
        editions = db.execute("SELECT id FROM books WHERE title=?", (book,)).fetchall()
        if len(editions) != 1:
            raise ValueError(f"Expected exactly one edition for book {book!r}")
    params = [book] if book else []
    query = """
        SELECT r.book_id,r.surface,r.entries_json
        FROM reviews r JOIN books b ON b.id=r.book_id
        WHERE r.status='admitted'
    """ + ("AND b.title=? " if book else "") + "ORDER BY r.book_id,r.id"
    grouped = defaultdict(lambda: {"sources": [], "surfaces": set()})
    reasons = Counter()
    examples = []
    for row in db.execute(query, params):
        surface = row["surface"]
        choices, reason = _candidates(surface, morph)
        if reason:
            # All admitted OCR tokens include many ordinary forms; only report
            # explicit ambiguous participial candidates in the review sample.
            if reason == "ambiguous_with_other_reading":
                reasons[reason] += 1
                if len(examples) < 25:
                    examples.append({"surface": surface, "book_id": row["book_id"], "reason": reason})
            continue
        target = choices[0]
        try:
            admitted = json.loads(row["entries_json"])
        except (TypeError, ValueError):
            admitted = []
        # Do not create an entry for a surface admitted as an unrelated word.
        if not any(
            isinstance(item, (list, tuple)) and len(item) >= 2
            and item[0] == target["verb"]
            and item[1] in {"VERB", "PRTF", "PRTS"}
            for item in admitted
        ):
            reasons["not_admitted_as_parent_verb"] += 1
            continue
        key = (target["lemma"], target["pos"])
        bucket = grouped[key]
        signature = (target["verb"], target["tense"], target["voice"], target["full"])
        bucket.setdefault("signatures", set()).add(signature)
        bucket["surfaces"].add(surface)
        pages = db.execute(
            """SELECT sp.page_id,sp.count,sp.context
               FROM surface_pages sp JOIN pages p ON p.id=sp.page_id
               WHERE p.book_id=? AND sp.surface=? ORDER BY p.id""",
            (row["book_id"], surface),
        )
        for page in pages:
            bucket["sources"].append(
                (page["page_id"], surface, page["context"], page["count"])
            )

    candidates = []
    for (lemma, pos), bucket in sorted(grouped.items()):
        if len(bucket["signatures"]) != 1:
            reasons["incompatible_paradigms"] += 1
            examples.append({"lemma": lemma, "pos": pos,
                             "reason": "incompatible_paradigms"})
            continue
        verb, tense, voice, full = next(iter(bucket["signatures"]))
        candidates.append({
            "lemma": lemma, "pos": pos, "verb": verb, "full": full,
            "tense": tense, "voice": voice,
            "sources": bucket["sources"],
            "surfaces": sorted(bucket["surfaces"]),
        })
    return candidates, reasons, examples


def _classify(db, candidates: list[dict]) -> tuple[list[dict], Counter]:
    statuses = Counter()
    valid = []
    for item in candidates:
        existing = db.execute(
            "SELECT id,entry_type,human_status FROM lexemes WHERE lemma=? AND pos=?",
            (item["lemma"], item["pos"]),
        ).fetchone()
        if existing and (existing["entry_type"] != "word" or existing["human_status"] == "hidden"):
            statuses["existing_incompatible_entry"] += 1
            continue
        verb = db.execute(
            "SELECT id,entry_type,human_status FROM lexemes WHERE lemma=? AND pos='VERB'",
            (item["verb"],),
        ).fetchone()
        if verb and (verb["entry_type"] != "word" or verb["human_status"] == "hidden"):
            statuses["parent_verb_not_usable"] += 1
            continue
        link = db.execute(
            "SELECT verb_id,tense,voice FROM participial_links WHERE participle_id=?",
            (existing["id"],),
        ).fetchone() if existing and installed(db) else None
        if link and (
            verb is None or link["verb_id"] != verb["id"]
            or (link["tense"], link["voice"]) != (item["tense"], item["voice"])
        ):
            statuses["existing_link_conflict"] += 1
            continue
        status = "already_linked" if link else "safe"
        statuses[status] += 1
        valid.append({**item, "existing_id": existing["id"] if existing else None,
                      "verb_id": verb["id"] if verb else None, "status": status})
    return valid, statuses


def plan(live: Path, *, book: str | None = None, limit: int = 20,
         morph=None) -> dict:
    morph = morph or morph_analyzer()
    with read_database(live) as db:
        items, reasons, examples = _scan(db, morph, book)
        eligible, statuses = _classify(db, items)
        return {
            "schema_installed": installed(db), "book": book,
            "candidate_entries": len(items),
            "eligible": dict(statuses),
            "skipped": dict(reasons),
            "sample": [{
                k: v for k, v in item.items() if k != "sources"
            } | {"attestation_pages": len({row[0] for row in item["sources"]})}
                for item in eligible[:limit]
            ],
            "ambiguous_samples": examples[:limit],
            "live_mutation": "none",
        }


def initialize(live: Path, backups: Path) -> dict:
    with read_database(live) as db:
        _check(db)
        if installed(db):
            return {"installed": True, "changed": False}
    backup = _backup(live, backups, "participles-schema")
    with write_database(live) as db:
        db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        _check(db)
    return {"installed": True, "changed": True, "backup": str(backup)}


def capture(db, *, book: str | None = None, morph=None) -> dict:
    """Capture on one writer DB; caller owns the single transaction."""
    if not installed(db):
        raise RuntimeError("Run participles init --confirm first")
    morph = morph or morph_analyzer()
    items, reasons, examples = _scan(db, morph, book)
    valid, statuses = _classify(db, items)
    added = Counter()
    ids_for_forms = set()
    # _classify() runs before any inserts, so several eligible participles
    # can all see the same parent verb as missing. Resolve parent IDs against
    # the *current transaction*, not their stale pre-insert classification.
    parent_ids: dict[str, int] = {}
    for item in valid:
        parent_id = parent_ids.get(item["verb"])
        if parent_id is None:
            existing_parent = db.execute(
                "SELECT id,entry_type,human_status FROM lexemes WHERE lemma=? AND pos='VERB'",
                (item["verb"],),
            ).fetchone()
            if existing_parent:
                if (existing_parent["entry_type"] != "word"
                        or existing_parent["human_status"] == "hidden"):
                    raise RuntimeError(
                        f"Parent verb became unsuitable during backfill: {item['verb']}"
                    )
                parent_id = existing_parent["id"]
            else:
                parent_id = db.execute(
                    """INSERT INTO lexemes(lemma,pos,entry_type,human_status)
                       VALUES(?,'VERB','word','followup')""",
                    (item["verb"],),
                ).lastrowid
                added["new_parent_verbs_for_review"] += 1
            parent_ids[item["verb"]] = parent_id
        entry_id = item["existing_id"]
        if entry_id is None:
            entry_id = db.execute(
                """INSERT INTO lexemes(lemma,pos,entry_type,human_status)
                   VALUES(?,?,'word','unreviewed')""",
                (item["lemma"], item["pos"]),
            ).lastrowid
            added["new_participle_entries"] += 1
        ids_for_forms.add(entry_id)
        link = db.execute(
            """INSERT OR IGNORE INTO participial_links(
                   participle_id,verb_id,tense,voice)
               VALUES(?,?,?,?)""",
            (entry_id, parent_id, item["tense"], item["voice"]),
        )
        added["new_links"] += int(link.rowcount > 0)
        for page_id, surface, context, count in item["sources"]:
            cur = db.execute(
                """INSERT OR IGNORE INTO lexeme_pages(
                   lexeme_id,page_id,surface,context,count)
                   VALUES(?,?,?,?,?)""",
                (entry_id, page_id, surface, context, count),
            )
            added["new_attestations"] += int(cur.rowcount > 0)
    # Link attested short participles to attested full participles only.
    # Never invent a full participle entry merely to complete this link.
    for item in valid:
        if item["pos"] != "PRTS" or not item["full"]:
            continue
        short = db.execute(
            "SELECT id FROM lexemes WHERE lemma=? AND pos='PRTS'",
            (item["lemma"],),
        ).fetchone()
        full = db.execute(
            """SELECT l.id FROM lexemes l JOIN participial_links pl
                 ON pl.participle_id=l.id JOIN lexemes v ON v.id=pl.verb_id
               WHERE l.lemma=? AND l.pos='PRTF' AND v.lemma=?
                 AND pl.tense=? AND pl.voice=?""",
            (item["full"], item["verb"], item["tense"], item["voice"]),
        ).fetchone()
        if short and full:
            cursor = db.execute(
                """UPDATE participial_links SET full_participle_id=?
                   WHERE participle_id=? AND full_participle_id IS NULL""",
                (full["id"], short["id"]),
            )
            added["short_to_full_links"] += cursor.rowcount
    from .paradigms import for_new_lexemes
    generated_forms = for_new_lexemes(db, ids_for_forms, morph)
    from lexicon_core.book_refs import derived
    derived(db)
    return {
        "added": dict(added), "generated_forms": generated_forms,
        "eligible": dict(statuses),
        "ambiguous": dict(reasons), "ambiguous_sample": examples[:10],
    }


def backfill(live: Path, backups: Path, *, book: str | None = None,
             confirmed: bool = False, morph=None) -> dict:
    if not confirmed:
        raise ValueError("Explicit --confirm required")
    morph = morph or morph_analyzer()
    with read_database(live) as db:
        _check(db)
        if not installed(db):
            raise RuntimeError("Run participles init --confirm first")
        preview = plan(live, book=book, morph=morph)
        if not preview["eligible"].get("safe") and not preview["eligible"].get("already_linked"):
            return {**preview, "data_mutation": "none"}
    backup = _backup(live, backups, "participles-backfill")
    with write_database(live) as db:
        db.execute("BEGIN IMMEDIATE")
        result = capture(db, book=book, morph=morph)
        _check(db)
    return {**result, "backup": str(backup), "data_mutation": "attested_participles"}
