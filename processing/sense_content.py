"""Compare teaching content without inferring identity from a short translation."""

from collections import defaultdict
from typing import NamedTuple

from lexicon_core import repair, russian_text


class Content(NamedTuple):
    meaning: str
    description: str
    tags: tuple
    patterns: tuple
    examples: tuple


def staged_key(sense):
    """Use the values written by workflow.insert_senses, independent of list order."""
    return Content(
        sense["meaning"].strip(),
        sense.get("description", "").strip(),
        tuple(sorted((k, v) for k, values in sense["tags"].items() for v in values)),
        tuple(sorted(russian_text.generated(p.strip()) for p in sense["patterns"])),
        tuple(
            sorted(
                (russian_text.generated(e["russian"].strip()), e["english"].strip())
                for e in sense["examples"]
            )
        ),
    )


def distinct(senses):
    """Retain the first copy and point every old suggestion index at its owner."""
    positions, owners, kept = {}, {}, []
    for index, sense in enumerate(senses):
        key = staged_key(sense)
        if key not in positions:
            positions[key] = len(kept)
            kept.append(sense)
        owners[index] = positions[key]
    return kept, owners


def _children(db, sql, ids):
    rows = defaultdict(list)
    for sid, *values in db.execute(sql):
        if sid in ids:
            rows[sid].append(tuple(values) if len(values) > 1 else values[0])
    return {sid: tuple(sorted(items)) for sid, items in rows.items()}


def describe_repeats(db, groups):
    """Compare current visible material only. Matching content never licenses deletion."""
    members = [sorted(map(int, g["row_ids"].split(","))) for g in groups]
    ids = {sid for group in members for sid in group}
    if not ids:
        return []
    tags = _children(
        db,
        """SELECT st.sense_id,t.category,t.name FROM sense_tags st
                       JOIN tags t ON t.id=st.tag_id""",
        ids,
    )
    patterns = _children(
        db, "SELECT sense_id,pattern FROM patterns WHERE active=1", ids
    )
    examples = _children(
        db, "SELECT sense_id,russian,english FROM examples WHERE active=1", ids
    )
    linked = {
        sid
        for pair in db.execute(
            "SELECT source_sense_id,target_sense_id FROM lexeme_relations"
        )
        for sid in pair
        if sid in ids
    }
    records = {}
    for sid, wid, lemma, pos, meaning, description in db.execute("""
        SELECT s.id,l.id,l.lemma,l.pos,s.meaning,s.description FROM senses s
        JOIN lexemes l ON l.id=s.lexeme_id WHERE s.active=1"""):
        if sid in ids:
            records[sid] = (
                wid,
                lemma,
                pos,
                Content(
                    meaning,
                    description,
                    tags.get(sid, ()),
                    patterns.get(sid, ()),
                    examples.get(sid, ()),
                ),
            )
    result = []
    for group in members:
        wid, lemma, pos, sample = records[group[0]]
        copies = defaultdict(list)
        for sid in group:
            copies[records[sid][3]].append(sid)
        differences = [
            field
            for field in Content._fields
            if len({getattr(row, field) for row in copies}) > 1
        ]
        identical = [values for values in copies.values() if len(values) > 1]
        if identical:
            reason = "identical_content" if len(copies) == 1 else "partial_repeat"
        elif "description" in differences or "meaning" in differences:
            reason = "wording_differs"
        elif "tags" in differences:
            reason = "tags_differ"
        else:
            reason = "usage_differs"
        result.append(
            dict(
                entry_id=wid,
                lemma=lemma,
                pos=pos,
                gloss=sample.meaning,
                sense_ids=group,
                reason=reason,
                differences=differences,
                identical_sets=identical,
                relationship_owners=sorted(linked.intersection(group)),
                content_hashes={
                    sid: repair.fingerprint(records[sid][3]) for sid in group
                },
            )
        )
    return result
