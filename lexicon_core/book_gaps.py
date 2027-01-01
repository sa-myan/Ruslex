"""Default exclusion filter and editor-only decisions on recorded passages."""

from collections import Counter, defaultdict
from types import SimpleNamespace
import re

from . import book_refs, lexical, reference_review as review, repair


def exclusion_snapshot(db):
    """Mirror default vocabulary folding *after* excluding all confirmed books."""
    names = book_refs.name_kinds(db)
    words = lexical.entries(db)
    visible = set(words)
    confirmed = {
        r[0]
        for r in db.execute("SELECT DISTINCT lexeme_id FROM lexeme_book_occurrences")
    }
    aside = {wid for wid, kind in names.items() if kind in book_refs.ASIDE_KINDS}
    rows = [SimpleNamespace(id=wid) for wid in visible - confirmed - aside]
    unmatched = {w.id for w in lexical.fold(db, rows)}
    queued = {
        r[0] for r in db.execute(review.OPEN + "SELECT DISTINCT lexeme_id FROM groups")
    }
    origins = {
        r[0] for r in db.execute("SELECT DISTINCT lexeme_id FROM lexeme_book_refs")
    }
    senses = {
        r[0]
        for r in db.execute(
            "SELECT DISTINCT lexeme_id FROM senses WHERE active=1 AND trim(meaning)!=''"
        )
    }
    retired = 0
    if book_refs.has_table(db, "_rx_retired_expression_checks"):
        retired = db.execute(
            "SELECT count(*) FROM _rx_retired_expression_checks"
        ).fetchone()[0]
    entries = {}
    for wid in sorted(unmatched):
        category = (
            "pending_or_deferred"
            if wid in queued
            else (
                "no_provenance"
                if wid not in origins
                else "missing_meaning" if wid not in senses else "other_unconfirmed"
            )
        )
        entries[wid] = dict(**words[wid], category=category, label=names.get(wid))
    summary = dict(
        visible_after_excluding_all_books=len(entries),
        breakdown=dict(Counter(w["category"] for w in entries.values())),
        visible_labels=dict(Counter(names[wid] for wid in visible & names.keys())),
        archived_expression_checks=retired,
    )
    return summary, entries


# Only the headword, current paradigm and page-specific sources are selectable. Preserve
# original offsets through OCR normalization, including combining stress.
TOKEN = re.compile(
    r"(?<![\w‑-])[а-яё\d\u0300\u0301\u0308\u0306]+(?:[-‑][а-яё\d\u0300\u0301\u0308\u0306]+)*(?![\w‑-])",
    re.I,
)


def _matches(page, forms):
    tokens = list(TOKEN.finditer(book_refs.citation_text(page)))
    keys = [review.normalize(t[0]) for t in tokens]
    targets = defaultdict(list)
    for form in sorted(forms):
        parts = form.split()
        if parts:
            targets[parts[0]].append((form, parts))
    for start, token in enumerate(tokens):
        for form, parts in targets.get(keys[start], ()):
            if keys[start : start + len(parts)] != parts:
                continue
            a, b = token.start(), tokens[start + len(parts) - 1].end()
            original = page[a:b]
            if review.normalize(original) != form or re.search(r"\n\s*\n|\t", original):
                continue
            excerpt = page[max(0, a - 135) : b + 135]
            yield form, a, original, excerpt


def _forms(db, word):
    forms = {review.normalize(word["lemma"])}
    if book_refs.has_table(db, "lexeme_forms"):
        forms.update(
            review.normalize(r[0])
            for r in db.execute(
                """SELECT DISTINCT form FROM lexeme_forms
               WHERE lexeme_id=? AND lemma_at_generation=? AND pos_at_generation=?""",
                (word["id"], word["lemma"], word["pos"]),
            )
        )
    return forms - {""}


def _passages(db, word, all_books):
    wid = word["id"]
    # Use the same source pages as the importer and the review queue. A
    # missing quote is displayed as a page link only, never as evidence.
    pages = defaultdict(set)
    if word["lemma"] in lexical.PLANETS:
        return
    for pid, surface in db.execute(
        """
            SELECT page_id,surface FROM lexeme_book_refs WHERE lexeme_id=?
            UNION SELECT page_id,surface FROM lexeme_book_checks WHERE lexeme_id=?
            UNION SELECT page_id,surface FROM book_reference_review
              WHERE lexeme_id=? AND status IN ('pending','deferred','rejected')
            UNION SELECT page_id,surface FROM lexeme_book_prior WHERE lexeme_id=?""",
        (wid,) * 4,
    ):
        pages[pid].add(review.normalize(surface))

    known = _forms(db, word)
    if all_books:
        # Scan only on request. This is a cheap shortlist. Recheck whole words
        # and offsets against the original text before enabling a decision.
        for pid, markdown in db.execute("SELECT id,markdown FROM pages"):
            if pid not in pages:
                text = review.normalize(markdown)
                if any(form in text for form in known):
                    pages[pid] = set()

    for pid in sorted(pages):
        page = repair.rows(
            db,
            """SELECT p.book_id,b.title,p.pdf_page,p.printed_page,p.markdown
            FROM pages p JOIN books b ON b.id=p.book_id WHERE p.id=?""",
            (pid,),
        )[0]
        text = page.pop("markdown")
        page.update(page_id=pid, revision=repair.fingerprint(text))
        matches = list(_matches(text, pages[pid] | known))
        if not matches:
            if pages[pid]:
                yield dict(
                    **page,
                    surface="",
                    excerpt="",
                    can_link=False,
                    prior=[],
                    disputed=False,
                )
            continue
        prior = {
            form: review.history(db, wid, pid, form) for form in {m[0] for m in matches}
        }
        occupied = db.execute(
            "SELECT 1 FROM _rx_book_attestations WHERE lexeme_id=? AND page_id=?",
            (wid, pid),
        ).fetchone()
        for form, start, original, excerpt in matches:
            same_length = len(form.split()) == len(word["lemma"].split())
            # A grammatical component on its own is never the phrase.
            can_link = (
                not occupied
                and same_length
                and book_refs.compatible(word["lemma"], word["pos"], form)
                and not (
                    word["lemma"] == "деньга"
                    and form in lexical.MONEY
                    or word["pos"] == "OTHER"
                    and word["lemma"] in lexical.OPTIONS
                )
            )
            yield dict(
                **page,
                surface=form,
                start=start,
                original=original,
                excerpt=excerpt,
                can_link=can_link,
                prior=[r["reason"] for r in prior[form]],
                history_key=repair.fingerprint(prior[form]),
                disputed=any(r["blocks"] for r in prior[form]),
            )


def overview(db):
    _, entries = exclusion_snapshot(db)
    return [
        dict(
            id=i,
            lemma=w["lemma"],
            pos=w["pos"],
            category=w["category"],
            label=w["label"],
            planet=w["lemma"] in lexical.PLANETS,
        )
        for i, w in entries.items()
    ]


def detail(db, wid, *, all_books=False):
    _, entries = exclusion_snapshot(db)
    if wid not in entries:
        raise ValueError(
            "This entry is no longer in the exclusion list. Refresh the list."
        )
    word = entries[wid]
    word["planet"] = word["lemma"] in lexical.PLANETS
    meanings = repair.rows(
        db,
        """SELECT id,meaning,description FROM senses
        WHERE lexeme_id=? AND active=1 ORDER BY id""",
        (wid,),
    )
    notes = db.execute("SELECT notes FROM lexemes WHERE id=?", (wid,)).fetchone()[0]
    prior_label = db.execute(
        """SELECT 1 FROM _rx_usage_labels WHERE lexeme_id=?
           UNION ALL SELECT 1 FROM _rx_usage_keep
           WHERE lexeme_id=? AND lemma=? AND pos=? AND entry_type=?""",
        (wid, wid, word["lemma"], word["pos"], word["entry_type"]),
    ).fetchone()
    passages = sorted(_passages(db, word, all_books), key=lambda p: not p["excerpt"])
    cards = repair.rows(
        db,
        """SELECT id,status,snapshot,reason FROM book_reference_review
        WHERE lexeme_id=? AND status IN ('pending','deferred') ORDER BY id""",
        (wid,),
    )
    result = dict(
        word=word,
        all_books=all_books,
        meanings=meanings,
        passages=passages,
        reasons=list(dict.fromkeys(r["reason"] for r in cards)),
        can_aside=not (
            notes
            or prior_label
            or word["human_status"] == "kept"
            or word["label"]
            or wid in lexical.active(db)
        ),
    )
    result["snapshot"] = repair.fingerprint([result, cards, bool(notes)])
    return result


def decide(db, wid, payload, actor, *, all_books=False):
    """Inside the caller's transaction, re-read all evidence and identity guards."""
    if (
        not isinstance(payload, dict)
        or set(payload) != {"action", "snapshot", "index", "override"}
        or type(payload["override"]) is not bool
    ):
        raise ValueError("Select an action and a recorded passage.")
    record = detail(db, wid, all_books=all_books)
    word = record["word"]
    if record["snapshot"] != payload["snapshot"] or word["lemma"] in lexical.PLANETS:
        raise ValueError(
            "Entry or source changed, or this entry is excluded from review."
        )
    index = payload["index"]
    if type(index) is not int or not 0 <= index < len(record["passages"]):
        raise ValueError("Select a source passage.")
    p = record["passages"][index]
    action = payload["action"]
    if not p["excerpt"] or not isinstance(action, str):
        raise ValueError("No matching passage.")
    pid = p["page_id"]
    identity = (wid, word["lemma"], word["pos"], word["entry_type"])
    if action in book_refs.ASIDE_KINDS:
        if not record["can_aside"] or not p["can_link"]:
            raise ValueError("This entry has protected content or a previous label.")
        db.execute(
            """INSERT INTO _rx_usage_labels VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                *identity,
                action,
                book_refs.meanings_key(record["meanings"]),
                pid,
                p["excerpt"],
                "Editor confirmed exclusive name use.",
                review.HUMAN,
                actor,
                "[]",
                record["snapshot"],
            ),
        )
        db.execute(
            """UPDATE book_reference_review SET status='stale', actor=?,decided_at=?
            WHERE lexeme_id=? AND status IN ('pending','deferred')""",
            (actor, repair.now(), wid),
        )
        if book_refs.name_kinds(db).get(wid) != action:
            raise ValueError("Name label could not be applied.")
    elif action in ("approve", "geography"):
        place = action == "geography"
        if not p["can_link"] or (p["disputed"] and payload["override"] is not True):
            raise ValueError("Check the complete form and any previous rejection.")
        if (place and word["pos"] != "NOUN") or (
            not place and word["label"] == "geography"
        ):
            raise ValueError("Choose the matching geographical noun.")
        db.execute(
            """INSERT INTO _rx_book_attestations
            (lexeme_id,page_id,book_id,lemma,pos,entry_type,surface,page_text,start,original,method)
            SELECT ?,id,book_id,?,?,?,?,markdown,?,?,? FROM pages WHERE id=?""",
            (
                *identity,
                p["surface"],
                p["start"],
                p["original"],
                "geography" if place else "editor",
                pid,
            ),
        )
        if not db.execute(
            """SELECT 1 FROM _rx_current_attestations
                WHERE lexeme_id=? AND page_id=? AND surface=?""",
            (wid, pid, p["surface"]),
        ).fetchone():
            raise ValueError("The attestation could not be verified.")
        db.execute(
            """UPDATE book_reference_review SET status='approved',actor=?,decided_at=?
            WHERE lexeme_id=? AND page_id=? AND surface=? AND status IN ('pending','deferred')""",
            (actor, repair.now(), wid, pid, p["surface"]),
        )
    else:
        raise ValueError("Unknown entry decision.")
    return {"id": wid, "action": action}
