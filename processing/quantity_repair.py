"""Consolidate only equivalent, uncurated quantity usages.

Keep the original sense and pattern IDs as inactive history. Reuse the
destination's identical pattern so example hashes and origins remain valid.
"""

import re
from lexicon_core import repair, word_usage as usage


def editable(db, table, row):
    origin = repair.origin(db, table, row)
    if origin["reviewed"] or origin["origin"] == "human":
        return False
    # A stale origin hash may indicate an editor changed the text.
    return (
        origin["origin"] != "unknown"
        or not db.execute(
            "SELECT 1 FROM content_origins WHERE record_type=? AND record_id=? AND (origin='human' OR reviewed_hash!='' OR content_hash!=?)",
            (table, row["id"], repair.fingerprint(repair.record_content(table, row))),
        ).fetchone()
    )


def _glosses(text):
    return set(re.split(r"\s*[,;/]\s*|\s+or\s+", text.casefold().strip()))


def _equivalent(lemma, meaning):
    core = {"много": {"many", "much"}, "мало": {"few", "little"}}[lemma]
    return (
        core
        <= _glosses(meaning)
        <= core | ({"a lot of"} if lemma == "много" else set())
    )


def _patterns(db, sid):
    return repair.rows(
        db, "SELECT * FROM patterns WHERE sense_id=? AND active=1", (sid,)
    )


def _same_pattern(db, sid, pattern):
    return [r["id"] for r in _patterns(db, sid) if r["pattern"] == pattern]


def _relation_updates(db, source, sid, target, dest, lemma):
    """Only a sense-specific antonym to the opposite quantity is transferable."""
    other = "мало" if lemma == "много" else "много"
    updates = []
    for rel in repair.rows(
        db,
        "SELECT * FROM lexeme_relations WHERE source_sense_id=? OR target_sense_id=?",
        (sid, sid),
    ):
        if rel["relation_type"] != "antonym" or rel["notes"] or rel["explanation"]:
            return None
        a, b = rel["source_lexeme_id"], rel["target_lexeme_id"]
        sa, sb = rel["source_sense_id"], rel["target_sense_id"]
        if sb == sid:
            a, b, sa, sb = b, a, sb, sa
        if (
            a != source
            or not db.execute(
                "SELECT 1 FROM lexemes WHERE id=? AND lemma=? AND pos IN ('ADVB','NUMR')",
                (b, other),
            ).fetchone()
        ):
            return None
        peers = [
            (wid, peer)
            for wid, peer in db.execute(
                """SELECT l.id,s.id FROM lexemes l JOIN senses s ON s.lexeme_id=l.id
            WHERE l.lemma=? AND l.pos='NUMR' AND l.entry_type='word' AND l.human_status!='hidden' AND s.active=1""",
                (other,),
            )
            if usage.quantity_pattern(
                other, [p["pattern"] for p in _patterns(db, peer)]
            )
        ]
        if len(peers) != 1 or (sb and (b, sb) != peers[0]):
            return None
        (left, ls), (right, rs) = sorted([(target, dest), peers[0]])
        if (
            updates
            or db.execute(
                """SELECT 1 FROM lexeme_relations WHERE relation_type='antonym'
            AND ((source_lexeme_id=? AND target_lexeme_id=?) OR (source_lexeme_id=? AND target_lexeme_id=?))""",
                (left, right, right, left),
            ).fetchone()
        ):
            return None
        updates.append((left, right, ls, rs, rel["id"]))
    return updates


def consolidation(db, lemma, row, target):
    sid, source = row["id"], row["lexeme_id"]
    patterns = _patterns(db, sid)
    if (
        not _equivalent(lemma, row["meaning"])
        or len(patterns) != 1
        or not editable(db, "patterns", patterns[0])
    ):
        return
    pattern = patterns[0]
    choices = []
    for dest in repair.rows(
        db, "SELECT * FROM senses WHERE lexeme_id=? AND active=1", (target,)
    ):
        if _equivalent(lemma, dest["meaning"]) and editable(db, "senses", dest):
            matches = _same_pattern(db, dest["id"], pattern["pattern"])
            if len(matches) == 1:
                choices.append((dest["id"], matches[0]))
    if len(choices) != 1:
        return
    dest, pid = choices[0]
    if db.execute(
        "SELECT tag_id FROM sense_tags WHERE sense_id=? EXCEPT SELECT tag_id FROM sense_tags WHERE sense_id=?",
        (sid, dest),
    ).fetchone():
        return
    relations = _relation_updates(db, source, sid, target, dest, lemma)
    if relations is None:
        return
    examples = repair.rows(
        db, "SELECT * FROM examples WHERE sense_id=? AND active=1", (sid,)
    )
    for example in examples:
        if (
            not editable(db, "examples", example)
            or usage.context_conflict(lemma, "NUMR", example["russian"])
            or db.execute(
                "SELECT 1 FROM example_patterns WHERE example_id=? AND (pattern_id!=? OR model='manual')",
                (example["id"], pattern["id"]),
            ).fetchone()
            or db.execute(
                "SELECT 1 FROM examples WHERE sense_id=? AND active=1 AND russian=?",
                (dest, example["russian"]),
            ).fetchone()
        ):
            return
    return dict(
        destination_sense=dest,
        source_pattern=pattern["id"],
        destination_pattern=pid,
        example_ids=[e["id"] for e in examples],
        relations=relations,
    )


def consolidate(db, move):
    for eid in move["example_ids"]:
        db.execute(
            "UPDATE examples SET sense_id=? WHERE id=?",
            (move["destination_sense"], eid),
        )
        db.execute(
            "UPDATE example_patterns SET pattern_id=? WHERE example_id=? AND pattern_id=?",
            (move["destination_pattern"], eid, move["source_pattern"]),
        )
    db.executemany(
        """UPDATE lexeme_relations SET source_lexeme_id=?,target_lexeme_id=?,
        source_sense_id=?,target_sense_id=? WHERE id=?""",
        move["relations"],
    )
    db.execute("UPDATE patterns SET active=0 WHERE id=?", (move["source_pattern"],))
    db.execute("UPDATE senses SET active=0 WHERE id=?", (move["sense_id"],))


def question_example(db, sid, eid, pos):
    """Require an independent English cue and a unique existing usage."""
    price = pos == "NUMR"
    target_pos = "ADVB" if price else "NUMR"
    source = repair.rows(db, "SELECT * FROM senses WHERE id=?", (sid,))[0]
    if not editable(db, "senses", source):
        return
    rows = repair.rows(db, "SELECT * FROM examples WHERE id=?", (eid,))
    if not rows or not editable(db, "examples", rows[0]):
        return
    example = rows[0]
    english = example["english"] or ""
    if price:
        if not re.search(r"\b(?:costs?|price|how much)\b", english, re.I):
            return
        cues = {"how much"}
    else:
        cues = set(re.findall(r"\b(?:how|so) (?:many|much)\b", english.lower()))
        if len({cue.split()[0] for cue in cues}) != 1:
            return
    choices = []
    for sense in repair.rows(
        db,
        """SELECT s.* FROM senses s JOIN lexemes l ON l.id=s.lexeme_id
        WHERE l.lemma='сколько' AND l.pos=? AND l.entry_type='word' AND l.human_status!='hidden' AND s.active=1""",
        (target_pos,),
    ):
        if not cues <= _glosses(sense["meaning"]) or not editable(db, "senses", sense):
            continue
        texts = [
            r[0]
            for r in db.execute(
                "SELECT russian FROM examples WHERE sense_id=? AND active=1",
                (sense["id"],),
            )
        ]
        if (
            any(usage.context_conflict("сколько", "NUMR", t) for t in texts)
            if price
            else usage.quantity_pattern(
                "сколько", [p["pattern"] for p in _patterns(db, sense["id"])]
            )
        ) and example["russian"] not in texts:
            choices.append(sense)
    if len(choices) == 1:
        s = choices[0]
        action = dict(
            action="example",
            source=sid,
            target=s["id"],
            example_id=eid,
            target_entry=s["lexeme_id"],
        )
        links = repair.rows(
            db, "SELECT * FROM example_patterns WHERE example_id=?", (eid,)
        )
        if not links:
            return action
        if len(links) != 1 or price:
            return
        link = links[0]
        if not link["model"] or link["model"].casefold().startswith(
            ("manual", "editor", "human")
        ):
            return
        patterns = [p for p in _patterns(db, sid) if p["id"] == link["pattern_id"]]
        if len(patterns) != 1:
            return
        pattern = patterns[0]
        if (
            not editable(db, "patterns", pattern)
            or not usage.quantity_pattern("сколько", [pattern["pattern"]])
            or link["example_hash"]
            != repair.fingerprint(repair.record_content("examples", example))
            or link["pattern_hash"]
            != repair.fingerprint(repair.record_content("patterns", pattern))
        ):
            return
        matches = _same_pattern(db, s["id"], pattern["pattern"])
        if len(matches) == 1:
            return dict(
                action, source_pattern=pattern["id"], destination_pattern=matches[0]
            )


def move_example(db, action):
    """Move both sides of the validated example-pattern link in one transaction."""
    changed = db.execute(
        "UPDATE examples SET sense_id=? WHERE id=? AND sense_id=? AND active=1",
        (action["target"], action["example_id"], action["source"]),
    )
    if changed.rowcount != 1:
        raise RuntimeError("Example changed. Rolled back.")
    if "source_pattern" in action:
        changed = db.execute(
            "UPDATE example_patterns SET pattern_id=? WHERE example_id=? AND pattern_id=?",
            (
                action["destination_pattern"],
                action["example_id"],
                action["source_pattern"],
            ),
        )
        if changed.rowcount != 1:
            raise RuntimeError("Grammar link changed. Rolled back.")
