"""Exact witnesses for reviewed spellings. No edits to citations or decisions."""

import re
from collections import defaultdict

from lexicon_core import book_refs, lexical, ocr_prose, repair
from . import ocr_quality, reference_material

VARIANTS = {**lexical.HISTORICAL, "учёбник": "учебник", "мультифильм": "мультфильм"}
INFLECTED = re.compile(r"(учёбник|мультифильм)(?:а|у|ом|е|ы|и|ов|ам|ами|ах)?")


def _matches(raw):
    visible = ocr_quality.GAP.sub(lambda m: " " * len(m[0]), ocr_prose.masked(raw))
    material = None
    for m in ocr_quality.WORD.finditer(visible):
        word = m[0]
        bare = ocr_prose.bare(word)
        old = bare
        if old not in VARIANTS:
            match = INFLECTED.fullmatch(bare)
            if not match or lexical.corrected_surface(bare) == bare:
                continue
            old = match[1]
        if word not in (word.lower(), word.capitalize()) or (
            old == "пётръ" and word[0].islower()
        ):
            continue
        if material is None:
            material = reference_material.Material(raw)
        if material.at(m.start()) != "drill":
            yield old, m


def _blocked(db, wid, pid):
    return db.execute(
        """
        SELECT 1 FROM lexeme_book_prior WHERE lexeme_id=?1 AND page_id=?2 AND blocks
        UNION ALL SELECT 1 FROM lexeme_book_checks WHERE lexeme_id=?1 AND page_id=?2 AND decision!='present'
        UNION ALL SELECT 1 FROM book_reference_review WHERE lexeme_id=?1 AND page_id=?2 AND status IN ('rejected','pending','deferred')
        UNION ALL SELECT 1 FROM _rx_retired_expression_checks WHERE lexeme_id=?1 AND page_id=?2
        UNION ALL SELECT 1 FROM _rx_evidence WHERE lexeme_id=?1 AND page_id=?2 AND decision IN ('rejected','remove','uncertain')
        LIMIT 1""",
        (wid, pid),
    ).fetchone()


def plan(db, book_id=None):
    """Require a real imported association and an independent exact page span."""
    links, proofs, held = [], [], []
    if not book_refs.has_table(db, book_refs.ATTESTATIONS):
        return links, proofs, held
    active = lexical.active(db)
    names = book_refs.name_kinds(db)
    by_lemma = defaultdict(list)
    for row in repair.rows(
        db,
        "SELECT * FROM lexemes WHERE human_status!='hidden' AND entry_type='word' ORDER BY id",
    ):
        by_lemma[row["lemma"]].append(dict(row))
    for old, new in VARIANTS.items():
        # During book finish only a direct import for the modern identity can
        # support a new proof. Old entries are grouped in the dedicated preview.
        source = by_lemma[old] if book_id is None else []
        target = by_lemma[new]
        if not source and not target:
            continue
        case = dict(before=old, after=new)
        if (
            len(source) > 1
            or len(target) != 1
            or any(w["pos"] != "NOUN" for w in source + target)
        ):
            if source:
                held.append(dict(case, reason="missing or ambiguous destination"))
            continue
        dst = target[0]["id"]
        src = source[0]["id"] if source else None
        linked = active.get(src) == (dst, "spelling")
        if (
            repair.suppressed(db, new, "NOUN")
            or repair.suppressed(db, old, "NOUN")
            or dst in names
            or src in names
            or db.execute(
                "SELECT 1 FROM lexical_links WHERE source_id=? OR target_id=?",
                (dst, src),
            ).fetchone()
            or (
                src
                and not linked
                and (
                    source[0]["human_status"] != "unreviewed"
                    or source[0]["notes"]
                    or db.execute(
                        "SELECT 1 FROM lexical_links WHERE source_id=?", (src,)
                    ).fetchone()
                    or db.execute(
                        "SELECT 1 FROM senses WHERE lexeme_id=?", (src,)
                    ).fetchone()
                )
            )
        ):
            if src:
                held.append(
                    dict(case, reason="protected spelling or independent content")
                )
            continue
        pages = db.execute(
            """
            SELECT id,book_id,markdown FROM pages WHERE (?3 IS NULL OR book_id=?3) AND id IN (
                SELECT page_id FROM lexeme_book_refs WHERE lexeme_id IN (?1,?2) AND kind='import'
                UNION SELECT page_id FROM lexeme_book_occurrences WHERE lexeme_id IN (?1,?2))
                ORDER BY id""",
            (src, dst, book_id),
        )
        witnessed = []
        pending = []
        for pid, bid, raw in pages:
            m = next((m for lemma, m in _matches(raw) if lemma == old), None)
            if not m:
                continue
            if _blocked(db, dst, pid) or (src and _blocked(db, src, pid)):
                held.append(dict(case, page=pid, reason="reference decision"))
                continue
            if (
                src
                and db.execute(
                    """SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=?1 AND page_id=?2
                   UNION ALL SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=?1 AND page_id=?2 AND kind='import'""",
                    (src, pid),
                ).fetchone()
            ):
                witnessed.append((pid, repair.fingerprint(raw)))
            if db.execute(
                """SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=?1 AND page_id=?2
                    UNION ALL SELECT 1 FROM _rx_book_attestations WHERE lexeme_id=?1 AND page_id=?2""",
                (dst, pid),
            ).fetchone():
                continue
            pending.append(
                dict(
                    lexeme_id=dst,
                    page_id=pid,
                    book_id=bid,
                    lemma=new,
                    pos="NOUN",
                    entry_type="word",
                    surface=ocr_prose.bare(m[0]),
                    start=m.start(),
                    original=m[0],
                    page_key=repair.fingerprint(raw),
                    method=(
                        "historical_spelling"
                        if old in lexical.HISTORICAL
                        else "reviewed_ocr_spelling"
                    ),
                    prior_objections=0,
                )
            )
        if src and not linked:
            if not witnessed:
                held.append(dict(case, reason="no uncontested whole-word witness"))
                continue
            relations = repair.rows(
                db,
                "SELECT * FROM lexeme_relations WHERE source_lexeme_id=? OR target_lexeme_id=? ORDER BY id",
                (src, src),
            )
            families = repair.rows(
                db, "SELECT * FROM family_members WHERE lexeme_id=? ORDER BY id", (src,)
            )
            links.append(
                dict(
                    case,
                    source=src,
                    target=dst,
                    pages=witnessed,
                    relations=len(relations),
                    families=len(families),
                    revision=repair.fingerprint([source, target, relations, families]),
                )
            )
        proofs.extend(pending)
    return links, proofs, held
