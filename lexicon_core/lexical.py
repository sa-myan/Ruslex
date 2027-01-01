"""Reversible lexical grouping. Source records never move or lose their IDs."""

import re
from . import book_refs, repair

SPELLINGS = {
    "учёбник": "учебник",
    "мультифильм": "мультфильм",
    "художник-модельёр": "художник-модельер",
    "водо-химический": "водно-химический",
}
# A hyphen is expected in the official country name. Do not normalize the
# adjective globally without inspecting its use in the source.
CONTEXT_SPELLINGS = {"южно-африканский": "южноафриканский"}
REVIEW_SPELLINGS = {**SPELLINGS, **CONTEXT_SPELLINGS}


def corrected_surface(surface):
    """Normalize only known inflections for morphology. OCR evidence stays raw."""
    if re.fullmatch(
        r"художник(?:а|у|ом|е|и|ов|ам|ами|ах)?-модельёр(?:а|у|ом|е|ы|ов|ам|ами|ах)?",
        surface,
    ):
        return surface.replace("ё", "е")
    for old, new, endings in (
        ("учёбник", "учебник", "а у ом е и ов ам ами ах"),
        ("мультифильм", "мультфильм", "а у ом е ы ов ам ами ах"),
        (
            "водо-химическ",
            "водно-химическ",
            "ий ого ому им ом ая ой ую ою ое ие их ими",
        ),
    ):
        if surface.startswith(old) and surface[len(old) :] in endings.split():
            return new + surface[len(old) :]
    return SPELLINGS.get(surface, surface)


# Explicit modern identities for historical noun spellings on textbook pages.
# Never remove internal ъ, normalize proper names indiscriminately or rewrite
# old quotations. Other final hard signs still need morphological support.
HISTORICAL = {
    w + "ъ": w
    for w in "адрес враг год двор дом парад пётр ресторан университет".split()
}


MONEY = {"деньги", "денег", "деньгам", "деньгами", "деньгах"}
PLANETS = {"марс", "венера", "юпитер", "сатурн", "меркурий", "нептун", "уран", "плутон"}
MIXED = {"лев", "горький", "грозный", "владимир", "прогресс", "том"}
# Alternatives are candidates, never automatic attestations.
OPTIONS = {
    "что": [("что", "NPRO"), ("что", "CONJ")],
    "нет": [("нет", "PRCL"), ("нет", "PRED")],
    "сколько": [("сколько", "NUMR"), ("сколько", "ADVB")],
    "давай": [("давай", "PRCL")],
    "давайте": [("давай", "PRCL")],
    "чем": [("чем", "CONJ")],
}
PREDICATIVES = set(
    "легко трудно понятно грустно шумно обидно неинтересно непонятно вредно одиноко страшно светло ясно полезно бесполезно".split()
)


def install(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS lexical_links(
        id INTEGER PRIMARY KEY,
        source_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
        target_id INTEGER REFERENCES lexemes(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK(role IN ('duplicate','spelling','component','participle','grammar')),
        source_key TEXT NOT NULL,target_key TEXT NOT NULL,
        audit TEXT NOT NULL,created_at TEXT NOT NULL,
        UNIQUE(source_id,target_id), CHECK(source_id!=target_id), CHECK(target_id IS NOT NULL OR role='component'))"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS lexical_target ON lexical_links(target_id)")


def spelling(value, morph=None):
    if value in HISTORICAL:
        return HISTORICAL[value]
    if value in SPELLINGS:
        return SPELLINGS[value]
    # Only a final pre-reform hard sign after a consonant, with dictionary proof.
    if morph and re.fullmatch(r"[а-яё]{2,}[бвгджзклмнпрстфхцчшщ]ъ", value):
        if any(p.is_known for p in morph.parse(value[:-1])):
            return value[:-1]
    return value


def key(word):
    return repair.fingerprint([word[k] for k in ("id", "lemma", "pos", "entry_type")])


def entries(db, linked=False):
    query = "SELECT id,lemma,pos,entry_type,human_status FROM lexemes WHERE human_status!='hidden'"
    if linked:
        query += " AND id IN (SELECT source_id FROM lexical_links UNION SELECT target_id FROM lexical_links)"
    return {w["id"]: w for w in repair.rows(db, query)}


def _current_links(db):
    if (
        not book_refs.has_table(db, "lexical_links")
        or not db.execute("SELECT 1 FROM lexical_links LIMIT 1").fetchone()
    ):
        return
    words = entries(db, linked=True)
    for src, dst, role, skey, tkey in db.execute(
        "SELECT source_id,target_id,role,source_key,target_key FROM lexical_links"
    ):
        if src not in words or key(words[src]) != skey:
            continue
        if dst and (dst not in words or key(words[dst]) != tkey):
            continue
        yield src, dst, role


def active(db):
    # Only spelling and duplicate aliases have a single canonical destination.
    # Query every grammatical alternative separately for entry detail.
    return {src: (dst, role) for src, dst, role in _current_links(db)}


def link(db, src, dst, role, audit):
    if db.execute(
        """SELECT 1 FROM lexical_links WHERE source_id=? OR target_id=?
           OR (source_id=? AND (role!='grammar' OR ?!='grammar' OR target_id=?))""",
        (dst, src, src, role, dst),
    ).fetchone():
        raise ValueError("Conflicting lexical grouping. Inspect the original entry.")

    def identity(wid):
        return key(
            repair.rows(
                db, "SELECT id,lemma,pos,entry_type FROM lexemes WHERE id=?", (wid,)
            )[0]
        )

    db.execute(
        """INSERT INTO lexical_links(source_id,target_id,role,source_key,target_key,audit,created_at)
            VALUES(?,?,?,?,?,?,?)""",
        (
            src,
            dst,
            role,
            identity(src),
            identity(dst) if dst else "",
            audit,
            repair.now(),
        ),
    )


def dependent_only(db):
    # A later independent sense, confirmation or editorial decision takes priority.
    if not book_refs.has_table(db, "lexical_links"):
        return set()
    return {
        r[0]
        for r in db.execute(
            """SELECT l.id FROM lexemes l JOIN lexical_links k ON k.source_id=l.id
        WHERE k.role IN ('component','participle','grammar') AND l.human_status!='kept' AND l.notes=''
        AND NOT EXISTS(SELECT 1 FROM senses WHERE lexeme_id=l.id)
        AND NOT EXISTS(SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=l.id)"""
        )
    }


def fold(db, words):
    """Collapse after filters. Never attribute a source-only reference to its target."""
    links = active(db)
    if not links:
        return words
    ids = {w.id for w in words}
    dependent = dependent_only(db)
    return [
        w
        for w in words
        if w.id not in links
        or (
            w.id not in dependent
            and not (
                links[w.id][1] in ("duplicate", "spelling") and links[w.id][0] in ids
            )
        )
    ]


def connected(db, wid):
    related = []
    for src, dst, role in _current_links(db):
        if dst == wid:
            related.append((src, role, False))
        if src == wid and dst:
            related.append((dst, role, True))
    output = []
    for other, role, canonical in related:
        word = repair.rows(db, "SELECT id,lemma,pos FROM lexemes WHERE id=?", (other,))[
            0
        ]
        output.append(dict(word, role=role, canonical=canonical))
    return output
