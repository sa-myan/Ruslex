"""Resolve first links only. Keep identity, definition and example work independent."""

from collections import Counter
from contextlib import nullcontext
import json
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
    tokens = list(search.TOKEN.finditer(book_refs.citation_text(page)))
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
    if not book_refs.compatible(case["lemma"], case["pos"], p["surface"]) or book_refs.context_conflict(
        case["lemma"], case["pos"], result.get("quote")
    ):
        return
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


def _membership_case(case, available, place):
    # Keep the original gap checkpoint key, even after other words gained links.
    return dict(
        case,
        gap_review=True,
        usage_review=True,
        passages=available[:16],
        reviewed_place=place,
        alternatives=[
            {k: v for k, v in alt.items() if k != "books"}
            for alt in case["alternatives"]
        ],
    )


def _needs_membership(case, result, source, reason):
    """A broad identity decision can leave the narrower passage question open."""
    if source not in {"usage", "identity"}:
        return False
    if reason in ("uncertain", "witness_or_identity_conflict"):
        return True
    if reason == "component":
        # A title fragment or a word with a separate active sense merits
        # checking. Do not repeatedly ask about a known dependent form.
        return bool(case.get("meanings") or all(p["capital"] for p in case["passages"]))
    if reason == "protected_or_mixed":
        # A partial survey cannot justify setting aside the entire entry.
        return not result["exclusive"] or case["total_hits"] > len(case["passages"])
    return False


def _editor_card(db, wid, passages, reason):
    """One actionable card per unresolved entry. Respect existing queue positions."""
    if db.execute(
        """SELECT 1 FROM book_reference_review WHERE lexeme_id=?
        AND status IN ('pending','deferred')""", (wid,)
    ).fetchone():
        return
    for p in passages:
        pid, surface = p["page_id"], p["surface"]
        if db.execute(
            """SELECT 1 FROM book_reference_review
            WHERE lexeme_id=? AND page_id=? AND surface=? AND status='rejected'""",
            (wid, pid, surface),
        ).fetchone():
            continue
        row = dict(lexeme_id=wid, page_id=pid, surface=surface)
        item, _, prior, revision = review.source(db, row)
        if not review.can_reconsider(prior) or any(
            r["decision"] == "present" and r["fingerprint"] == book_refs.revision(item)
            for r in prior
        ):
            continue
        excerpts = list(dict.fromkeys(
            h["raw"] for h in passages
            if h["page_id"] == pid and h["surface"] == surface
        ))[:4]
        try:
            quotes = [book_refs.exact_proof(item["page"], surface, q) for q in excerpts]
        except ValueError:
            continue
        snapshot = review.editor_snapshot(revision, quotes)
        if db.execute(
            """SELECT 1 FROM book_reference_review WHERE lexeme_id=? AND page_id=?
            AND surface=? AND snapshot=?""", (wid, pid, surface, snapshot)
        ).fetchone():
            continue
        message = "Check this exact word and grammatical use. " + reason
        if review.conflicts(prior):
            message = "Approval overrides the old example objection for membership. " + message
        return (wid, pid, surface, snapshot, json.dumps(quotes, ensure_ascii=False), message)


def _plan(db, root, work, selected, scope, details, *, recovery=None):
    if not book_refs.has_table(db, book_refs.ATTESTATIONS):
        raise ValueError("Deploy core version 10 first")
    _, gaps = search.exclusion_snapshot(db)
    ids = {wid for wid in gaps if scope is None or wid in scope}
    if selected:
        if any(not re.fullmatch(r"entry-[1-9][0-9]*", k) for k in selected):
            raise ValueError("Expected --case entry-ID")
        ids &= {int(k[6:]) for k in selected}
    skip_pages = set()
    if recovery is not None:
        # Read identities and existing owners in the same snapshot as the plan.
        # A rollback, edit or manual relink makes a queued item ineligible.
        ids = {i for i in ids if str(i) in recovery and recovery[str(i)]["identity"] ==
               [gaps[i][k] for k in ("lemma", "pos", "entry_type")]}
        for i in ids:
            skip_pages.update((i, pid) for pid in recovery[str(i)]["pages"])
            skip_pages.update((i, pid) for pid, in db.execute("""
                SELECT o.page_id FROM lexeme_book_occurrences o
                JOIN lexemes l ON l.id=o.lexeme_id WHERE l.lemma=?
                UNION SELECT page_id FROM _rx_book_attestations WHERE lexeme_id=?
                """, (gaps[i]["lemma"], i)))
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
            db, paradigms.analyzer(), None, set(), eligible, skip_pages=skip_pages
        )[0]
    closed = book_attribution.closed_forms(db)
    uncertain = {
        (wid, pid, review.normalize(surface))
        for wid, pid, surface in db.execute("""
            SELECT lexeme_id,page_id,surface FROM lexeme_book_checks
            WHERE decision='uncertain'
            EXCEPT SELECT lexeme_id,page_id,surface FROM _rx_retired_expression_checks
        """)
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
    cards = []
    explanations = {}
    followup = Counter()
    background = {}
    reused = Counter()
    editor_pending = set()
    if scope is None:
        for row in repair.rows(db, """SELECT * FROM book_reference_review
                WHERE status IN ('pending','deferred') AND snapshot LIKE 'membership:%'"""):
            if row["lexeme_id"] in remaining:
                _, _, prior, revision = review.source(db, row)
                if review.current_card(row, prior, revision):
                    editor_pending.add(row["lexeme_id"])
    for key, c in cases.items():
        wid = c["id"]
        if wid in editor_pending:
            held[key] = "editor_review"
            continue
        hits = c.pop("_all")
        place = gaps[wid]["label"] == "geography"
        contextual = [
            p
            for p in hits
            if len(book_refs.surface_tokens(p["raw"])) > len(p["surface"].split())
            and book_refs.contains_surface(
                reference_material.non_drill_tokens(p["raw"]),
                book_refs.surface_tokens(p["surface"]),
            )
        ]
        if c["pos"] == "OTHER" and c["lemma"] in lexical.OPTIONS:
            held[key] = "needs_grammar_decision"
            continue
        if c["lemma"] == "деньга":
            contextual = [p for p in contextual if p["surface"] not in lexical.MONEY]
        available = [
            p for p in contextual
            if (wid, p["page_id"]) not in skip_pages
            and (wid, p["page_id"], p["surface"]) not in closed
        ]
        if not available:
            held[key] = "already_decided_or_no_context" if hits else "no_hit"
            unresolved = [
                p for p in contextual if (wid, p["page_id"]) not in skip_pages
                and (wid, p["page_id"], p["surface"]) in uncertain
            ]
            if unresolved:
                card = _editor_card(db, wid, unresolved, "Earlier membership check was uncertain.")
                if card:
                    cards.append(card)
            continue
        question = _membership_case(c, available, place)
        # A completed passage check, including an abstention, is final for
        # this revision. Never fall back to a broader task over its answer.
        checked = usage_audit._saved(work, question)
        previous = None if checked else _saved(root, c, hits)
        if checked:
            c, result, model, source = question, *checked, "gap"
        elif previous:
            c, result, model, source = previous
        else:
            pending[key] = question
            continue
        reused[source] += 1
        kind = result["decision"]
        if result["confidence"] != "high" or kind == "uncertain":
            reason = "uncertain"
        elif kind in book_refs.ASIDE_KINDS:
            if (
                place
                or (wid, c["lemma"], c["pos"], c["entry_type"]) in cleared
                or len(available) != len(hits)
                or usage_audit._classify(c, result, set(), allow_old_objection=True)
                != kind
            ):
                reason = "protected_or_mixed"
            else:
                labels[key] = (c, result, model)
                continue
        elif kind in ("ordinary", "geography"):
            p = c["passages"][result["passage"]]
            proof = _proof(db, c, result, place) if p in available else None
            if proof:
                proofs.append(proof)
                continue
            reason = "witness_or_identity_conflict"
        else:
            reason = kind
        if _needs_membership(c, result, source, reason):
            # Earlier advice is prompt context only. A later change to an
            # alternative's book count must not cause a second paid check.
            background[key] = {
                k: result[k] for k in ("decision", "confidence", "reason")
            }
            followup[reason] += 1
            pending[key] = question
            continue
        held[key] = reason
        explanations[key] = dict(source=source, explanation=result["reason"])
        if reason in {"uncertain", "witness_or_identity_conflict", "protected_or_mixed"}:
            card = _editor_card(db, wid, available, result["reason"])
            if card:
                cards.append(card)
    report = dict(
        filter_before=len(gaps),
        entries_in_scope=len(ids),
        outside_review=len(ids - eligible),
        reused=dict(reused),
        references_ready=len(proofs),
        first_links_ready=len({p["lexeme_id"] for p in proofs}),
        set_aside_ready=dict(Counter(r["decision"] for _, r, _ in labels.values())),
        held=dict(Counter(held.values())),
        new_editor_cards=len(cards),
        prior_reviews_needing_membership=dict(followup),
        remaining_ai_entries=len(pending),
        new_checks=0,
        live_mutation="none",
    )
    if scope is None and len(ids) <= 150:
        report["held_entries"] = {
            reason: " | ".join(
                f"{c['id']} {c['lemma']}" for k, c in cases.items() if held.get(k) == reason
            )
            for reason in sorted(set(held.values()))
        }
    if details:
        report.update(
            proposals=proofs,
            labels={k: r["decision"] for k, (_, r, _) in labels.items()},
            unresolved={
                k: dict(lemma=gaps[int(k[6:])]["lemma"], reason=v, **explanations.get(k, {}))
                for k, v in held.items()
            },
            outside=[
                dict(id=i, lemma=gaps[i]["lemma"],
                     reason="planet" if gaps[i]["lemma"] in lexical.PLANETS
                     else "grouped" if i in grouped else "no_provenance")
                for i in sorted(ids - eligible)
            ],
            editor_entries=[row[0] for row in cards],
            pending=[c["lemma"] for c in pending.values()],
        )
    return report, pending, proofs, labels, cards, background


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
    recovery=None,
    require_complete=False,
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
            report, pending, proofs, labels, cards, background = _plan(
                db, root, work, selected, scope, details, recovery=recovery
            )
            if action == "run":
                count = (
                    audit._review(
                        pending, work, False, model, workers, max_items, provider,
                        background=background,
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
            if pending and require_complete:
                raise ValueError("First-link evidence changed. Resume the same finish command.")
            if imported and pending:
                raise ValueError("Finish the imported gap review first")
            if proofs or labels or cards:
                backup = audit.cm._backup(live, backups, "reference-reconciliation")
                db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA data_version").fetchone()[0] != version:
                    raise RuntimeError("Dictionary changed. Preview again.")
                db.executemany(
                    """INSERT INTO book_reference_review
                    (lexeme_id,page_id,surface,snapshot,passages,reason,priority)
                    VALUES(?,?,?,?,?,?,0)""", cards
                )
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
