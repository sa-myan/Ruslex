"""Serialize complete dictionary entries without modifying data.

Entry notes are public. Notes on relations and expression constituents remain
private to authenticated readers, as established in the existing API.
"""

from collections import defaultdict
from django.db import connections
from lexicon_core import repair, families

from django.db.models import Q

from .models import (
    Example,
    ExpressionComponent,
    ExternalLink,
    Lexeme,
    Pattern,
    Relation,
    Sense,
)
from .query_helpers import display_name, name_kinds, LEXICON, legacy_rows, one, tags_for_senses
from .pronunciation import pronunciations_for, display_lemma, sense_ids_for
from .abbreviation_display import display as display_abbreviation
from lexicon_core.learner_usage import entry_type as reading_type
from .inflections import for_entry as inflected_forms


def _sense_rows(word_id: int, *, include_archived: bool = False) -> list[dict]:
    senses = list(
        Sense.objects.using(LEXICON)
        .filter(lexeme_id=word_id)
        .filter(**({} if include_archived else {"active": 1}))
        .order_by("-active", "id")
    )
    ids = [item.id for item in senses]
    tags_by_sense = tags_for_senses(ids)

    examples = defaultdict(list)
    example_records = (
        Example.objects.using(LEXICON)
        .filter(sense_id__in=ids, **({} if include_archived else {"active": 1}))
        .order_by("-active", "id")
    )
    for example in example_records:
        examples[example.sense_id].append(
            {
                "id": example.id,
                "sense_id": example.sense_id,
                "russian": example.russian,
                "english": example.english,
                "active": example.active,
            }
        )

    patterns = defaultdict(list)
    pattern_records = (
        Pattern.objects.using(LEXICON)
        .filter(sense_id__in=ids, **({} if include_archived else {"active": 1}))
        .order_by("-active", "id")
    )
    for pattern in pattern_records:
        patterns[pattern.sense_id].append(
            {
                "id": pattern.id,
                "sense_id": pattern.sense_id,
                "pattern": pattern.pattern,
                "active": pattern.active,
            }
        )

    result = [
        {
            "id": item.id,
            "lexeme_id": item.lexeme_id,
            "meaning": item.meaning,
            "description": item.description,
            "active": item.active,
            "tags": tags_by_sense.get(item.id, []),
            "examples": examples[item.id],
            "patterns": patterns[item.id],
        }
        for item in senses
    ]
    conn = connections[LEXICON]
    conn.ensure_connection()
    db = conn.connection
    if repair.installed(db):
        for sense in result:
            for table, items in [
                ("senses", [sense]),
                ("examples", sense["examples"]),
                ("patterns", sense["patterns"]),
            ]:
                for record in items:
                    record.update(repair.origin(db, table, record))
            for example in sense["examples"]:
                example["pattern_ids"] = [
                    r["pattern_id"]
                    for r in repair.rows(
                        db,
                        "SELECT * FROM example_patterns WHERE example_id=?",
                        (example["id"],),
                    )
                    if r["example_hash"]
                    == repair.fingerprint(repair.record_content("examples", example))
                    and any(
                        p["id"] == r["pattern_id"]
                        and r["pattern_hash"]
                        == repair.fingerprint(repair.record_content("patterns", p))
                        for p in sense["patterns"]
                    )
                ]
    return result


def learner_category(entry):
    if entry.pos in {"NPRO", "PRON"}:
        return "Pronoun"
    from .query_helpers import legacy_rows

    tags = legacy_rows(
        "SELECT t.name FROM tags t JOIN sense_tags st ON st.tag_id=t.id JOIN senses s ON s.id=st.sense_id WHERE s.lexeme_id=%s AND s.active=1",
        [entry.id],
    )
    if any("pronoun" in t["name"] for t in tags):
        return "Pronoun"
    custom = metadata_for(entry.id).get("category")
    if custom:
        return custom
    from .catalog import PARTS_OF_SPEECH

    return {
        "VERB": "Verb",
        "INFN": "Verb",
        "ADJF": "Adjective",
        "ADJS": "Adjective · short form",
        "PRTF": "Participle",
        "PRTS": "Participle · short form",
        "GRND": "Verbal adverb",
    }.get(entry.pos, dict(PARTS_OF_SPEECH).get(entry.pos, entry.pos))


def metadata_for(word_id):
    conn = connections[LEXICON]
    conn.ensure_connection()
    if not repair.installed(conn.connection):
        return {}
    found = repair.rows(
        conn.connection,
        "SELECT category,expansion,reading FROM lexeme_metadata WHERE lexeme_id=?",
        (word_id,),
    )
    return found[0] if found else {}


def construction_links(word_id):
    if not legacy_rows(
        "SELECT 1 FROM sqlite_master WHERE name='construction_expression_links'"
    ):
        return []
    return legacy_rows(
        """SELECT DISTINCT c.id,c.pattern,c.meaning FROM constructions c
        JOIN construction_expression_links x ON x.construction_id=c.id
        WHERE c.human_status='kept' AND (x.expression_id=%s OR x.expression_id IN
          (SELECT ec.expression_id FROM expression_components ec JOIN lexemes l ON l.id=ec.expression_id
           WHERE ec.word_id=%s AND l.human_status!='hidden')) ORDER BY c.pattern""",
        [word_id, word_id],
    )


def _relation_rows(word_id: int, private_notes: bool) -> list[dict]:
    relations = list(
        Relation.objects.using(LEXICON)
        .filter(Q(source_lexeme_id=word_id) | Q(target_lexeme_id=word_id))
        .order_by("id")
    )
    other_ids = {
        (
            rel.target_lexeme_id
            if rel.source_lexeme_id == word_id
            else rel.source_lexeme_id
        )
        for rel in relations
    }
    others = {
        item.id: item
        for item in Lexeme.objects.using(LEXICON)
        .filter(id__in=other_ids)
        .exclude(human_status="hidden")
    }
    other_sense_ids = {
        rel.target_sense_id if rel.source_lexeme_id == word_id else rel.source_sense_id
        for rel in relations
    }
    other_senses = Sense.objects.using(LEXICON).in_bulk(
        [item for item in other_sense_ids if item]
    )

    connection = connections[LEXICON]
    connection.ensure_connection()
    origins = families.relation_origins(
        connection.connection, [r.id for r in relations]
    )
    rows = []
    for relation in relations:
        outgoing = relation.source_lexeme_id == word_id
        other_id = relation.target_lexeme_id if outgoing else relation.source_lexeme_id
        other = others.get(other_id)
        if other is None:
            continue
        if (
            relation.source_sense_id
            and not Sense.objects.using(LEXICON)
            .filter(id=relation.source_sense_id, active=1)
            .exists()
        ):
            continue
        if (
            relation.target_sense_id
            and not Sense.objects.using(LEXICON)
            .filter(id=relation.target_sense_id, active=1)
            .exists()
        ):
            continue
        other_sense_id = (
            relation.target_sense_id if outgoing else relation.source_sense_id
        )
        rows.append(
            {
                "id": relation.id,
                **origins.get(relation.id, {}),
                "source_lexeme_id": relation.source_lexeme_id,
                "target_lexeme_id": relation.target_lexeme_id,
                "relation_type": relation.relation_type,
                "source_sense_id": relation.source_sense_id,
                "target_sense_id": relation.target_sense_id,
                "direction": "outgoing" if outgoing else "incoming",
                # Only entry notes are public. Relationship notes stay private.
                "notes": relation.notes if private_notes else "",
                "explanation": (
                    relation.explanation if relation.relation_type == "paronym" else ""
                ),
                "ai_explanation": (
                    relation.ai_explanation
                    if relation.relation_type == "paronym"
                    else ""
                ),
                "other_id": other.id,
                "other_lemma": other.lemma,
                "other_pos": other.pos,
                "other_aspect": other.aspect,
                "other_entry_type": other.entry_type,
                "other_sense_meaning": (
                    other_senses[other_sense_id].meaning
                    if other_sense_id in other_senses
                    else None
                ),
            }
        )
    rows.sort(
        key=lambda row: (
            {"aspect_pair": 0, "paronym": 1}.get(row["relation_type"], 2),
            row["relation_type"],
            row["other_lemma"],
            row["id"],
        )
    )
    return rows


def _component_rows(word_id: int, private_notes: bool) -> tuple[list[dict], list[dict]]:
    components = list(
        ExpressionComponent.objects.using(LEXICON)
        .filter(
            expression_id=word_id,
            word__human_status__in=("kept", "unreviewed", "followup"),
        )
        .order_by("position", "id")
    )
    component_words = Lexeme.objects.using(LEXICON).in_bulk(
        {item.word_id for item in components}
    )
    component_rows = [
        {
            "id": item.id,
            "expression_id": item.expression_id,
            "word_id": item.word_id,
            "position": item.position,
            "surface": item.surface,
            "notes": item.notes if private_notes else "",
            "word_lemma": component_words[item.word_id].lemma,
            "word_pos": component_words[item.word_id].pos,
        }
        for item in components
    ]

    used_in = list(
        ExpressionComponent.objects.using(LEXICON)
        .filter(
            word_id=word_id,
            expression__human_status__in=("kept", "unreviewed", "followup"),
        )
        .order_by("position")
    )
    expressions = Lexeme.objects.using(LEXICON).in_bulk(
        {item.expression_id for item in used_in}
    )
    occurs_in = [
        {
            "id": item.id,
            "position": item.position,
            "surface": item.surface,
            "expression_id": item.expression_id,
            "expression_lemma": expressions[item.expression_id].lemma,
        }
        for item in used_in
    ]
    return component_rows, occurs_in


def _entry_book_references(word_id: int) -> list[dict]:
    from .query_helpers import book_reference_table

    table = book_reference_table()
    return legacy_rows(
        f"""SELECT b.id book_id,b.title,b.edition,COUNT(DISTINCT p.id) page_count,
            COUNT(DISTINCT CASE WHEN EXISTS(
                SELECT 1 FROM lexeme_pages e WHERE e.lexeme_id=r.lexeme_id AND e.page_id=r.page_id
            ) THEN p.id END) verified_page_count
            FROM {table} r JOIN pages p ON p.id=r.page_id JOIN books b ON b.id=p.book_id
            WHERE r.lexeme_id=%s GROUP BY b.id ORDER BY b.title,b.id""",
        [word_id],
    )


def source_readings(rows):
    """Display a reading alongside immutable source text, including on older imports."""
    from lexicon_core.russian_text import ocr_reading

    for row in rows:
        raw = row.get("context")
        if raw and (reading := ocr_reading(raw)) != raw:
            row["reading"] = reading
    return rows


def _entry_source_sample(word_id: int) -> tuple[list[dict], dict]:
    sample = legacy_rows(
        """SELECT b.id book_id, b.title, b.edition, p.id AS page_id, p.pdf_page, p.printed_page,
                  lp.surface, lp.context, lp.count
           FROM lexeme_pages lp
           JOIN pages p ON p.id = lp.page_id
           JOIN books b ON b.id = p.book_id
           WHERE lp.lexeme_id = %s ORDER BY b.title,p.pdf_page,lp.surface LIMIT 10""",
        [word_id],
    )
    totals = one(
        "SELECT COUNT(*) n, COUNT(DISTINCT page_id) p "
        "FROM lexeme_pages WHERE lexeme_id=%s",
        [word_id],
    )
    return source_readings(sample), totals


def _participial_rows(word_id: int) -> dict | None:
    """Optional metadata from the separately installed participial links table."""
    from django.db import connections

    with connections[LEXICON].cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='participial_links'"
        )
        if cursor.fetchone() is None:
            return None
    own = legacy_rows(
        """SELECT pl.verb_id,v.lemma AS verb_lemma,pl.full_participle_id,
                  f.lemma AS full_participle_lemma,pl.tense,pl.voice
           FROM participial_links pl JOIN lexemes v ON v.id=pl.verb_id
           LEFT JOIN lexemes f ON f.id=pl.full_participle_id
           WHERE pl.participle_id=%s AND v.human_status!='hidden' AND (f.id IS NULL OR f.human_status!='hidden')""",
        [word_id],
    )
    derived = legacy_rows(
        """SELECT l.id,l.lemma,l.pos,pl.tense,pl.voice
           FROM participial_links pl JOIN lexemes l ON l.id=pl.participle_id
           WHERE pl.verb_id=%s AND l.human_status!='hidden'
           ORDER BY l.lemma,l.pos,l.id""",
        [word_id],
    )
    return {
        "parent": own[0] if own else None,
        "derived": derived,
    }


def _spelling_details(db, word_id, links, private_notes):
    """Show word-level links on the canonical page, retaining the actual editor target."""
    relations = _relation_rows(word_id, private_notes)
    memberships = families.memberships(db, word_id)
    variants = {link["id"]: link["lemma"] for link in links
                if link["role"] == "spelling" and not link["canonical"]}
    seen = {(r["other_id"], r["relation_type"]) for r in relations}
    family_ids = {m["family_id"] for m in memberships}
    for source, lemma in variants.items():
        via = {"id": source, "lemma": lemma}
        for row in _relation_rows(source, private_notes):
            own = "source_sense_id" if row["direction"] == "outgoing" else "target_sense_id"
            key = (row["other_id"], row["relation_type"])
            if row[own] or key in seen or row["other_id"] in variants or row["other_id"] == word_id:
                continue
            relations.append(dict(row, via_spelling=via))
            seen.add(key)
        for row in families.memberships(db, source):
            if row["family_id"] not in family_ids:
                memberships.append(dict(row, via_spelling=via))
                family_ids.add(row["family_id"])
    return relations, memberships


def detail(word_id: int, *, private_notes: bool = False) -> dict:
    entry = Lexeme.objects.using(LEXICON).filter(pk=word_id).first()
    if entry is None:
        conn = connections[LEXICON]
        conn.ensure_connection()
        if repair.installed(conn.connection):
            redirected = repair.rows(
                conn.connection,
                "SELECT new_id FROM lexeme_redirects WHERE old_id=?",
                (word_id,),
            )
            if redirected:
                return detail(redirected[0]["new_id"], private_notes=private_notes)
        raise LookupError("Entry not found")
    if entry.human_status == "hidden":
        raise LookupError("Entry not found")

    components, occurs_in = _component_rows(word_id, private_notes)
    sources, totals = _entry_source_sample(word_id)
    references = _entry_book_references(word_id)
    readings = pronunciations_for([word_id]).get(word_id, [])
    associations = sense_ids_for([r["id"] for r in readings])
    for reading in readings:
        reading["sense_ids"] = associations.get(reading["id"], [])
    links = list(
        ExternalLink.objects.using(LEXICON)
        .filter(lexeme_id=word_id)
        .order_by("id")
        .values("id", "lexeme_id", "label", "url")
    )
    from lexicon_core import lexical
    db = connections[LEXICON].connection
    spellings = lexical.connected(db, word_id)
    relations, memberships = _spelling_details(db, word_id, spellings, private_notes)
    kind = name_kinds().get(entry.id)
    category = reading_type(entry.lemma, entry.pos, entry.entry_type)
    return {
        "reading_type": category,
        "id": entry.id,
        "lemma": entry.lemma,
        "identity_kind": kind,
        "lexical_links": spellings,
        "stressed_lemma": display_name(display_abbreviation(
            entry.lemma, category, display_lemma(entry.lemma, readings)
        ), kind),
        "pronunciations": readings,
        "word_forms": (
            inflected_forms(word_id)
            if entry.entry_type in ("word", "abbreviation")
            else []
        ),
        "participial": _participial_rows(word_id),
        "pos": entry.pos,
        "entry_type": entry.entry_type,
        "aspect": entry.aspect,
        "animacy": entry.animacy,
        "human_status": entry.human_status,
        "notes": entry.notes,  # Public entry notes, regardless of authentication.
        "created_at": entry.created_at,
        "senses": _sense_rows(word_id),
        "lexical_category": learner_category(entry),
        "metadata": metadata_for(word_id),
        "external_links": links,
        "relations": relations,
        "families": memberships,
        "components": components,
        "occurs_in": occurs_in,
        "constructions": construction_links(word_id),
        "book_references": references,
        "reference_page_count": sum(row["page_count"] for row in references),
        "sources": sources,
        "sources_total": totals["n"],
        "source_page_count": totals["p"],
    }
