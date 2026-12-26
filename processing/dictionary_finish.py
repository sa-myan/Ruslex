"""Convergent, backup-guarded server-side dictionary maintenance."""

from collections import Counter, defaultdict
from datetime import datetime, timezone

from lexicon_core import (
    book_gaps,
    book_refs,
    lexical,
    reference_review,
    repair,
    word_usage,
)
from . import (
    context_meanings,
    dictionary_audit,
    dictionary_review,
    identity_audit,
    quality,
)
from .pronunciations import _backup, _check
from .storage import atomic_json, write_database


def prepare(live, backups, gaps=None):
    """Reuse current membership decisions before considering new AI work."""
    result = {}
    if gaps:
        existing = identity_audit.execute(
            live, gaps, backups, action="apply", scope="gaps", confirmed=True
        )
        result["previous_reviews"] = {
            k: existing[k]
            for k in (
                "reused",
                "backup",
                "applied_pairs",
                "applied_labels",
                "new_editor_cards",
                "remaining_ai_entries",
            )
            if k in existing
        }
    report = dictionary_audit.run(live, backups, confirmed=True, converge=True)
    result["offline"] = {
        k: report[k]
        for k in (
            "repairs",
            "surface_corrections",
            "expression_groups",
            "not_from_book_before",
            "not_from_book_after",
            "backup",
            "newly_unlinked_ids",
        )
        if k in report
    }
    return result


def _choices(audit, work, model):
    actions = []
    definitions = defaultdict(list)
    checks = []
    for case in dictionary_review.cases(audit):
        reply = dictionary_review.saved(work, model, case)
        if not reply:
            raise RuntimeError(
                "New or changed dictionary evidence. Resume dictionary-finish."
            )
        checks.append(dict(case=case, result=reply))
        dst = reply["choice"]
        if not dst:
            continue
        word = audit.words[dst]
        if case["kind"] == "duplicate":
            actions.append(
                dict(
                    action="group_expression",
                    source=case["source"],
                    target=dst,
                    lemma=word["lemma"],
                )
            )
            continue
        p = case["passages"][reply["passage"]]
        page = audit.db.execute(
            "SELECT markdown FROM pages WHERE id=?", (p["page_id"],)
        ).fetchone()[0]
        # Recheck in the complete page, including both quote boundaries.
        if page.count(reply["quote"]) != 1 or word_usage.context_conflict(
            word["lemma"], word["pos"], reply["quote"], page=page
        ):
            continue
        try:
            book_refs.exact_proof(page, p["surface"], reply["quote"])
        except ValueError:
            continue
        if case["kind"] == "owner":
            # Only an existing and uniquely supported winner can displace a claim.
            for src, pid, form in case["claims"]:
                if src != dst:
                    actions.append(
                        dict(
                            action="retire_reference",
                            entry_id=src,
                            page_id=pid,
                            surface=form,
                            lemma=word["lemma"],
                            reason="shared_single_occurrence",
                            winner=dst,
                            explanation=reply["reason"],
                        )
                    )
        if reply["meaning"]:
            definitions[dst].append(reply["meaning"])
    return actions, definitions, checks


def _define(db, wid, glosses, model):
    # Do not let a new meaning invalidate a single membership check, name
    # classification or citation bound to the previous meanings snapshot.
    if len({s.casefold() for s in glosses}) != 1:
        return "conflicting_glosses"
    if db.execute("SELECT 1 FROM senses WHERE lexeme_id=?", (wid,)).fetchone():
        return "existing_sense"

    def links():
        return set(
            map(
                tuple,
                db.execute(
                    "SELECT page_id,surface FROM lexeme_book_occurrences WHERE lexeme_id=?",
                    (wid,),
                ),
            )
        )

    before = links()
    if not before:
        return "no_supporting_citation"
    db.execute("SAVEPOINT add_definition")
    sid = db.execute(
        "INSERT INTO senses(lexeme_id,meaning) VALUES(?,?)", (wid, glosses[0])
    ).lastrowid
    repair.set_origin(db, "senses", sid, "ai", model=model, run_id="dictionary-review")
    if links() != before:
        db.execute("ROLLBACK TO add_definition")
        result = "sense_bound_citation"
    else:
        result = "added"
    db.execute("RELEASE add_definition")
    return result


def _resolve(db, audit, actions, definitions, model):
    changes = []
    if actions:
        audit.actions = actions
        audit.apply()
        changes.extend(actions)
        # Retiring an old example alone leaves the original import available
        # to first-link recovery. Record a negative check for this reading.
        for change in actions:
            if change["action"] != "retire_reference":
                continue
            item, _, _, _ = reference_review.source(
                db,
                dict(
                    lexeme_id=change["entry_id"],
                    page_id=change["page_id"],
                    surface=change["surface"],
                ),
            )
            rejection = book_refs.check_row(
                item,
                dict(
                    decision="rejected", confidence="high", reason=change["explanation"]
                ),
                model,
            )
            db.execute(
                "INSERT INTO lexeme_book_checks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                rejection,
            )
        if dictionary_audit._links(db) != audit.links - {
            (a["entry_id"], a["page_id"], a["surface"])
            for a in actions
            if a["action"] == "retire_reference"
        }:
            raise RuntimeError("A decision changed unrelated book links. Rolled back.")
    definitions_done = {}
    for wid, glosses in definitions.items():
        definitions_done[wid] = _define(db, wid, glosses, model)
        if definitions_done[wid] == "added":
            changes.append(dict(action="add_gloss", entry_id=wid, meaning=glosses[0]))
    # A duplicate decision can unlock a previously ambiguous destination.
    # Resolve the entire chain under one backup and writer lock.
    for _ in range(4):
        after = dictionary_audit.Audit(db).scan()
        if not after.actions:
            return after, changes, definitions_done
        changes.extend(after.actions)
        after.apply()
    raise RuntimeError("Dictionary repairs did not converge. Rolled back.")


def _report(audit):
    summary, gaps = book_gaps.exclusion_snapshot(audit.db)
    groups = lexical.active(audit.db)
    source = {
        i for i, in audit.db.execute("SELECT DISTINCT lexeme_id FROM lexeme_book_refs")
    }
    classified = Counter()
    for i, w in gaps.items():
        kind = (
            groups[i][1]
            if i in groups
            else "unattributed" if i not in source else w["category"]
        )
        w["disposition"] = kind
        classified[kind] += 1
    return (
        dict(
            scanned=dict(audit.scanned),
            not_from_book=len(gaps),
            gaps_by_reason=dict(classified),
            geographical_gaps=[
                w["lemma"] for w in gaps.values() if w["label"] == "geography"
            ],
            held=dict(Counter(r["reason"] for r in audit.held)),
            remaining_automatic_repairs=len(audit.actions),
        ),
        gaps,
    )


def finish(live, backups, work, model=None):
    """Offline promotion only. Never load executable actions from a checkpoint."""
    if model:
        context_meanings._model(model)
    with quality.lock(work):
        with write_database(live) as db:
            db.execute("BEGIN")
            version = db.execute("PRAGMA data_version").fetchone()[0]
            audit = dictionary_audit.Audit(db).scan()
            if audit.actions:
                raise RuntimeError(
                    "The offline plan changed. Resume dictionary-finish."
                )
            before = audit.unlinked
            actions, definitions, checks = (
                _choices(audit, work, model) if model else ([], {}, [])
            )
            backup = None
            changes = []
            outcomes = {}
            if actions or definitions:
                db.rollback()
                backup = str(_backup(live, backups, "dictionary-audit"))
                db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA data_version").fetchone()[0] != version:
                    raise RuntimeError(
                        "Concurrent dictionary change. Resume dictionary-finish."
                    )
                audit, changes, outcomes = _resolve(
                    db, audit, actions, definitions, model
                )
            _check(db)
            report, gaps = _report(audit)
            remaining = (
                sum(
                    not dictionary_review.saved(work, model, c)
                    for c in dictionary_review.cases(audit)
                )
                if model and changes
                else 0
            )
            report.update(
                follow_up=bool(remaining),
                backup=backup,
                applied=dict(Counter(a["action"] for a in changes)),
                newly_unlinked=sorted(audit.unlinked - before),
                checked=len(checks),
                abstained=sum(c["result"]["choice"] == 0 for c in checks),
                definition_results=dict(Counter(outcomes.values())),
                integrity="ok",
                live_mutation="backup_guarded" if changes else "none",
            )
            details = dict(
                summary=report,
                model=model,
                decisions=checks,
                changes=changes,
                review=audit.held,
                open_by_lemma=audit.compact_review(),
                not_from_book=gaps,
            )
        if changes:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
            atomic_json(work / "history" / f"{stamp}.json", details)
        atomic_json(work / "latest.json", details)
        return dict(report, report=str(work / "latest.json"))
