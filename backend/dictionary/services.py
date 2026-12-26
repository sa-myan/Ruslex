"""Database mutations for the existing lexicon schema.

Each public operation has its own transaction on the ``lexicon`` connection.
Never write dictionary tables through Django's default (accounts) database.
Input validation lives in ``validation.py``; these functions enforce data
relationships and return the API's established response shapes.
"""

from django.db import connections, transaction
from django.db.models import Q
from django.utils import timezone

from . import models
from .catalog import RELATIONS, STATUSES, SYMMETRIC, TAG_CATEGORIES
from lexicon_core import repair, relationships, word_usage
from .validation import (
    BadRequest,
    external_url,
    fail,
    fields,
    identifier,
    identity,
    russian_value,
    string,
)

LEXICON = "lexicon"
RECORD_MODELS = {
    "senses": models.Sense,
    "examples": models.Example,
    "patterns": models.Pattern,
}
RECORD_FIELDS = {
    "senses": ("meaning", "description"),
    "examples": ("russian", "english"),
    "patterns": ("pattern",),
}
IDENTITY_FIELDS = {"lemma", "pos", "entry_type", "aspect", "animacy"}
EDITABLE_WORD_FIELDS = IDENTITY_FIELDS | {"human_status", "notes", "metadata"}


def word(word_id: int) -> models.Lexeme:
    entry = models.Lexeme.objects.using(LEXICON).filter(pk=word_id).first()
    if entry is None:
        raise LookupError("Entry not found")
    return entry


def sense(word_id: int, sense_id: int, active: bool = False) -> models.Sense:
    matches = models.Sense.objects.using(LEXICON).filter(pk=sense_id, lexeme_id=word_id)
    if active:
        matches = matches.filter(active=1)

    result = matches.first()
    if result is None:
        raise LookupError("Sense not found under this entry")
    return result


def _check_entry_type_change(entry: models.Lexeme, values: dict) -> None:
    if values["entry_type"] == entry.entry_type:
        return

    components = models.ExpressionComponent.objects.using(LEXICON)
    if values["entry_type"] != "expression":
        if components.filter(expression_id=entry.id).exists():
            fail("Remove constituents before converting expression into a word")
    elif components.filter(word_id=entry.id).exists():
        fail("A word used by an expression cannot be converted")


def _check_aspect_links(entry: models.Lexeme, values: dict) -> None:
    relations = models.Relation.objects.using(LEXICON).filter(
        Q(source_lexeme_id=entry.id) | Q(target_lexeme_id=entry.id)
    )
    aspect_links = [rel for rel in relations if rel.relation_type == "aspect_pair"]

    if aspect_links and values["pos"] not in {"VERB", "INFN"}:
        fail("Remove aspect links before changing this verb's part of speech")

    for relation in aspect_links:
        other_id = (
            relation.target_lexeme_id
            if relation.source_lexeme_id == entry.id
            else relation.source_lexeme_id
        )
        other = word(other_id)
        if values["aspect"] not in {"perfective", "imperfective"} or {
            values["aspect"],
            other.aspect,
        } != {"perfective", "imperfective"}:
            fail("New aspect conflicts with an aspect pair")


@transaction.atomic(using=LEXICON)
def create_word(data: dict) -> dict:
    values = identity(data)
    conn = connections[LEXICON]
    conn.ensure_connection()
    if repair.suppressed(conn.connection, values["lemma"], values["pos"]):
        fail("This entry was deleted. Use Undo before adding it again")
    existing = (
        models.Lexeme.objects.using(LEXICON)
        .filter(lemma=values["lemma"], pos=values["pos"])
        .first()
    )

    if existing is not None:
        if existing.entry_type != values["entry_type"]:
            fail("Entry already exists with a different type")
        return {"id": existing.id, "lemma": existing.lemma, "pos": existing.pos}

    entry = models.Lexeme.objects.using(LEXICON).create(
        **values,
        human_status="unreviewed",
        notes="",
        created_at=timezone.now().strftime("%Y-%m-%d %H:%M:%S"),
    )
    return {"id": entry.id, "lemma": entry.lemma, "pos": entry.pos}


@transaction.atomic(using=LEXICON)
def update_word(word_id: int, data: dict) -> dict:
    entry = word(word_id)
    fields(data, EDITABLE_WORD_FIELDS)
    if not data:
        fail("Nothing to update")

    if IDENTITY_FIELDS.intersection(data):
        values = identity(data, entry)
        conn = connections[LEXICON]
        conn.ensure_connection()
        if repair.suppressed(conn.connection, values["lemma"], values["pos"]):
            fail("This identity was deleted. Use Undo first")
        _check_entry_type_change(entry, values)
        _check_aspect_links(entry, values)
        for name, value in values.items():
            setattr(entry, name, value)

    if "human_status" in data:
        if (
            not isinstance(data["human_status"], str)
            or data["human_status"] not in STATUSES
        ):
            fail("Invalid review status")
        entry.human_status = data["human_status"]

    if "notes" in data:
        notes = string(data, "notes", required=False, maxlen=5000)
        if notes is None:
            fail("Notes cannot be null")
        entry.notes = notes

    if "metadata" in data:
        metadata = data["metadata"]
        fields(metadata, {"category", "expansion", "reading"})
        conn = connections[LEXICON]
        conn.ensure_connection()
        if not repair.installed(conn.connection):
            fail("Run the core upgrade first")
        values = {
            key: string(metadata, key, required=False, maxlen=500) or ""
            for key in ("category", "expansion", "reading")
        }
        conn.connection.execute(
            "INSERT INTO lexeme_metadata VALUES(?,?,?,?) ON CONFLICT(lexeme_id) DO UPDATE SET category=excluded.category,expansion=excluded.expansion,reading=excluded.reading",
            (word_id, values["category"], values["expansion"], values["reading"]),
        )
    entry.save(using=LEXICON)
    return {
        "id": entry.id,
        "lemma": entry.lemma,
        "pos": entry.pos,
        "human_status": entry.human_status,
        "entry_type": entry.entry_type,
        "aspect": entry.aspect,
        "animacy": entry.animacy,
        "notes": entry.notes,
    }


def _record_parent(word_id: int, table: str, sense_id: int | None) -> dict:
    if table == "senses":
        return {"lexeme_id": word_id}
    if sense_id is None:
        fail("Parent sense required")
    sense(word_id, sense_id, active=True)
    return {"sense_id": sense_id}


@transaction.atomic(using=LEXICON)
def save_record(
    word_id: int,
    table: str,
    data: dict,
    *,
    record_id: int | None = None,
    sense_id: int | None = None,
    actor: str = "manual",
) -> dict:
    word(word_id)
    if table not in RECORD_MODELS:
        fail("Unknown record type")

    columns = RECORD_FIELDS[table]
    fields(data, (*columns, "pattern_ids") if table == "examples" else columns)
    coverage = data.get("pattern_ids") if table == "examples" else None
    if coverage is not None and (
        not isinstance(coverage, list)
        or any(type(i) is not int or i < 1 for i in coverage)
        or len(set(coverage)) != len(coverage)
    ):
        fail("Pattern IDs must be distinct positive integers")
    values = {
        column: string(data, column, required=index == 0) or ""
        for index, column in enumerate(columns)
    }
    parent = _record_parent(word_id, table, sense_id)
    if table in {"examples", "patterns"}:
        values[columns[0]] = russian_value(values[columns[0]])
    records = RECORD_MODELS[table].objects.using(LEXICON)

    if record_id is None:
        record = records.create(**parent, **values)
    else:
        record = records.filter(pk=record_id, **parent).first()
        if record is None:
            raise LookupError("Record not found under this sense")
        for name, value in values.items():
            setattr(record, name, value)
        record.save(using=LEXICON)

    conn = connections[LEXICON]
    conn.ensure_connection()
    if repair.installed(conn.connection):
        repair.set_origin(conn.connection, table, record.id, "human")
        if coverage is not None:
            selected = list(
                models.Pattern.objects.using(LEXICON)
                .filter(id__in=coverage, sense_id=sense_id, active=1)
                .values("id", "pattern")
            )
            if len(selected) != len(coverage):
                fail("Patterns must belong to the same active meaning")
            conn.connection.execute(
                "DELETE FROM example_patterns WHERE example_id=?", (record.id,)
            )
            for item in selected:
                conn.connection.execute(
                    "INSERT INTO example_patterns VALUES(?,?,?,?,?)",
                    (
                        record.id,
                        item["id"],
                        repair.fingerprint(
                            {"russian": record.russian, "english": record.english}
                        ),
                        repair.fingerprint({"pattern": item["pattern"]}),
                        "manual",
                    ),
                )
        conn.connection.execute(
            "UPDATE content_origins SET reviewed_hash=content_hash,reviewed_by=?,reviewed_at=? WHERE record_type=? AND record_id=?",
            (actor, repair.now(), table, record.id),
        )
    return {"id": record.id, **parent, **values, "active": record.active}


@transaction.atomic(using=LEXICON)
def set_active(
    word_id: int, table: str, record_id: int, active: bool, *, actor="manual"
) -> dict:
    if table not in RECORD_MODELS:
        fail("Invalid record type")
    if type(active) is not bool:
        fail("active must be boolean")
    word(word_id)

    records = RECORD_MODELS[table].objects.using(LEXICON)
    if table == "senses":
        records = records.filter(lexeme_id=word_id)
    else:
        sense_ids = (
            models.Sense.objects.using(LEXICON).filter(lexeme_id=word_id).values("id")
        )
        records = records.filter(sense_id__in=sense_ids)

    if not active and records.filter(pk=record_id).exists():
        conn = connections[LEXICON]
        conn.ensure_connection()
        if repair.installed(conn.connection):
            event = repair.remove(
                conn.connection,
                table,
                "id=?",
                (record_id,),
                actor=actor,
                reason=f"Deleted {table} record",
            )
            return {"id": record_id, "active": 0, "deleted": True, "undo_id": event}
    if not records.filter(pk=record_id).update(active=int(active)):
        raise LookupError("Record not found under this entry")
    return {"id": record_id, "active": int(active)}


@transaction.atomic(using=LEXICON)
def attach_tag(word_id: int, sense_id: int, data: dict) -> dict:
    sense(word_id, sense_id)
    fields(data, {"name", "category"})
    category = string(data, "category", maxlen=30)
    if category not in TAG_CATEGORIES:
        fail("Invalid tag category")
    name = string(data, "name", maxlen=48).casefold()

    tag, _ = models.Tag.objects.using(LEXICON).get_or_create(
        name=name, category=category
    )
    # sense_tags is a legacy composite-key table, not a managed Django model.
    with connections[LEXICON].cursor() as cursor:
        cursor.execute(
            "INSERT OR IGNORE INTO sense_tags(sense_id,tag_id) VALUES(%s,%s)",
            [sense_id, tag.id],
        )
    return {"id": tag.id, "name": tag.name, "category": tag.category}


@transaction.atomic(using=LEXICON)
def detach_tag(word_id: int, sense_id: int, tag_id: int) -> dict:
    sense(word_id, sense_id)
    with connections[LEXICON].cursor() as cursor:
        cursor.execute(
            "DELETE FROM sense_tags WHERE sense_id=%s AND tag_id=%s",
            [sense_id, tag_id],
        )
        if not cursor.rowcount:
            raise LookupError("Tag not attached to this sense")
    return {"removed": True}


def _relation_endpoints(
    word_id: int,
    other_id: int,
    own_sense_id: int | None,
    other_sense_id: int | None,
    kind: str,
    previous: models.Relation | None,
) -> tuple[int, int, int | None, int | None]:
    """Preserve the direction of edits to an incoming derivation relation.

    Symmetric relations, including aspect pairs, use ascending lexeme IDs.
    Do not arbitrarily reverse a directional derivation during editing.
    """
    source, target = word_id, other_id
    if (
        previous is not None
        and previous.relation_type == "derivation"
        and kind == "derivation"
        and previous.target_lexeme_id == word_id
    ):
        source, target = target, source
        own_sense_id, other_sense_id = other_sense_id, own_sense_id

    if kind in SYMMETRIC and source > target:
        source, target = target, source
        own_sense_id, other_sense_id = other_sense_id, own_sense_id

    return source, target, own_sense_id, other_sense_id


@transaction.atomic(using=LEXICON)
def save_relation(word_id: int, data: dict, relation_id: int | None = None) -> dict:
    fields(
        data,
        {
            "target_lexeme_id",
            "relation_type",
            "source_sense_id",
            "target_sense_id",
            "notes",
            "explanation",
        },
    )
    own = word(word_id)
    other = word(identifier(data, "target_lexeme_id"))
    if "hidden" in (own.human_status, other.human_status):
        fail("Cannot link a hidden entry")
    if own.id == other.id:
        fail("Cannot link an entry to itself")

    kind = string(data, "relation_type", maxlen=20)
    if kind not in RELATIONS:
        fail("Unknown relationship type")
    if kind == "aspect_pair" and not (
        own.pos in {"VERB", "INFN"}
        and other.pos in {"VERB", "INFN"}
        and {own.aspect, other.aspect} == {"perfective", "imperfective"}
    ):
        fail("Aspect pairs require verbs with opposite known aspects")

    own_sense = identifier(data, "source_sense_id", nullable=True)
    other_sense = identifier(data, "target_sense_id", nullable=True)
    if own_sense:
        sense(word_id, own_sense, active=True)
    if other_sense:
        sense(other.id, other_sense, active=True)

    old = None
    if relation_id is not None:
        old = models.Relation.objects.using(LEXICON).filter(pk=relation_id).first()
        if old is None or word_id not in (old.source_lexeme_id, old.target_lexeme_id):
            raise LookupError("Relationship not attached to this entry")

    explanation = string(data, "explanation", required=False, maxlen=3000)
    if explanation and kind != "paronym":
        fail("A difference in usage belongs to a paronym relationship")
    source, target, source_sense, target_sense = _relation_endpoints(
        word_id, other.id, own_sense, other_sense, kind, old
    )
    values = {
        "source_lexeme_id": source,
        "target_lexeme_id": target,
        "relation_type": kind,
        "source_sense_id": source_sense,
        "target_sense_id": target_sense,
        "notes": string(data, "notes", required=False, maxlen=3000) or "",
    }
    try:
        relationships.check_change(
            connections[LEXICON].connection,
            source, target, kind, source_sense, target_sense,
            replacing=relation_id,
        )
    except ValueError as exc:
        fail(str(exc))
    if old is None:
        relation = models.Relation.objects.using(LEXICON).create(**values)
    else:
        for name, value in values.items():
            setattr(old, name, value)
        old.save(using=LEXICON)
        relation = old

    # Older clients may omit this field; keep the saved explanation on edits.
    if "explanation" in data or old is None:
        relation.explanation = explanation or ""
        relation.save(using=LEXICON, update_fields=["explanation"])
    return {"id": relation.id, **values, "explanation": relation.explanation}


@transaction.atomic(using=LEXICON)
def remove_relation(word_id: int, relation_id: int) -> dict:
    relation = models.Relation.objects.using(LEXICON).filter(pk=relation_id).first()
    if relation is None or word_id not in (
        relation.source_lexeme_id,
        relation.target_lexeme_id,
    ):
        raise LookupError("Relation not found under this entry")
    relation.delete(using=LEXICON)
    return {"removed": True}


@transaction.atomic(using=LEXICON)
def save_component(word_id: int, data: dict, component_id: int | None = None) -> dict:
    fields(data, {"word_id", "position", "surface", "notes"})
    expression = word(word_id)
    target = word(identifier(data, "word_id"))
    if expression.entry_type != "expression" or target.entry_type not in {
        "word",
        "abbreviation",
    }:
        fail("An expression can only contain words or abbreviations")

    values = {
        "expression_id": word_id,
        "word_id": target.id,
        "position": identifier(data, "position"),
        "surface": russian_value(
            string(data, "surface", required=False, maxlen=120) or ""
        ),
        "notes": string(data, "notes", required=False, maxlen=3000) or "",
    }
    if values["surface"] and not word_usage.compatible(target.lemma, target.pos, values["surface"]):
        fail("Choose the headword for this actual component form")
    records = models.ExpressionComponent.objects.using(LEXICON)
    if component_id is None:
        component = records.create(**values)
    else:
        component = records.filter(pk=component_id, expression_id=word_id).first()
        if component is None:
            raise LookupError("Constituent not attached to this expression")
        for name, value in values.items():
            setattr(component, name, value)
        component.save(using=LEXICON)

    return {"id": component.id, **values}


@transaction.atomic(using=LEXICON)
def remove_component(word_id: int, component_id: int) -> dict:
    component = (
        models.ExpressionComponent.objects.using(LEXICON)
        .filter(pk=component_id, expression_id=word_id)
        .first()
    )
    if component is None:
        raise LookupError("Constituent not attached to this expression")
    component.delete(using=LEXICON)
    return {"removed": True}


@transaction.atomic(using=LEXICON)
def save_external_link(word_id: int, data: dict, link_id: int | None = None) -> dict:
    word(word_id)
    fields(data, {"label", "url"})
    values = {
        "label": string(data, "label", maxlen=80),
        "url": external_url(data),
    }
    records = models.ExternalLink.objects.using(LEXICON)
    if link_id is None:
        link = records.create(lexeme_id=word_id, **values)
    else:
        link = records.filter(pk=link_id, lexeme_id=word_id).first()
        if link is None:
            raise LookupError("Link not attached to entry")
        for name, value in values.items():
            setattr(link, name, value)
        link.save(using=LEXICON)

    return {"id": link.id, "lexeme_id": word_id, **values}


@transaction.atomic(using=LEXICON)
def remove_external_link(word_id: int, link_id: int) -> dict:
    link = (
        models.ExternalLink.objects.using(LEXICON)
        .filter(pk=link_id, lexeme_id=word_id)
        .first()
    )
    if link is None:
        raise LookupError("Link not attached to entry")
    link.delete(using=LEXICON)
    return {"removed": True}
