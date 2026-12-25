"""Resolve first links only. Keep identity, definition and example work independent."""

from collections import Counter
from contextlib import nullcontext
import re

from lexicon_core import book_refs, lexical, repair, reference_review as review
from . import (
    book_attribution,
    book_finish,
    book_stress,
    identity_audit as audit,
    identity_cases,
    morphology_references as search,
    paradigms,
    quality,
    reference_material,
    staged_references,
    usage_audit,
)
from .storage import atomic_json, read_database, write_database


def _saved(root, case, hits):
    """Use the original case representation when reading each previous audit."""
    old = usage_audit._saved(root / "identity-audit" / "entries", case)
    usage = dict(case, usage_review=True, passages=hits[:48])
    if old and old[0]["decision"] == "geography" and case.get("meanings"):
        if usage_audit._classify(case, old[0], set()) == "check_place_sense":
            usage["previous_place_review"] = old[0]
    saved = usage_audit._saved(root / "usage", usage)
    if saved:
        return usage, *saved, "usage"
    if old:
        return case, *old, "identity"

    # The context pass has different passage indices. Match its validated
    # verbatim quote to exactly one current location, never by index.
    previous = case.get("earlier_review", {})
    if previous.get("decision") == "supported" and not case.get("hints"):
        for sense in previous["senses"]:
            if sense["membership"] != "present":
                continue
            matches = [i for i, p in enumerate(hits) if sense["quote"] in p["raw"]]
            if len(matches) == 1:
                return (
                    dict(case, passages=hits),
                    dict(
                        decision="ordinary",
                        confidence="high",
                        passage=matches[0],
                        reason=previous["reason"],
                        quote=sense["quote"],
                        meaning=sense["meaning"],
                    ),
                    None,
                    "context",
                )


def _source(page, p, quote):
    """Return the actual offset of one complete matched form inside this exact quote."""
    try:
        proof = book_refs.exact_proof(p["raw"], p["surface"], quote)
    except ValueError:
        return
    if page.count(proof) != 1:
        return
    start = page.index(proof)
    tokens = list(search.TOKEN.finditer(book_refs.ocr_stress(page)))
    n = len(p["surface"].split())
    material = reference_material.Material(page)
    spans = []
    for i in range(len(tokens) - n + 1):
        a, b = tokens[i].start(), tokens[i + n - 1].end()
        if start <= a and b <= start + len(proof) and material.at(a) != "drill":
            if review.normalize(page[a:b]) == p["surface"]:
                spans.append((a, page[a:b]))
    if len(spans) == 1:
        return spans[0]


def _proof(db, case, result, location):
    p = case["passages"][result["passage"]]
    kind = result["decision"]
    if location and kind != "geography":
        return
    if case["lemma"] == "деньга" and p["surface"] in lexical.MONEY:
        return
    if case["pos"] == "OTHER" and case["lemma"] in lexical.OPTIONS:
        return
    if any(
        a["lemma"] == case["lemma"] and a["pos"] == case["pos"]
        for a in case["alternatives"]
    ):
        return
    if kind == "geography" and (case["pos"] != "NOUN" or not p["capital"]):
        return
    if not result.get("meaning") or (
        case.get("meanings") and result["meaning"] not in case["meanings"]
    ):
        return
    if staged_references.PERSON_DESCRIPTION.search(result["reason"]):
        return
    page = db.execute(
        "SELECT markdown FROM pages WHERE id=? AND book_id=?",
        (p["page_id"], p["book_id"]),
    ).fetchone()[0]
    span = _source(page, p, result["quote"])
    if not span:
        return
    start, original = span
    line = page[page.rfind("\n", 0, start) + 1 : start]
    if book_attribution.LISTING.match(line):
        return
    quoted = (
        line.rfind("«") > line.rfind("»")
        or line.count('"') % 2
        or sum(line.count(mark) for mark in "„“”") % 2
    )
    if kind == "ordinary" and (
        quoted
        or (
            original[0].isupper()
            and book_attribution.TITLE.search(review.normalize(line))
        )
    ):
        return
    if kind == "geography" and (
        not original[0].isupper()
        or (
            quoted
            and not book_attribution.FACILITY.search(
                review.normalize(line).rstrip('«" ')
            )
        )
        or (not location and "Geox" not in case["hints"])
        or re.search(r"\b(?:у|зовут|имени)\s*$", review.normalize(line))
        or book_attribution.TITLE.search(review.normalize(line).rstrip('«" '))
    ):
        return
    return dict(
        lexeme_id=case["id"],
        page_id=p["page_id"],
        book_id=p["book_id"],
        lemma=case["lemma"],
        pos=case["pos"],
        entry_type=case["entry_type"],
        surface=p["surface"],
        start=start,
        original=original,
        method="geography" if kind == "geography" else "reviewed",
    )


def _plan(db, root, work, selected, scope, details):
    if not book_refs.has_table(db, book_refs.ATTESTATIONS):
        raise ValueError("Deploy core version 10 first")
    _, gaps = search.exclusion_snapshot(db)
    ids = {wid for wid in gaps if scope is None or wid in scope}
    if selected:
        if any(not re.fullmatch(r"entry-[1-9][0-9]*", k) for k in selected):
            raise ValueError("Expected --case entry-ID")
        ids &= {int(k[6:]) for k in selected}
    grouped = lexical.active(db)
    recorded = {
        r[0] for r in db.execute("SELECT DISTINCT lexeme_id FROM lexeme_book_refs")
    }
    eligible = {
        wid
        for wid in ids
        if wid not in grouped
        and gaps[wid]["lemma"] not in lexical.PLANETS
        and wid in recorded
    }
    direct = {}
    if eligible:
        direct = book_attribution._scan(
            db, paradigms.analyzer(), None, set(), eligible
        )[0]
    closed = set(
        map(
            tuple,
            db.execute("""
        SELECT lexeme_id,page_id FROM lexeme_book_checks WHERE decision!='present'
        UNION SELECT lexeme_id,page_id FROM book_reference_review WHERE status IN ('rejected','deferred')
        UNION SELECT lexeme_id,page_id FROM _rx_retired_expression_checks"""),
        )
    )
    direct = {
        pair: proof
        for pair, proof in direct.items()
        if (proof["lexeme_id"], proof["page_id"]) not in closed
    }
    proofs = list(direct.values())
    remaining = eligible - {wid for wid, _ in direct}
    cases = (
        identity_cases.collect(
            db, root, "usage", {f"entry-{i}" for i in remaining}, tolerate_stale=True
        )
        if remaining
        else {}
    )
    cleared = set(map(tuple, db.execute("SELECT * FROM _rx_usage_keep")))
    pending, labels, held = {}, {}, {}
    reused = Counter()
    for key, c in cases.items():
        wid = c["id"]
        hits = c.pop("_all")
        place = gaps[wid]["label"] == "geography"
        available = [
            p
            for p in hits
            if (wid, p["page_id"]) not in closed
            and len(book_refs.surface_tokens(p["raw"])) > len(p["surface"].split())
            and book_refs.contains_surface(
                reference_material.non_drill_tokens(p["raw"]),
                book_refs.surface_tokens(p["surface"]),
            )
        ]
        if c["pos"] == "OTHER" and c["lemma"] in lexical.OPTIONS:
            held[key] = "needs_grammar_decision"
            continue
        if c["lemma"] == "деньга":
            available = [p for p in available if p["surface"] not in lexical.MONEY]
        if not available:
            held[key] = "already_decided_or_no_context" if hits else "no_hit"
            continue
        saved = _saved(root, c, hits)
        if saved:
            c, result, model, source = saved
            reused[source] += 1
        else:
            # Preserve all-hit coverage in the guard. A sample cannot justify
            # suppressing a whole entry. Keep volatile book counts out of keys.
            c.update(
                gap_review=True,
                usage_review=True,
                passages=available[:16],
                reviewed_place=place,
            )
            for alt in c["alternatives"]:
                alt.pop("books", None)
            saved = usage_audit._saved(work, c)
            if not saved:
                pending[key] = c
                continue
            result, model = saved
            reused["gap"] += 1
        kind = result["decision"]
        if result["confidence"] != "high" or kind == "uncertain":
            held[key] = "uncertain"
        elif kind in book_refs.ASIDE_KINDS:
            if (
                place
                or (wid, c["lemma"], c["pos"], c["entry_type"]) in cleared
                or len(available) != len(hits)
                or usage_audit._classify(c, result, set(), allow_old_objection=True)
                != kind
            ):
                held[key] = "protected_or_mixed"
            else:
                labels[key] = (c, result, model)
        elif kind in ("ordinary", "geography"):
            p = c["passages"][result["passage"]]
            proof = _proof(db, c, result, place) if p in available else None
            if proof:
                proofs.append(proof)
            else:
                held[key] = "witness_or_identity_conflict"
        else:
            held[key] = kind
    report = dict(
        filter_before=len(gaps),
        entries_in_scope=len(ids),
        outside_review=len(ids - eligible),
        reused=dict(reused),
        references_ready=len(proofs),
        first_links_ready=len({p["lexeme_id"] for p in proofs}),
        set_aside_ready=dict(Counter(r["decision"] for _, r, _ in labels.values())),
        held=dict(Counter(held.values())),
        remaining_ai_entries=len(pending),
        new_checks=0,
        live_mutation="none",
    )
    if details:
        report.update(
            proposals=proofs,
            labels={k: r["decision"] for k, (_, r, _) in labels.items()},
            unresolved={
                k: dict(lemma=gaps[int(k[6:])]["lemma"], reason=v)
                for k, v in held.items()
            },
            pending=[c["lemma"] for c in pending.values()],
        )
    return report, pending, proofs, labels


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
    if action not in {"plan", "status", "run", "apply"} or confirmed != (
        action == "apply"
    ):
        raise ValueError("Use --confirm only with apply")
    if action != "run" and (model or workers != 1 or max_items is not None):
        raise ValueError("Only run accepts model settings")
    if max_items is not None and max_items < 1:
        raise ValueError("Use a positive limit")
    work = root / "gap-review"
    scope = None
    with quality.lock(work) if action in ("run", "apply") else nullcontext():
        if imported:
            if selected or max_items is not None:
                raise ValueError("Imported gaps use the saved finish scope")
            book = book_stress._context(live, root)["book"]
            record = book_finish.receipt(root, book_finish.REFERENCES, book)
            scope = set((record or {}).get("gap_ids", []))
            if not scope or book_finish.receipt(work, "completed.json", book):
                return dict(new_checks=0, live_mutation="none", remaining_ai_entries=0)
        with (write_database if confirmed else read_database)(live) as db:
            version = db.execute("PRAGMA data_version").fetchone()[0]
            report, pending, proofs, labels = _plan(
                db, root, work, selected, scope, details
            )
            if action == "run":
                count = (
                    audit._review(
                        pending, work, False, model, workers, max_items, provider
                    )
                    if pending
                    else 0
                )
                return dict(
                    new_checks=count,
                    remaining_ai_entries=len(pending) - count,
                    live_mutation="none",
                    reused=report["reused"],
                )
            if not confirmed:
                return report
            if imported and pending:
                raise ValueError("Finish the imported gap review first")
            if proofs or labels:
                backup = audit.cm._backup(live, backups, "reference-reconciliation")
                db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA data_version").fetchone()[0] != version:
                    raise RuntimeError("Dictionary changed. Preview again.")
                book_attribution.store_proofs(db, proofs)
                for c, r, source in labels.values():
                    usage_audit._store(db, c, r, source, root.name)
                names = book_refs.name_kinds(db)
                if any(
                    names.get(c["id"]) != r["decision"] for c, r, _ in labels.values()
                ):
                    raise RuntimeError("Name label did not take effect")
                after, remaining = search.exclusion_snapshot(db)
                actual = set(
                    map(
                        tuple,
                        db.execute("""
                    SELECT lexeme_id,page_id,surface FROM _rx_current_attestations
                """),
                    )
                )
                if any(
                    (p["lexeme_id"], p["page_id"], p["surface"]) not in actual
                    or p["lexeme_id"] in remaining
                    for p in proofs
                ):
                    raise RuntimeError("Unresolved first link")
                audit.cm._check(db)
                report.update(
                    backup=str(backup),
                    live_mutation="backup_guarded",
                    applied_pairs=len(proofs),
                    applied_labels=len(labels),
                    filter_after=after["visible_after_excluding_all_books"],
                )
        if imported:
            atomic_json(work / "completed.json", dict(book=book, completed=True))
        return report
