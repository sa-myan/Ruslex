"""Non-destructive visibility and place labels, independent of sense editing."""

from collections import Counter
from contextlib import nullcontext
import json
import re

from lexicon_core import book_refs, lexical, repair, russian_text
from . import book_finish, book_stress, identity_audit as audit, identity_cases, quality
from .storage import read_database, write_database

# An initial capital at the beginning of a sentence is insufficient.
NAME_CONTEXT = re.compile(
    r'(?:[«“"]\s*|\b(?:город\w*|рек[аеуиой]+|улиц\w*|станци\w*|озер\w*|поэт\w*|зовут|имени|фильм\w*|журнал\w*|газет\w*|магазин\w*)\s+)$',
    re.I,
)


def _possible(c, hits):
    if c["hints"] or any(
        identity_cases.NAME.search(r) or identity_cases.PLACE.search(r)
        for r in c["prior"]
    ):
        return True
    for p in hits:
        if not p["capital"]:
            continue
        # Locate the matched token rather than using unrelated capitals nearby.
        text = russian_text.corrected(p["raw"], preserve_stress=False).replace(
            "\u0301", ""
        )
        for m in re.finditer(
            r"(?<![\w-])" + re.escape(p["surface"]) + r"(?![\w-])", text, re.I
        ):
            before = text[: m.start()]
            if m[0][0].isupper() and (
                NAME_CONTEXT.search(before)
                or (c["pos"] == "NOUN" and re.search(r"[а-яё] +$", before))
            ):
                return True
    return False


def _saved(work, c):
    if not audit.checkpoint(work, c).is_file():
        return None
    model = json.loads((work / "manifest.json").read_text())["model"]
    audit.cm._model(model)
    return audit._read(work, c, model, False), model


def _classify(c, r, occurrences, *, allow_old_objection=False):
    kind = r["decision"]
    if r["confidence"] != "high" or kind == "uncertain":
        return "uncertain"
    if kind not in book_refs.ASIDE_KINDS | {"geography"}:
        return "ordinary" if kind == "ordinary" else "other_identity"
    p = c["passages"][r["passage"]]
    if not p["capital"] and kind not in ("organization", "title"):
        return "check_capitalization"
    if kind == "geography":
        # Already curated senses can receive a tag, never an inferred rewrite.
        gloss = r.get("meaning", "").casefold().strip()
        matching = bool(gloss) and any(
            g.casefold().strip() == gloss for g in c.get("meanings", [])
        )
        if c["pos"] != "NOUN" or not (
            matching
            or (r["exclusive"] and "Geox" in c["hints"] and not c.get("meanings"))
        ):
            return "check_place_sense"
        return kind
    if (
        c["has_notes"]
        or c["human_status"] == "kept"
        or (c["human_objection"] and not allow_old_objection)
        or c.get("removed_sense")
        or c.get("inactive")
    ):
        return "curated"
    if not r["exclusive"] or c["total_hits"] != len(c["passages"]):
        return "mixed_or_sampled"
    if not occurrences.issubset({p["page_id"] for p in c["passages"]}):
        return "unseen_reference"
    if kind == "person" and c["pos"] != "NOUN" and "Surn" not in c["hints"]:
        return "check_person"
    return kind


def _collect(db, root, imported, selected):
    if not book_refs.has_table(db, "_rx_usage_labels"):
        raise ValueError("Deploy the core lexicon upgrade before reviewing usage")
    labels = book_refs.name_kinds(db)
    grouped = lexical.active(db)
    ordinary = set()
    if imported and not selected and book_refs.has_table(db, book_refs.ATTESTATIONS):
        # The import just established an ordinary use. It cannot be an
        # exclusive person, organization or title in this corpus.
        ordinary = {row[0] for row in db.execute("""
            SELECT DISTINCT a.lexeme_id FROM _rx_current_attestations a
            JOIN pages p ON p.id=a.page_id
            WHERE p.book_id=? AND a.method!='geography'""", (imported,))}

    occurrences = {}
    for wid, pid in db.execute("SELECT lexeme_id,page_id FROM lexeme_book_occurrences"):
        occurrences.setdefault(wid, set()).add(pid)
    cleared = {
        tuple(row)
        for row in db.execute(
            "SELECT lexeme_id,lemma,pos,entry_type FROM _rx_usage_keep"
        )
    }
    cases = identity_cases.collect(db, root, "usage", selected, tolerate_stale=True)
    previous = root / "identity-audit" / "entries"
    work = root / "usage"
    pending, ready, held = {}, {}, {}
    counts = Counter()
    reused = 0
    for key, c in cases.items():
        wid = c["id"]
        hits = c.pop("_all")
        if (wid, c["lemma"], c["pos"], c["entry_type"]) in cleared:
            counts["manually_cleared"] += 1
            continue
        if wid in labels or wid in grouped or c["lemma"].casefold() in lexical.PLANETS:
            continue
        if wid in ordinary and "Geox" not in c["hints"]:
            counts["ordinary_attested"] += 1
            continue
        if imported and not any(p["book_id"] == imported for p in hits):
            continue
        old = _saved(previous, c)
        if not old and not selected and not _possible(c, hits):
            continue
        if not hits:
            counts["no_passage"] += 1
            continue
        if (
            old
            and old[0]["decision"] in book_refs.ASIDE_KINDS
            and len(hits) > len(c["passages"])
            and len(hits) <= 48
        ):
            # Previously sampled cases can be decided only with the new evidence.
            old = None
        if (
            old
            and old[0]["decision"] == "geography"
            and _classify(c, old[0], set()) == "check_place_sense"
            and c.get("meanings")
        ):
            # Older identity reviews could omit an existing English gloss.
            # Ask the narrower question only when this missing link matters.
            c["previous_place_review"] = old[0]
            old = None
        if old:
            reused += 1
            result, model = old
        else:
            c["usage_review"] = True
            # Sampled data may establish a place sense but never exclusivity.
            c["passages"] = hits[:48]
            saved = _saved(work, c)
            if not saved:
                pending[key] = c
                continue
            result, model = saved
        state = _classify(c, result, occurrences.get(wid, set()))
        if c.get("previous_place_review") and state != "geography":
            state = "check_place_sense"
        counts[state] += 1
        if state in book_refs.ASIDE_KINDS | {"geography"}:
            ready[key] = (c, result, model)
        elif state != "ordinary":
            held[key] = dict(lemma=c["lemma"], state=state, reason=result["reason"])
    report = dict(
        current_labels=dict(Counter(labels.values())),
        proposed_labels={
            kind: [c["lemma"] for c, r, _ in ready.values() if r["decision"] == kind][
                :10
            ]
            for kind in sorted(book_refs.ASIDE_KINDS | {"geography"})
            if counts[kind]
        },
        reused_identity_checks=reused,
        outcomes=dict(counts),
        remaining_ai_entries=len(pending),
        ready=len(ready),
        live_mutation="none",
    )
    return report, pending, ready, held


def _store(db, c, r, model, run):
    wid = c["id"]
    pid = c["passages"][r["passage"]]["page_id"]
    senses = repair.rows(
        db,
        "SELECT id,meaning,description FROM senses WHERE lexeme_id=? AND active=1 ORDER BY id",
        (wid,),
    )
    coverage = db.execute(
        f"SELECT {book_refs.USAGE_COVERAGE} FROM lexemes l WHERE l.id=?", (wid,)
    ).fetchone()[0]
    if r["decision"] in book_refs.ASIDE_KINDS:
        db.execute(
            "UPDATE book_reference_review SET status='stale' WHERE lexeme_id=? AND status='pending'",
            (wid,),
        )
    db.execute(
        """INSERT OR REPLACE INTO _rx_usage_labels
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            wid,
            c["lemma"],
            c["pos"],
            c["entry_type"],
            r["decision"],
            book_refs.meanings_key(senses),
            pid,
            r["quote"],
            r["reason"],
            model,
            run,
            coverage,
            repair.fingerprint(c),
        ),
    )


def execute(
    live,
    root,
    backups,
    *,
    action,
    imported,
    selected,
    model,
    workers,
    max_items,
    details,
    confirmed,
    provider,
):
    if confirmed != (action in ("apply", "clear")):
        raise ValueError("Only apply and clear require --confirm")
    if action not in ("run", "plan", "status", "apply", "clear"):
        raise ValueError("Unknown usage action")
    if action != "run" and (model or max_items is not None or workers != 1):
        raise ValueError("Use model settings only for run")
    if max_items is not None and max_items < 1:
        raise ValueError("Use a positive limit")
    if action == "clear" and (
        not selected or any(not re.fullmatch(r"entry-\d+", k) for k in selected)
    ):
        raise ValueError("Specify --case entry-ID for each label to clear")
    work = root / "usage"
    book = None
    if imported:
        book = book_stress._context(live, root)["book"]
        if book_finish.receipt(
            root, book_finish.REFERENCES, book
        ) or not book_finish.references_required(root, book):
            return dict(legacy_not_required=True, live_mutation="none")
    with quality.lock(work) if confirmed or action == "run" else nullcontext():
        with (write_database if confirmed else read_database)(live) as db:
            version = db.execute("PRAGMA data_version").fetchone()[0]
            if action == "clear":
                report = {"live_mutation": "none"}
            else:
                bid = (
                    db.execute(
                        "SELECT id FROM books WHERE title=?", (book,)
                    ).fetchone()[0]
                    if book
                    else None
                )
                report, pending, ready, held = _collect(db, root, bid, selected)
                if details:
                    report.update(
                        held=held,
                        pending=list(pending),
                        labels=[
                            dict(
                                case=k,
                                lemma=c["lemma"],
                                kind=r["decision"],
                                witness=r["quote"],
                                reason=r["reason"],
                            )
                            for k, (c, r, _) in ready.items()
                        ],
                    )
                if action == "run":
                    count = audit._review(
                        pending, work, False, model, workers, max_items, provider
                    )
                    return dict(
                        new_checks=count,
                        remaining_ai_entries=len(pending) - count,
                        reused_identity_checks=report["reused_identity_checks"],
                        live_mutation="none",
                    )
                if not confirmed or not ready:
                    return report
            backup = audit.cm._backup(live, backups, "usage")
            db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA data_version").fetchone()[0] != version:
                raise RuntimeError("Dictionary changed during review. Preview again.")
            if action == "clear":
                for key in selected:
                    db.execute(
                        """INSERT OR IGNORE INTO _rx_usage_keep SELECT lexeme_id,lemma,pos,entry_type
                        FROM _rx_usage_labels WHERE lexeme_id=?""",
                        (int(key[6:]),),
                    )
                    if not db.execute(
                        "DELETE FROM _rx_usage_labels WHERE lexeme_id=?",
                        (int(key[6:]),),
                    ).rowcount:
                        raise ValueError("No usage label for " + key)
                report["cleared"] = len(selected)
            else:
                for c, r, model in ready.values():
                    _store(db, c, r, model, root.name)
                labels = book_refs.name_kinds(db)
                if any(
                    labels.get(c["id"]) != r["decision"] for c, r, _ in ready.values()
                ):
                    raise ValueError("Stale or conflicting usage label")
                report.update(
                    applied=len(ready), current_labels=dict(Counter(labels.values()))
                )
            audit.cm._check(db)
            db.commit()
            return dict(
                report, live_mutation="backup_guarded_labels", backup=str(backup)
            )
