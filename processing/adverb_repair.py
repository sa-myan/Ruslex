"""Repair comparative components and misplaced quantity senses without reanalysis."""

from lexicon_core import book_refs, repair, word_usage
from . import quantity_repair
from .pronunciations import _backup, _check
from .storage import read_database, write_database


def _entries(db, lemma):
    comparative = word_usage.COMPARATIVES[lemma]
    return {
        (name, pos): wid
        for wid, name, pos in db.execute(
            """SELECT id,lemma,pos FROM lexemes WHERE entry_type='word'
               AND human_status!='hidden' AND lemma IN (?,?)""",
            (lemma, comparative),
        )
    }


def _links(db, ids):
    return {
        (wid, pid, surface)
        for wid in ids
        for pid, surface in db.execute(
            "SELECT page_id,surface FROM lexeme_book_occurrences WHERE lexeme_id=?",
            (wid,),
        )
    }


def _quantity_sense(db, lemma, source, target, held):
    candidates = []
    for row in repair.rows(
        db, "SELECT * FROM senses WHERE lexeme_id=? AND active=1", (source,)
    ):
        patterns = [
            p[0]
            for p in db.execute(
                "SELECT pattern FROM patterns WHERE sense_id=? AND active=1",
                (row["id"],),
            )
        ]
        if word_usage.quantity_pattern(lemma, patterns):
            candidates.append(row)
    if not candidates:
        return
    if len(candidates) != 1 or not target:
        held.append("Quantity sense needs a unique NUMR target")
        return
    row = candidates[0]
    sid = row["id"]
    if (
        not quantity_repair.editable(db, "senses", row)
        or db.execute(
            """SELECT 1 FROM lexeme_relations WHERE
        (source_sense_id=? AND (target_lexeme_id=? OR source_lexeme_id!=?)) OR
        (target_sense_id=? AND (source_lexeme_id=? OR target_lexeme_id!=?))""",
            (sid, target, source, sid, target, source),
        ).fetchone()
    ):
        held.append("Curated sense or conflicting relation")
        return
    move = dict(sense_id=sid, meaning=row["meaning"], source=source, target=target)
    if db.execute("SELECT 1 FROM senses WHERE lexeme_id=?", (target,)).fetchone():
        merge = quantity_repair.consolidation(db, lemma, row, target)
        if not merge:
            held.append("Existing numeral meaning or dependencies need review")
            return
        move.update(merge)
    return move


def _plan(db, lemma, *, retiring=(), recheck=None):
    ids = _entries(db, lemma)
    if (lemma, "ADVB") not in ids:
        raise ValueError(f"No visible adverb entry for {lemma}")
    source = ids[lemma, "ADVB"]
    comparative = word_usage.COMPARATIVES[lemma]
    target = ids.get((comparative, "ADVB"))
    held, components = [], []
    for cid, expression, surface, position in db.execute(
        """SELECT c.id,e.lemma,c.surface,c.position FROM expression_components c
           JOIN lexemes e ON e.id=c.expression_id WHERE c.word_id=?
           AND e.human_status!='hidden' AND e.entry_type='expression'""",
        (source,),
    ):
        if word_usage.spelling(surface) != comparative:
            continue
        if (
            not target
            or word_usage.spelling(expression) != "не " + comparative
            or position != 2
        ):
            held.append(f"Check component {cid} of {expression}")
            continue
        components.append(
            dict(id=cid, expression=expression, source=source, target=target)
        )
    bad = [
        dict(entry_id=wid, page_id=pid, surface=surface)
        for wid, pid, surface in sorted(_links(db, [source]))
        if word_usage.spelling(surface) in {comparative, "не " + comparative}
    ]
    sense = _quantity_sense(db, lemma, source, ids.get((lemma, "NUMR")), held)
    # Changing active senses invalidates sense-bound proofs. Do not lose an
    # unrelated membership as a side effect of correcting a sense.
    if sense:
        for wid in (
            [source] if "destination_sense" in sense else [source, sense["target"]]
        ):
            checked = db.execute(
                """SELECT DISTINCT c.page_id,c.surface FROM lexeme_book_checks c
                JOIN lexeme_book_occurrences o USING(lexeme_id,page_id,surface)
                WHERE c.lexeme_id=? AND c.decision='present' AND o.kind='import' AND NOT EXISTS (
                  SELECT 1 FROM lexeme_pages e WHERE e.lexeme_id=c.lexeme_id
                  AND e.page_id=c.page_id AND e.surface=c.surface)""",
                (wid,),
            )
            dependent = sorted(
                (wid, pid, s)
                for pid, s in checked
                if (wid, pid, s) not in retiring
                and (
                    wid != source
                    or word_usage.spelling(s) not in {comparative, "не " + comparative}
                )
            )
            if not dependent:
                continue
            # The full audit can independently recheck the affected citations.
            # Standalone repairs must leave them alone.
            if recheck and "destination_sense" in sense:
                resolutions = recheck(sense, dependent)
                if resolutions is not None:
                    sense["citations"] = resolutions
                    continue
            pages = ", ".join(str(pid) for _, pid, _ in dependent)
            held.append(f"Check sense-bound citations on page IDs {pages}")
            sense = None
            break
    return dict(
        lemma=lemma,
        components=components,
        retire_references=bad,
        move_sense=sense,
        held=held,
        ai_calls=0,
        live_mutation="none",
    )


def apply_corrections(db, components, retire, moves, *, actor):
    for component in components:
        db.execute(
            "UPDATE expression_components SET word_id=? WHERE id=?",
            (component["target"], component["id"]),
        )
        # Retain the original import trail and record the corrected derivation.
        db.execute(
            """INSERT OR IGNORE INTO lexeme_book_refs
            SELECT c.word_id,r.page_id,c.surface,'derived' FROM expression_components c
            JOIN lexeme_book_refs r ON r.lexeme_id=c.expression_id
            WHERE c.id=? AND r.kind='import'""",
            (component["id"],),
        )
    for r in retire:
        key = (r["entry_id"], r["page_id"], r["surface"])
        where = "lexeme_id=? AND page_id=? AND surface=?"
        positive = where + " AND decision='present'"
        db.execute(
            "INSERT INTO _rx_retired_expression_checks SELECT * FROM lexeme_book_checks WHERE "
            + positive,
            key,
        )
        db.execute("DELETE FROM lexeme_book_checks WHERE " + positive, key)
        if db.execute(
            "SELECT 1 FROM _rx_book_attestations WHERE " + where, key
        ).fetchone():
            repair.remove(
                db,
                "_rx_book_attestations",
                where,
                key,
                actor=actor,
                reason=r.get("reason", "Different adverb in a comparative expression"),
            )
        if db.execute("SELECT 1 FROM lexeme_pages WHERE " + where, key).fetchone():
            repair.remove(
                db,
                "lexeme_pages",
                where,
                key,
                actor=actor,
                reason=r.get("reason", "Different adverb in a comparative expression"),
            )
        db.execute(
            """UPDATE book_reference_review SET status='stale',actor=?,
            decided_at=? WHERE """ + where + " AND status IN ('pending','deferred')",
            (actor, repair.now(), *key),
        )
    for sense in moves:
        if "destination_sense" in sense:
            quantity_repair.consolidate(db, sense)
            continue
        # Stable sense IDs keep examples, patterns, tags, links and origins intact.
        args = (sense["target"], sense["sense_id"])
        db.execute("UPDATE senses SET lexeme_id=? WHERE id=?", args)
        for rel in repair.rows(
            db,
            """SELECT * FROM lexeme_relations
            WHERE source_sense_id=? OR target_sense_id=?""",
            (args[1], args[1]),
        ):
            a, b = rel["source_lexeme_id"], rel["target_lexeme_id"]
            sa, sb = rel["source_sense_id"], rel["target_sense_id"]
            if sa == sense["sense_id"]:
                a = sense["target"]
            else:
                b = sense["target"]
            if (
                rel["relation_type"]
                in {"aspect_pair", "synonym", "antonym", "related", "paronym"}
                and b < a
            ):
                a, b, sa, sb = b, a, sb, sa
            db.execute(
                """UPDATE lexeme_relations SET source_lexeme_id=?,target_lexeme_id=?,
                source_sense_id=?,target_sense_id=? WHERE id=?""",
                (a, b, sa, sb, rel["id"]),
            )


def run(live, backups, *, lemma, confirmed=False):
    with write_database(live) if confirmed else read_database(live) as db:
        version = db.execute("PRAGMA data_version").fetchone()[0]
        plan = _plan(db, lemma)
        if not confirmed or not any(
            plan[k] for k in ("components", "retire_references", "move_sense")
        ):
            return plan
        backup = _backup(live, backups, "adverb-repair")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA data_version").fetchone()[0] != version:
            raise RuntimeError("Dictionary changed during preview")
        ids = list(_entries(db, lemma).values())
        before = _links(db, ids)
        apply_corrections(
            db,
            plan["components"],
            plan["retire_references"],
            [plan["move_sense"]] if plan["move_sense"] else [],
            actor="adverb-repair",
        )
        retired = {
            (r["entry_id"], r["page_id"], r["surface"])
            for r in plan["retire_references"]
        }
        if _links(db, ids) != before - retired:
            raise RuntimeError("Unexpected reference change. Repair rolled back.")
        _check(db)
        return dict(
            plan,
            backup=str(backup),
            live_mutation="backup_guarded_repair",
            reference_pages_after={
                str(wid): len({p for w, p, _ in _links(db, [wid])}) for wid in ids
            },
        )
