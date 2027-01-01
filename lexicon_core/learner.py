"""Read-only lexical snapshots. Each teaching group refers to original sense IDs."""

import json
import re

from . import repair, learner_usage

ENTRY_GUIDANCE = """Teach what is specific to this headword or construction.
Leave general grammar to the grammar section. Omit regular conjugation,
declension, routine tense formation and explanations of the Russian zero
copula or its past and future forms. Do not list predictable variants.
Ordinary inflections may occur naturally in examples. Explain only a
lexically restricted form, irregularity, case requirement, idiomatic reading
or usage contrast that changes how the learner understands or uses the word.
If no such point is useful, leave the description empty.
"""

POLICY = (
    ENTRY_GUIDANCE + """Organize meanings for an English-speaking learner of Russian.
Choose the smallest set of distinct concepts that preserves every useful contrast.
Count meanings in Russian, not translations in English. Put translation alternatives
together. Explain differences due to a noun, collocation, preposition, construction,
register or English phrasing as usage within a meaning. For example русско-китайский
in a bilingual dictionary and a joint ballet has one core relational meaning.
Explain translation direction in usage. Treat слева with motion and location together.
Preserve independent conventional figurative, grammatical and specialist senses.
Keep картина as painting distinct from film, and a physical nucleus distinct from
a reactor core. For идти distinguish motion, precipitation and time when evidenced.
Do not invent unseen dictionary meanings or flatten distinctions simply to reduce
the count. Preserve stress contrasts, technical terms and sense-specific links.
Never quote or imitate a dictionary definition. Write original short English glosses.
"""
)
SCHEMA = 1


def snapshots(db, only=None):
    """Use the same fields for a worker snapshot and on-demand invalidation."""
    args = () if only is None else (only,)
    where = "" if only is None else " AND l.id=?"
    words = {}
    for item in repair.rows(
        db,
        """SELECT l.id,l.lemma,l.pos,l.aspect,l.entry_type,l.human_status
            FROM lexemes l WHERE l.human_status!='hidden'""" + where + " ORDER BY l.id",
        args,
    ):
        words[item["id"]] = dict(**item, senses=[], links=[], citations=[])
    if not words:
        return {}
    by_id = {}
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    for s in repair.rows(
        db,
        """SELECT s.id,s.lexeme_id,s.meaning,s.description
            FROM senses s JOIN lexemes l ON l.id=s.lexeme_id
            WHERE s.active=1 AND l.human_status!='hidden'""" + where + " ORDER BY s.id",
        args,
    ):
        wid = s.pop("lexeme_id")
        s.update(examples=[], patterns=[], tags=[], readings=[], curated=False)
        by_id[s["id"]] = s
        words[wid]["senses"].append(s)
    if "content_origins" in tables:
        origins = {
            o["record_id"]: o
            for o in repair.rows(
                db,
                "SELECT * FROM content_origins WHERE record_type='senses'"
                + (
                    ""
                    if only is None
                    else " AND record_id IN (SELECT id FROM senses WHERE lexeme_id=?)"
                ),
                args,
            )
        }
        for sid, s in by_id.items():
            o = origins.get(sid)
            if o:
                h = repair.fingerprint(repair.record_content("senses", s))
                s["curated"] = (
                    o["origin"] in ("manual", "human")
                    or o["reviewed_hash"] == h
                    or o["content_hash"] != h
                )

    child = (
        ""
        if only is None
        else " AND sense_id IN (SELECT id FROM senses WHERE lexeme_id=?)"
    )
    for sid, ru, en in db.execute(
        "SELECT sense_id,russian,english FROM examples WHERE active=1"
        + child
        + " ORDER BY id",
        args,
    ):
        if sid in by_id:
            by_id[sid]["examples"].append([ru, en])
    for sid, p in db.execute(
        "SELECT sense_id,pattern FROM patterns WHERE active=1" + child + " ORDER BY id",
        args,
    ):
        if sid in by_id:
            by_id[sid]["patterns"].append(p)
    for sid, category, tag in db.execute(
        """SELECT sense_id,category,name FROM sense_tags
                JOIN tags ON tags.id=sense_tags.tag_id WHERE 1"""
        + child
        + " ORDER BY tag_id",
        args,
    ):
        if sid in by_id:
            by_id[sid]["tags"].append([category, tag])
    if "sense_pronunciations" in tables:
        for sid, r in db.execute(
            """SELECT sense_id,stressed FROM sense_pronunciations
                JOIN lexeme_pronunciations ON pronunciation_id=lexeme_pronunciations.id WHERE 1"""
            + child
            + " ORDER BY pronunciation_id",
            args,
        ):
            if sid in by_id:
                by_id[sid]["readings"].append(r)
    for rid, a, b, kind, sa, sb in db.execute(
        """SELECT id,source_lexeme_id,target_lexeme_id,
             relation_type,source_sense_id,target_sense_id FROM lexeme_relations"""
        + ("" if only is None else " WHERE source_lexeme_id=? OR target_lexeme_id=?")
        + " ORDER BY id",
        args * 2,
    ):
        for wid, sid in ((a, sa), (b, sb)):
            if wid in words:
                words[wid]["links"].append([rid, kind, sid])
    for wid, pid, context in db.execute(
        """SELECT lexeme_id,page_id,substr(context,1,420)
            FROM lexeme_pages WHERE length(trim(context))>0"""
        + ("" if only is None else " AND lexeme_id=?")
        + " ORDER BY lexeme_id,count DESC,page_id,surface,context",
        args,
    ):
        if wid in words and len(words[wid]["citations"]) < 4:
            words[wid]["citations"].append([pid, context])
    return words


def guard(word, groups):
    if word.get("human_status") in ("kept", "followup"):
        return "An editor has marked this entry as kept or for follow-up."
    indexed = {s["id"]: s for s in word["senses"]}
    for group in groups:
        senses = [indexed[k] for k in group["ids"]]
        if any(s["curated"] for s in senses):
            return "An editor has reviewed or changed this definition."
        if len(senses) < 2:
            continue
        if len({tuple(s["readings"]) for s in senses}) > 1:
            return "The readings differ."
        if len({tuple(tuple(t) for t in s["tags"]) for s in senses}) > 1:
            return "The original usage or subject labels differ."
        if any(sid in group["ids"] for _, _, sid in word["links"]):
            return "A relationship depends on this particular meaning."
    return ""


def corpus_identity(word):
    return repair.fingerprint([word[k] for k in ("id", "lemma", "pos", "entry_type")])


def corpus_digest(record):
    return repair.fingerprint(
        [record[k] for k in ("identity", "fresh", "seen", "witnesses")]
    )


REFERENCE_SECTIONS = ("verbs", "nominals", "expressions", "terms")


def reading_groups(card):
    """Materialize the same organized view for preview, publication and search."""
    groups = []
    for block in card["layout"]:
        uses = [dict(card["senses"][i - 1], number=i) for i in block["uses"]]
        lead = uses[0]
        tags = {
            k: list(dict.fromkeys(t for u in uses for t in u["tags"][k]))
            for k in lead["tags"]
        }
        groups.append(
            dict(
                ids=[],
                key=lead["key"],
                section=block["section"],
                government=block.get("government", []),
                items=learner_usage.pattern_items(card, block),
                **(
                    {"abbreviation": dict(card["abbreviation"])}
                    if card.get("abbreviation")
                    else {}
                ),
                meaning=block["meaning"],
                alternatives=[],
                usage=[block["description"]] if block["description"] else [],
                examples=lead["examples"][:1],
                patterns=block["patterns"],
                tags=tags,
                uses=uses,
            )
        )
    # Preserve relative order and each group's identity across refreshes.
    return sorted(groups, key=lambda g: g["section"] in REFERENCE_SECTIONS)


def meaning_count(card):
    return sum(g["section"] not in REFERENCE_SECTIONS for g in card.get("layout", []))


def corpus_groups(db, wid, record):
    """A new book may add witnesses without hiding the established card."""
    from . import learner_sources

    row = db.execute(
        "SELECT id,lemma,pos,entry_type FROM lexemes WHERE id=? AND human_status!='hidden'",
        (wid,),
    ).fetchone()
    if (
        not row
        or record["schema"] != SCHEMA
        or record["identity"] != repair.fingerprint(list(row))
        or record["digest"] != corpus_digest(record)
    ):
        return []
    current = learner_sources.dependencies(db, only=wid, components=True).get(wid, [])
    if not record["witnesses"] or not set(record["witnesses"]).issubset(current):
        return []
    if record["fresh"].get("layout"):
        groups = reading_groups(record["fresh"])
        learner_usage.link_expressions(db, {wid: groups})
        return groups
    return [
        dict(
            ids=[],
            key=s["key"],
            meaning=s["meaning"],
            alternatives=[],
            usage=[s["description"]] if s["description"] else [],
            patterns=s["patterns"],
            tags=s["tags"],
            examples=s["examples"],
        )
        for s in record["fresh"]["senses"]
    ]


def current(root, db, wid):
    """A missing, stale or interrupted release falls back to ordinary cards."""
    try:
        pointer = root / "active.json"
        if not pointer.is_file():
            return None
        state = json.loads(pointer.read_text())
        version = state["revision"]
        corpus = state.get("strategy") == "corpus"
        if not re.fullmatch("[a-f0-9]{64}", version):
            return [] if corpus else None
        path = root / "releases" / version / f"{wid}.json"
        if not path.is_file():
            return [] if corpus else None
        record = json.loads(path.read_text())
        if corpus:
            return corpus_groups(db, wid, record)
        word = snapshots(db, wid).get(wid)
        if (
            not word
            or record["schema"] != SCHEMA
            or repair.fingerprint(word) != record["source"]
        ):
            return None
        if "dependencies" in record:
            from . import learner_sources

            if (
                learner_sources.dependencies(db, only=wid).get(wid)
                != record["dependencies"]
            ):
                return None
        ids = [i for g in record["groups"] for i in g["ids"]]
        if sorted(ids) != [s["id"] for s in word["senses"]] or guard(
            word, record["groups"]
        ):
            return None
        return record["groups"]
    except (ValueError, KeyError, TypeError, OSError):
        return None
