"""Offline discovery. A matching paradigm is a search key, never a witness."""

from collections import Counter, defaultdict
import json
import re

from lexicon_core import book_refs, lexical, repair, reference_review as review, russian_text
from . import paradigms, book_reference_scan, reference_material, reference_inference
from .pronunciations import _backup, _check
from .storage import read_database, write_database

WORD = r"[а-яА-ЯёЁ\u0300\u0301\u0308\u0306]+"
TOKEN = re.compile(rf"(?<![\w‑-]){WORD}(?:[-‑]{WORD})*(?![\w‑-])")
PHRASE = re.compile(rf"{TOKEN.pattern}(?:\s+{TOKEN.pattern})*")
POS = {"INFN": "VERB", "PRON": "NPRO"}


def expansions(lemma, pos, morph, *, place=False):
    """Include competing known paradigms for discovery only, never persist them."""
    pos = POS.get(pos, pos)
    if pos not in paradigms.ALLOWED_POS or not paradigms.WORD.fullmatch(lemma):
        return
    if pos in ("PRTF", "PRTS"):
        forms, _ = paradigms.generate(lemma, pos, morph)
        for form, _ in forms:
            yield form
        return
    seen = set()
    for parse in morph.parse(lemma):
        if not parse.is_known or parse.tag.POS not in paradigms.ALLOWED_POS[pos]:
            continue
        plural = key(parse.normal_form) != key(lemma)
        # e.g. деньги has normal form деньга, but деньгу is not evidence of деньги.
        if plural and not (pos == "NOUN" and {"plur", "nomn"} <= parse.tag.grammemes):
            continue
        if parse.tag.grammemes & {"Name", "Surn", "Patr", "Orgn"}:
            continue
        if "Geox" in parse.tag.grammemes and not place:
            continue
        for form in parse.lexeme:
            if plural and "plur" not in form.tag.grammemes:
                continue
            if form.word not in seen:
                seen.add(form.word)
                yield form.word


def key(text):
    # е/ё variants are discoverable, but never interchangeable as proof.
    return text.replace("ё", "е")


def form_index(db, words, morph, *, places=()):
    index = defaultdict(lambda: defaultdict(dict))
    covered = set()

    def add(wid, form, origin):
        form = review.normalize(form)
        if not PHRASE.fullmatch(form):
            return
        tokens = tuple(key(form).split())
        index[tokens[0]][tokens].setdefault(wid, {}).setdefault(form, origin)

    for wid, w in words.items():
        add(wid, w["lemma"], "headword")
    if paradigms.installed(db):
        for wid, lemma, pos, form in db.execute("""SELECT lexeme_id,lemma_at_generation,
                pos_at_generation,form FROM lexeme_forms"""):
            if wid in words and (lemma, pos) == (
                words[wid]["lemma"],
                words[wid]["pos"],
            ):
                add(wid, form, "saved form")
                covered.add(wid)
    generated = set()
    if morph:
        for wid, w in words.items():
            if w["entry_type"] != "word":
                continue
            for form in expansions(review.normalize(w["lemma"]), w["pos"], morph, place=wid in places):
                add(wid, form, "pymorphy")
                generated.add(wid)
    return index, covered, generated


def passage(text, start, end):
    # Include neighbouring lines in drills and tables. Keep a verbatim substring.
    left = max(0, start - 150)
    right = min(len(text), end + 150)
    excerpt = text[left:right].strip()
    if len(excerpt) > 1000:
        return ""
    return excerpt


def matches(markdown, index, local, phrases=None):
    """All token offsets, including overlapping expressions. No substring hits."""
    reading = book_refs.ocr_stress(markdown)
    tokens = list(TOKEN.finditer(reading))
    keys = [key(review.normalize(m.group())) for m in tokens]
    hits = defaultdict(dict)
    for n, token in enumerate(tokens):
        for lookup in (index, local):
            for parts, entries in lookup.get(keys[n], {}).items():
                if keys[n : n + len(parts)] != list(parts):
                    continue
                start, end = token.start(), tokens[n + len(parts) - 1].end()
                span = reading[start:end]
                if len(parts) > 1 and (not PHRASE.fullmatch(span) or "\n\n" in span):
                    continue
                surface = review.normalize(span)
                for wid, forms in entries.items():
                    origin = forms.get(surface, "е/ё variant")
                    hits[wid, surface].setdefault((start, end), origin)
        if phrases:
            for wid, last in phrases.find(keys, n):
                span = reading[token.start():tokens[last].end()]
                if PHRASE.fullmatch(span) and not re.search(r"\n\s*\n", span):
                    hits[wid, review.normalize(span)].setdefault(
                        (token.start(), tokens[last].end()), "inflected expression"
                    )
    return hits


def gap_context(db, needs_meaning):
    """Describe current facts without altering the identity used in review hashes."""
    if not needs_meaning:
        return {}
    roles = defaultdict(set)
    for (wid,) in db.execute("SELECT DISTINCT word_id FROM expression_components"):
        roles[wid].add("expression_component")
    if book_refs.has_table(db, "participial_links"):
        for participle, verb in db.execute(
            "SELECT participle_id,verb_id FROM participial_links"
        ):
            roles[participle].add("participle")
            roles[verb].add("parent_verb")
    sources = defaultdict(set)
    for wid, kind in db.execute("SELECT DISTINCT lexeme_id,kind FROM lexeme_book_refs"):
        if wid in needs_meaning:
            sources[wid].add(kind)
    return {
        wid: {
            "human_status": status,
            "provenance": "+".join(sorted(sources[wid])),
            "linked_as": sorted(roles[wid]),
        }
        for wid, status in db.execute("SELECT id,human_status FROM lexemes")
        if wid in needs_meaning
    }


def _scan(
    db,
    *,
    all_books=False,
    book_id=None,
    entry_ids=(),
    morph=None,
    list_missing_meanings=False,
    proofs_only=False,
    collect_context=None,
    new_entries=(),
):
    confirmed = set(
        map(
            tuple,
            db.execute("""SELECT DISTINCT lexeme_id,p.book_id
        FROM lexeme_book_occurrences o JOIN pages p ON p.id=o.page_id
        WHERE ? OR o.kind!='attestation'""", (collect_context is None,)),
        )
    )
    associated = {wid for wid, _ in confirmed}
    recorded = {
        r[0] for r in db.execute("SELECT DISTINCT lexeme_id FROM lexeme_book_refs")
    }
    additional = []
    if collect_context is not None:
        # Do not change the original candidate inputs for existing checkpoints.
        # New entries without provenance can use the actual matched surface.
        additional = [
            tuple(row) for row in db.execute("""
                SELECT lexeme_id,page_id,surface,kind FROM lexeme_book_occurrences
                WHERE kind='attestation' ORDER BY lexeme_id,page_id""")
            if row[0] not in recorded
        ]
        recorded.update(row[0] for row in additional)
    books = {
        r[0]
        for r in db.execute("SELECT id FROM books")
        if book_id is None or r[0] == book_id
    }
    discovery = collect_context is None and not proofs_only
    targets = recorded if all_books or book_id is not None else recorded - associated
    if discovery:
        if all_books or book_id is not None:
            targets = set(lexical.entries(db))
        targets -= set(lexical.active(db))
    # Preserve the original scope of context-meaning checkpoints. On promotion
    # search only the two new parts of the entry-by-book matrix.
    if new_entries and book_id is None:
        raise ValueError("New entries require the promoted book")
    if new_entries:
        books = {r[0] for r in db.execute("SELECT id FROM books")}
        confirmed.update(
            (wid, bid)
            for wid in targets - set(new_entries)
            for bid in books
            if bid != book_id
        )
    page_scope = None if new_entries else book_id
    targets = targets - book_refs.set_aside(db)
    if entry_ids:
        targets = targets.intersection(entry_ids)
    words = {
        w["id"]: w
        for w in repair.rows(
            db,
            """SELECT id,lemma,pos,entry_type FROM lexemes
        WHERE human_status!='hidden' ORDER BY id""",
        )
        if w["id"] in targets and any((w["id"], bid) not in confirmed for bid in books)
    }
    deferred = set()
    if collect_context is None and book_refs.has_table(db, review.TABLE):
        deferred = set(
            map(
                tuple,
                db.execute("""SELECT DISTINCT r.lexeme_id,p.book_id
            FROM book_reference_review r JOIN pages p ON p.id=r.page_id
            WHERE r.status='deferred'"""),
            )
        )
    # Resolve exact bilingual rows first, then examine other citations.
    glossary, proofs = book_reference_scan._scan(
        db,
        targets=set(words),
        books=books,
        confirmed=confirmed | deferred,
        extended=True,
        reuse=discovery,
    )
    if proofs_only:
        if list_missing_meanings:
            raise ValueError("Use --list-missing-meanings with the full scan")
        # Neither refresh labels nor retire or enqueue editor work in this mode.
        return {**glossary, "proofs_only": True}, proofs, [], ([], [], [])

    meanings = defaultdict(list)
    for sense in repair.rows(
        db,
        "SELECT lexeme_id,id,meaning,description FROM senses WHERE active=1 ORDER BY id",
    ):
        wid = sense.pop("lexeme_id")
        if wid in words:
            meanings[wid].append(sense)
    # Preserve the original active sense list in the source fingerprint.
    # Empty glosses are not sufficient to adjudicate a particular meaning.
    needs_meaning = {
        wid for wid in words if not any(m["meaning"].strip() for m in meanings[wid])
    }
    inactive = {
        r[0] for r in db.execute("SELECT DISTINCT lexeme_id FROM senses WHERE active=0")
    }
    places = set()
    if discovery and book_refs.has_table(db, "lexeme_names"):
        places = {wid for wid, kind in book_refs.name_kinds(db).items() if kind == "geography"}
    index, covered, generated = form_index(db, words, morph, places=places)
    phrases = reference_inference.Phrases(words, morph) if discovery else None
    links = defaultdict(list)
    for wid, pid, surface, kind in db.execute("""SELECT lexeme_id,page_id,surface,kind
            FROM lexeme_book_refs ORDER BY lexeme_id,page_id,surface,kind"""):
        if wid in words:
            links[pid].append((wid, review.normalize(surface), kind))
    for wid, pid, surface, kind in additional:
        if wid in words:
            links[pid].append((wid, surface, kind))
    accepted = {(p["entry_id"], p["book_id"]) for p in glossary["proposed_references"]}
    staged = {}
    editor_keys = set()
    no_hit_records = {}
    if book_refs.has_table(db, review.TABLE):
        staged = {
            tuple(r[:3]): tuple(r[3:])
            for r in db.execute(
                """SELECT r.lexeme_id,r.page_id,r.surface,
            r.snapshot,r.id,r.status,p.book_id FROM book_reference_review r JOIN pages p ON p.id=r.page_id
            WHERE r.status IN ('pending','deferred') AND (? IS NULL OR p.book_id=?)""",
                (page_scope, page_scope),
            )
            if r[0] in words
            and (book_id is None or r[6] == book_id or r[0] in new_entries)
        }
        # The gap queue also covers words without definitions and historical
        # example objections. A general scan must not discard a current card.
        for key_tuple, (revision, rid, status, _) in list(staged.items()):
            if not revision.startswith(review.EDITOR_PREFIX):
                continue
            card = repair.rows(db, "SELECT * FROM book_reference_review WHERE id=?", (rid,))[0]
            _, _, history, current = review.source(db, card)
            if review.current_card(card, history, current):
                editor_keys.add(key_tuple)
                del staged[key_tuple]
        no_hit_records = {
            r[0]: tuple(r) for r in db.execute("SELECT * FROM book_reference_no_hits")
        }
    stats = Counter()
    structure = Counter()
    outcomes = defaultdict(set)
    repaired = set()
    analyses = {}
    headwords = set()
    found = set()
    pairs = set()
    candidates = []
    samples = []
    details = defaultdict(list)
    pages = 0
    queue_pairs = set()
    new_pairs = set()
    for raw in db.execute(
        """SELECT p.id,p.book_id,p.pdf_page,p.printed_page,b.title,b.edition,p.markdown
            FROM pages p JOIN books b ON b.id=p.book_id WHERE (? IS NULL OR p.book_id=?)
            ORDER BY p.book_id,p.pdf_page,p.id""",
        (page_scope, page_scope),
    ):
        page = dict(raw)
        bid = page["book_id"]
        pages += 1
        pid = page.pop("id")
        text = page.pop("markdown")
        material = reference_material.Material(text)
        local = defaultdict(lambda: defaultdict(dict))
        recorded_page = set()
        for wid, form, kind in links[pid]:
            recorded_page.add((wid, form))
            if PHRASE.fullmatch(form):
                parts = tuple(key(form).split())
                local[parts[0]][parts].setdefault(wid, {})[form] = kind + " surface"
        for (wid, surface), offsets in matches(text, index, local, phrases).items():
            pair = (wid, bid)
            if pair in confirmed:
                continue
            found.add(wid)
            pairs.add(pair)
            origin = next(iter(offsets.values()))
            if origin == "headword":
                headwords.add(wid)
            stats[origin] += len(offsets)
            item = {
                "word": words[wid],
                "meanings": meanings[wid],
                "page": text,
                "link": {"lexeme_id": wid, "page_id": pid, "surface": surface},
            }
            prior = review.history(db, wid, pid, surface)
            passages = []
            formats = set()
            drill_hits = 0
            for start, end in offsets:
                raw_surface = text[start:end]
                if russian_text.LATIN.search(raw_surface):
                    repaired.add(wid)
                    stats["mixed_script_hits"] += 1
                kind = material.at(start)
                if kind == "drill":
                    drill_hits += 1
                    stats["drill_hits_filtered"] += 1
                    continue
                if kind:
                    formats.add(kind)
                quote = passage(text, start, end)
                if not quote or len(re.findall(r"[^\W\d_]+", quote)) <= len(
                    surface.split()
                ):
                    continue
                if quote not in passages:
                    passages.append(quote)
            if collect_context and wid in needs_meaning and passages:
                collect_context(item, page, origin, sorted(formats), passages)
            structure.update(sorted(formats))
            state = "review"
            if pair in accepted:
                state = "glossary_confirmed_on_apply"
            elif drill_hits == len(offsets):
                state = "drill_only"
            elif review.conflicts(prior):
                state = "blocked"
            elif wid in needs_meaning:
                state = "missing_meaning"
            elif not passages:
                state = "insufficient_context"
            elif any(
                r["decision"] == "present"
                and r["fingerprint"] == book_refs.revision(item)
                for r in prior
            ):
                state = "conflicting_checks"
            if state == "review":
                queue_pairs.add(pair)
                revision = review.snapshot(item, page, prior)
                reason = origin
                priority = 0 if (wid, surface) in recorded_page else 1
                if formats:
                    reason += " · " + ", ".join(sorted(formats))
                    priority -= 2
                if morph and " " not in surface and surface not in analyses:
                    analyses[surface] = {
                        (
                            p.normal_form,
                            POS.get(p.tag.POS, p.tag.POS),
                            tuple(
                                sorted(
                                    p.tag.grammemes & {"Name", "Surn", "Patr", "Geox"}
                                )
                            ),
                        )
                        for p in morph.parse(surface)
                        if p.is_known
                    }
                if (
                    origin == "е/ё variant"
                    or len(analyses.get(surface, ())) > 1
                    or len(index.get(key(surface), {}).get((key(surface),), {})) > 1
                ):
                    priority += 2
                    reason += " · check ambiguous spelling"
                old = staged.pop((wid, pid, surface), None)
                if (wid, pid, surface) in editor_keys:
                    state = "editor_review"
                elif old and old[0] == revision:
                    state = old[2]
                else:
                    candidates.append(
                        (
                            priority,
                            wid,
                            pid,
                            surface,
                            revision,
                            json.dumps(passages, ensure_ascii=False),
                            reason,
                            "deferred" if pair in deferred else "pending",
                        )
                    )
                    new_pairs.add(pair)
            outcomes[wid].add(state)
            stats["pages_" + state] += 1
            if entry_ids or (len(samples) < 6 and state == "review"):
                detail = {
                    "entry_id": wid,
                    "lemma": words[wid]["lemma"],
                    "book_id": bid,
                    "page_id": pid,
                    "printed_page": page["printed_page"],
                    "surface": surface,
                    "match": origin,
                    "material": sorted(formats),
                    "status": state,
                    "excerpt": passages[0] if passages else "",
                    "prior": [r["reason"] for r in prior],
                }
                if entry_ids:
                    details[wid].append(detail)
                elif len(samples) < 6 and all(d["entry_id"] != wid for d in samples):
                    samples.append(detail)
    candidates.sort()
    stale = sorted(row[1] for row in staged.values())
    # No-hit labels are valid only after a corpus-wide scan. A new book
    # invalidates the old page count without requiring a global rescan.
    missing = []
    if book_id is None:
        for wid in sorted(words.keys() - found - associated):
            w = words[wid]
            record = (wid, w["lemma"], w["pos"], w["entry_type"], pages)
            if no_hit_records.get(wid) != record:
                missing.append(record)
    cleared = sorted(found.intersection(no_hit_records))

    def summary(wid):
        w = words[wid]
        return {"entry_id": wid, "lemma": w["lemma"], "pos": w["pos"]}

    # These buckets are disjoint. Per-form counts can include several
    # different reasons for excluding the same entry.
    totals = Counter()
    unsourced = Counter()
    gaps = []
    context = gap_context(db, needs_meaning)
    for wid in sorted(words):
        states = outcomes[wid]
        if not states:
            outcome = "no_hit"
        elif "glossary_confirmed_on_apply" in states:
            outcome = "glossary_proposed"
        elif states & {"review", "pending", "deferred"}:
            outcome = "reviewable"
        elif states == {"drill_only"}:
            outcome = "drill_only"
        elif "missing_meaning" in states:
            outcome = "missing_meaning"
        elif "insufficient_context" in states:
            outcome = "insufficient_context"
        elif "conflicting_checks" in states:
            outcome = "conflicting_checks"
        else:
            outcome = "blocked"
        totals[outcome] += 1
        if wid not in associated:
            unsourced[outcome] += 1
        if wid in needs_meaning:
            gaps.append(
                {
                    **summary(wid),
                    **context[wid],
                    "reason": (
                        "blank_active_meaning"
                        if meanings[wid]
                        else ("inactive_only" if wid in inactive else "no_senses")
                    ),
                    "outcome": outcome,
                }
            )
    globally_unmatched = (
        sorted(words.keys() - found - associated) if book_id is None else []
    )
    report = {
        "entries_by_outcome": dict(sorted(totals.items())),
        "scanned_without_any_confirmed_book": dict(sorted(unsourced.items())),
        "already_sourced_without_additional_hits":len((words.keys()-found)&associated),
        "entries_with_mixed_script_hits": len(repaired),
        "unmatched_entries": [summary(wid) for wid in globally_unmatched],
        "lexical_enrichment": {
            "entries_without_usable_meaning": len(gaps),
            "by_reason": dict(Counter(g["reason"] for g in gaps)),
            "by_outcome": dict(Counter(g["outcome"] for g in gaps)),
            "by_human_status": dict(Counter(g["human_status"] for g in gaps)),
            "by_provenance": dict(Counter(g["provenance"] for g in gaps)),
            "by_linked_roles": dict(
                Counter("+".join(g["linked_as"]) or "none" for g in gaps)
            ),
            "with_matching_text": len(needs_meaning & found),
            "entries" if list_missing_meanings or entry_ids else "sample": (
                gaps if list_missing_meanings or entry_ids else gaps[:6]
            ),
        },
        "structured_matches": dict(structure),
        "entries_scanned": len(words),
        "pages_scanned": pages,
        "entries_with_saved_paradigms": len(covered),
        "entries_with_pymorphy_forms": len(generated),
        "entries_with_headword_hits": len(headwords),
        "entries_with_other_forms_only": len(found - headwords),
        "entries_with_any_hit": len(found),
        "entries_without_hits": len(words) - len(found),
        "no_hit_labels_to_update": len(missing),
        "stale_candidates_to_retire": len(stale),
        "entry_book_pairs_with_hits": len(pairs),
        "entry_book_pairs_for_review": len(queue_pairs),
        "new_pairs_with_candidates": len(new_pairs),
        "new_review_candidates": len(candidates),
        "proposed_references": glossary["proposed_references"],
        "blocked_glossary_details": glossary["blocked_glossary_details"],
        "match_counts": dict(stats),
        "sample": samples,
        "ai_calls": 0,
        "live_mutation": "none",
    }
    report["entries_with_candidates_for_review"] = len({w for w, _ in queue_pairs})
    if book_id is not None:
        report["review_pairs"] = sorted(queue_pairs - deferred)
    if entry_ids:
        report["entries"] = [
            {
                **summary(wid),
                "active_meanings": [m["meaning"] for m in meanings[wid]],
                "matches": details[wid],
            }
            for wid, w in words.items()
        ]
    return report, proofs, candidates, (stale, missing, cleared)


def exclusion_report(db):
    return exclusion_snapshot(db)[0]


def exclusion_snapshot(db):
    """Mirror default vocabulary folding *after* excluding all confirmed books."""
    from types import SimpleNamespace

    names = book_refs.name_kinds(db)
    words = lexical.entries(db)
    visible = set(words)
    confirmed = {r[0] for r in db.execute("SELECT DISTINCT lexeme_id FROM lexeme_book_occurrences")}
    aside = {wid for wid, kind in names.items() if kind in book_refs.ASIDE_KINDS}
    rows = [SimpleNamespace(id=wid) for wid in visible-confirmed-aside]
    unmatched = {w.id for w in lexical.fold(db,rows)}
    queued = {r[0] for r in db.execute(review.OPEN+"SELECT DISTINCT lexeme_id FROM groups")}
    origins = {r[0] for r in db.execute("SELECT DISTINCT lexeme_id FROM lexeme_book_refs")}
    senses = {r[0] for r in db.execute("SELECT DISTINCT lexeme_id FROM senses WHERE active=1 AND trim(meaning)!=''")}
    retired = 0
    if book_refs.has_table(db,"_rx_retired_expression_checks"):
        retired = db.execute("SELECT count(*) FROM _rx_retired_expression_checks").fetchone()[0]
    entries = {}
    for wid in sorted(unmatched):
        category = (
            "pending_or_deferred" if wid in queued else
            "no_provenance" if wid not in origins else
            "missing_meaning" if wid not in senses else "other_unconfirmed"
        )
        entries[wid] = dict(**words[wid], category=category, label=names.get(wid))
    summary = dict(
        visible_after_excluding_all_books=len(entries),
        breakdown=dict(Counter(w["category"] for w in entries.values())),
        visible_labels=dict(Counter(names[wid] for wid in visible & names.keys())),
        archived_expression_checks=retired,
    )
    return summary, entries


def reconcile(source, backups, *, confirmed=False, **options):
    try:
        morph = paradigms.analyzer()
    except ImportError:
        morph = None
    # Keep the expensive search outside the write lock. Use the SAME connection
    # for both data_version reads to detect any intervening commit, even during backup.
    with (write_database if confirmed else read_database)(source) as db:
        if confirmed and not book_refs.has_table(db, review.TABLE):
            raise ValueError("Deploy the reference review upgrade before staging")
        if confirmed and morph is None:
            raise ValueError("The processing image needs pymorphy3 before staging")
        version = db.execute("PRAGMA data_version").fetchone()[0]
        report, proofs, candidates, maintenance = _scan(db, morph=morph, **options)
        if options.get("all_books") and not options.get("entry_ids") and book_refs.has_table(db,review.TABLE):
            report["filter_before_apply"] = exclusion_report(db)
        report["pymorphy_available"] = morph is not None
        report["scope"] = (
            "new_book"
            if options.get("book_id") is not None
            else (
                "all_missing_pairs"
                if options.get("all_books")
                else "unconfirmed_entries"
            )
        )
        groups = {}
        if options.get("book_id") is not None and not options.get("entry_ids") and not options.get("proofs_only"):
            from . import identity_cleanup
            groups = identity_cleanup.book_screen(db, options["book_id"], morph)
            report["lexical_groups"] = dict(Counter(change["role"] for change in groups.values()))
        if not confirmed or not (proofs or candidates or any(maintenance) or groups):
            return report
        backup = _backup(source, backups, "reference-reconciliation")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA data_version").fetchone()[0] != version:
            raise RuntimeError("Database changed during staging. Preview again.")
        stale, missing, cleared = maintenance
        db.executemany(
            "UPDATE book_reference_review SET status='stale' WHERE id=?",
            [(rid,) for rid in stale],
        )
        db.executemany(
            "DELETE FROM book_reference_no_hits WHERE lexeme_id=?",
            [(wid,) for wid in cleared],
        )
        db.executemany(
            "INSERT OR REPLACE INTO book_reference_no_hits VALUES(?,?,?,?,?)", missing
        )
        resolved = 0
        for row, proposal in zip(proofs, report["proposed_references"], strict=True):
            if proposal["example_objections"]:
                if proposal["format"] in ("shared_verb_pair",):
                    objections = reference_inference.example_objections(db, *row[:3])
                else:
                    objections = book_reference_scan.glossary_objections(
                        db, *row[:3], proposal["gloss"]
                    )
                if not objections:
                    raise RuntimeError("Reference objection changed. Preview again.")
                # Keep the audit and the rejected example. Resolve only the
                # verified passage’s example-quality block on membership.
                changed = db.execute(
                    """UPDATE lexeme_book_prior SET blocks=0
                    WHERE lexeme_id=? AND page_id=? AND surface=? AND blocks=1""",
                    row[:3],
                ).rowcount
                if changed != len(objections):
                    raise RuntimeError("Reference history changed. Preview again.")
                resolved += changed
            db.execute(
                "INSERT INTO lexeme_book_checks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", row
            )
            if not db.execute(
                """SELECT 1 FROM lexeme_book_occurrences
                    WHERE lexeme_id=? AND page_id=? AND surface=?""",
                row[:3],
            ).fetchone():
                raise ValueError("Reference did not pass publication checks")
            db.execute("INSERT OR IGNORE INTO lexeme_book_refs VALUES(?,?,?,'import')", row[:3])
        for priority, wid, pid, surface, revision, passages, reason, status in candidates:
            db.execute(
                """UPDATE book_reference_review SET status='stale'
                WHERE lexeme_id=? AND page_id=? AND surface=? AND status IN ('pending','deferred')""",
                (wid, pid, surface),
            )
            db.execute(
                """INSERT INTO book_reference_review(priority,lexeme_id,page_id,surface,snapshot,passages,reason,status)
                VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(lexeme_id,page_id,surface,snapshot)
                DO UPDATE SET status=excluded.status,passages=excluded.passages,reason=excluded.reason,
                    priority=excluded.priority WHERE status='stale' """,
                (priority, wid, pid, surface, revision, passages, reason, status),
            )
        if groups:
            # A proven reference or a staged review takes priority over grouping.
            fresh = identity_cleanup.book_screen(db, options["book_id"], morph)
            remaining = {k:v for k,v in groups.items() if fresh.get(k)==v}
            identity_cleanup.apply_screen(db, options["book_id"], remaining)
            report["lexical_groups"] = dict(Counter(change["role"] for change in remaining.values()))
        _check(db)
    return {
        **report,
        "backup": str(backup),
        "applied_references": len(proofs),
        "glossary_example_blocks_resolved": resolved,
        "staged_candidates": len(candidates),
        "live_mutation": "backup_guarded_additive",
    }


def finish(live, workspace, backups, *, associate_only=False):
    from . import book_stress, book_finish
    from .storage import atomic_json

    book = book_stress._context(live, workspace)["book"]
    prior = book_finish.receipt(workspace, book_finish.REFERENCES, book)
    if prior or not book_finish.references_required(workspace, book):
        return {
            "book": book,
            "already_completed": bool(prior),
            "legacy_not_required": not prior,
            "live_mutation": "none",
        }
    with read_database(live) as db:
        bid = db.execute("SELECT id FROM books WHERE title=?", (book,)).fetchone()[0]
    new_entries = set()
    if (workspace / "baseline.db").is_file():
        from .promotion import workspace_paths

        baseline, candidate = workspace_paths(workspace)
        with read_database(baseline) as old, read_database(
            candidate
        ) as new, read_database(live) as current:
            before = set(lexical.entries(old))
            imported = lexical.entries(new)
            new_entries = {
                wid
                for wid, w in lexical.entries(current).items()
                if wid not in before
                and wid in imported
                and lexical.key(w) == lexical.key(imported[wid])
            }
    from .book_attribution import associate

    # Commit clear memberships first so the remaining review queue sees only
    # unresolved pairs. Each stage is independently safe to resume.
    attribution = book_finish.receipt(workspace, book_finish.ATTRIBUTION, book)
    resumed = bool(attribution)
    if not attribution:
        attribution = dict(
            associate(live, backups, confirmed=True, book_id=bid, new_entries=new_entries),
            book=book, completed=True,
        )
        atomic_json(workspace / book_finish.ATTRIBUTION, attribution)
    elif associate_only:
        return {"book": book, "already_completed": True, "live_mutation": "none"}
    if associate_only:
        return attribution
    # A name check may have just identified a geographical witness that
    # was ambiguous before. Revisit only those identities, without a worker.
    with read_database(live) as db:
        places = {row[0] for row in db.execute("""
            SELECT lexeme_id FROM _rx_usage_labels
            WHERE kind='geography' AND run_id=?""", (workspace.name,))}
    places_result = None
    if places:
        places_result = associate(
            live, backups, confirmed=True, book_id=bid, new_entries=new_entries,
            entry_ids=places,
        )
    result = reconcile(
        live, backups, confirmed=True, book_id=bid, new_entries=new_entries
    )
    result["attribution"] = attribution
    if places_result:
        result["reviewed_places"] = places_result
    for change in (None if resumed else attribution, places_result):
        if change and change.get("applied_pairs") and result.get("live_mutation") == "none":
            result["live_mutation"] = change["live_mutation"]
    result["new_entries_checked_across_books"] = len(new_entries)
    record = {
        "book": book,
        "completed": True,
        **{
            k: v
            for k, v in result.items()
            if k
            not in (
                "sample",
                "proposed_references",
                "blocked_glossary_details",
                "unmatched_entries",
                "lexical_enrichment",
            )
        },
    }
    gaps = result["lexical_enrichment"]
    record["missing_meanings"] = gaps["entries_without_usable_meaning"]
    if record["missing_meanings"] or attribution.get("linked_without_meanings"):
        record["meaning_review"] = "Preview missing meanings with ./process.sh context-meanings plan gaps_v1"
    # Freeze import scope. Older receipts never opt into new paid work.
    with read_database(live) as db:
        _, unlinked = exclusion_snapshot(db)
        imported = {r[0] for r in db.execute("""
            SELECT DISTINCT r.lexeme_id FROM lexeme_book_refs r
            JOIN pages p ON p.id=r.page_id WHERE p.book_id=?""", (bid,))}
        record["gap_ids"] = sorted(unlinked.keys() & (imported | new_entries))
    atomic_json(workspace / book_finish.REFERENCES, record)
    return {k: v for k, v in record.items() if k not in ("review_pairs", "gap_ids")}
