"""Independent, evidence-bound corrections. Never modify a worker's audit files."""

import re
import sqlite3
from django.core import signing
from lexicon_core import (
    book_refs,
    exception_review,
    inflection,
    lexical,
    repair,
    russian_text,
)
from . import paronym_review, review_snapshot

SALT = "ruslex.editor-correction.v1"
REVERSED_PAIR = ("поиграть", "проиграть")
REVERSED_REASON = (
    "In a game, the first verb means to lose, whereas the second means "
    "to play for a while without specifying the outcome."
)


def _pattern(old):
    # Match complete tokens and their inflections in the actual page text.
    roots = {
        "учёбник": r"уч[её]бник(?:а|у|ом|е|и|ов|ам|ами|ах)?",
        "мультифильм": r"мульти?фильм(?:а|у|ом|е|ы|ов|ам|ами|ах)?",
        "художник-модельёр": r"художник[а-яё]*-модель[её]р[а-яё]*",
        "водо-химический": r"водн?о-химическ[а-яё]+",
        "южно-африканский": r"южно-?африканск[а-яё]+",
    }
    return re.compile(r"(?<![а-яё-])" + roots[old] + r"(?![а-яё-])", re.I)


def _pages(db, word):
    pattern = _pattern(word["lemma"])
    pages = []
    for pid, number, title, text in db.execute(
        """SELECT DISTINCT p.id,p.pdf_page,b.title,p.markdown FROM pages p
        JOIN books b ON b.id=p.book_id WHERE p.id IN (
          SELECT page_id FROM lexeme_book_occurrences WHERE lexeme_id=?
          UNION SELECT page_id FROM lexeme_book_refs WHERE lexeme_id=?
        ) ORDER BY p.id""",
        (word["id"], word["id"]),
    ):
        plain = text.replace("\u0301", "").replace("‑", "-").replace("‐", "-")
        for m in pattern.finditer(plain):
            official = word["lemma"] in lexical.CONTEXT_SPELLINGS and bool(
                re.match(r"[\s*_]+республик", plain[m.end() :], re.I)
            )
            pages.append(
                dict(
                    id=pid,
                    pdf=number,
                    title=title,
                    surface=m[0],
                    official=official,
                    excerpt=plain[max(0, m.start() - 105) : m.end() + 105],
                    revision=repair.fingerprint(text),
                )
            )
            if word["lemma"] not in lexical.CONTEXT_SPELLINGS or official:
                break
    return pages


def spellings(db):
    aliases = lexical.active(db)
    for old, new in lexical.REVIEW_SPELLINGS.items():
        for word in repair.rows(
            db,
            "SELECT * FROM lexemes WHERE lemma=? AND entry_type='word' AND human_status!='hidden'",
            (old,),
        ):
            wid = word["id"]
            targets = repair.rows(
                db, "SELECT * FROM lexemes WHERE lemma=? AND pos=?", (new, word["pos"])
            )
            target = targets[0] if targets else None
            pages = _pages(db, word)
            issue = ""
            if word["pos"] != ("ADJF" if new.endswith("ий") else "NOUN"):
                issue = "Verify part of speech"
            elif repair.suppressed(db, new, word["pos"]) or (
                target
                and (
                    target["human_status"] == "hidden" or target["entry_type"] != "word"
                )
            ):
                issue = "Protected destination"
            elif wid in aliases and aliases[wid] == (
                target and target["id"],
                "spelling",
            ):
                issue = "Already linked to the standard spelling"
            elif db.execute(
                "SELECT 1 FROM lexical_links WHERE source_id=? OR target_id=? OR source_id=?",
                (wid, wid, target and target["id"]),
            ).fetchone():
                issue = "Inspect the existing lexical links first"
            elif any(p["official"] for p in pages):
                issue = "Official country name on a linked page. Inspect separately."
            elif not pages:
                issue = "No matching linked page text. Check the original book."
            senses = repair.rows(
                db,
                "SELECT id,meaning FROM senses WHERE active=1 AND lexeme_id IN (?,?) ORDER BY id",
                (wid, target and target["id"]),
            )
            yield dict(
                kind="alias" if target else "rename",
                id=wid,
                old=old,
                new=new,
                pages=pages,
                target=target and target["id"],
                issue=issue,
                revision=repair.fingerprint([word, target, senses]),
            )


def contrasts(db):
    if not exception_review.table_exists(db, "paronym_review_items"):
        return
    for rid, reason in db.execute(
        """SELECT r.id,r.reason FROM paronym_review_items r
            JOIN lexemes a ON a.id=r.source_lexeme_id JOIN lexemes b ON b.id=r.target_lexeme_id
            WHERE a.lemma=? AND b.lemma=?
            AND r.review_status IN ('pending','deferred')""",
        REVERSED_PAIR,
    ):
        if reason.strip() != REVERSED_REASON:
            continue
        record = exception_review.item(db, "paronyms", rid)
        if not record or not record["allow_apply"]:
            continue
        a, b = record["evidence"]["words"]
        if db.execute(
            """SELECT 1 FROM lexeme_relations WHERE relation_type='paronym'
            AND ((source_lexeme_id=? AND target_lexeme_id=?)
             OR (target_lexeme_id=? AND source_lexeme_id=?))""",
            (a["id"], b["id"], a["id"], b["id"]),
        ).fetchone():
            continue
        yield dict(
            kind="contrast",
            id=rid,
            old=reason,
            new="Поиграть means to play for a while. Проиграть here means to lose a game.",
            pages=[],
            issue="",
            revision=record["revision"],
            target=None,
        )


def _write(db, case, user):
    wid, old, new = case["id"], case["old"], case["new"]
    if case["kind"] == "contrast":
        paronym_review.decide(
            wid,
            "approve",
            "Editor corrected a reversed comparison",
            actor=user.username,
            explanation=new,
        )
        return
    if case["kind"] == "alias":
        lexical.link(db, wid, case["target"], "spelling", "editor:" + user.username)
        return
    pos = db.execute("SELECT pos FROM lexemes WHERE id=?", (wid,)).fetchone()[0]
    before = set(
        db.execute(
            "SELECT page_id,surface FROM lexeme_book_occurrences WHERE lexeme_id=?",
            (wid,),
        )
    )
    db.execute("UPDATE lexemes SET lemma=? WHERE id=? AND lemma=?", (new, wid, old))
    # Never rewrite historical attestations or editorial check records.
    if before != set(
        db.execute(
            "SELECT page_id,surface FROM lexeme_book_occurrences WHERE lexeme_id=?",
            (wid,),
        )
    ):
        raise ValueError("Correction changes book evidence. Review individually.")
    if book_refs.has_table(db, "lexeme_pronunciations"):
        for pid, stressed in db.execute(
            "SELECT id,stressed FROM lexeme_pronunciations WHERE lexeme_id=?", (wid,)
        ).fetchall():
            if stressed.casefold().replace("\u0301", "") != new:
                db.execute(
                    "UPDATE lexeme_pronunciations SET verification='disputed' WHERE id=?",
                    (pid,),
                )
    if book_refs.has_table(db, "lexeme_forms"):
        forms, _ = inflection.simple_forms(new, pos, russian_text.analyzer())
        db.executemany(
            """INSERT OR IGNORE INTO lexeme_forms
            (lexeme_id,lemma_at_generation,pos_at_generation,form,form_key,grammemes,source,created_at)
            VALUES (?,?,?,?,?,?,'pymorphy3',?)""",
            [
                (wid, new, pos, form, inflection.fold(form), tags, repair.now())
                for form, tags in forms
            ],
        )


def cases(db):
    yield from spellings(db)
    yield from contrasts(db)


def preview(payload, user):
    if payload:
        raise ValueError("Unexpected repair parameters")
    with review_snapshot.rehearsal() as db:
        items = list(cases(db))
        for case in items:
            if not case["issue"] and case["kind"] != "contrast":
                db.execute("SAVEPOINT check_spelling")
                try:
                    _write(db, case, user)
                except ValueError as exc:
                    case["issue"] = str(exc)
                except sqlite3.IntegrityError:
                    case["issue"] = (
                        "Conflicting dictionary records. Inspect separately."
                    )
                finally:
                    db.execute("ROLLBACK TO check_spelling")
                    db.execute("RELEASE check_spelling")
            if not case["issue"]:
                case["ticket"] = signing.dumps(
                    [user.pk, repair.fingerprint(case)], salt=SALT
                )
    return dict(items=items)


def apply(payload, user):
    if set(payload) != {"ticket", "page", "confirmation"} or not isinstance(
        payload["ticket"], str
    ):
        raise ValueError("Confirm one reviewed correction")
    try:
        actor, revision = signing.loads(payload["ticket"], salt=SALT, max_age=3600)
    except signing.BadSignature as exc:
        raise ValueError("Reopen the corrections list") from exc
    if actor != user.pk:
        raise ValueError("Review the correction first")
    with review_snapshot.locked_database() as db:
        item = next((c for c in cases(db) if repair.fingerprint(c) == revision), None)
        if not item or item["issue"]:
            raise ValueError("Source changed. Recheck the correction.")
        if item["kind"] == "contrast":
            expected = "CORRECT " + str(item["id"])
        else:
            if type(payload["page"]) is not int or not any(
                p["id"] == payload["page"] for p in item["pages"]
            ):
                raise ValueError("Verify a matching source page first")
            expected = item["new"]
        if payload["confirmation"] != expected:
            raise ValueError("Type the exact correction")
        backup = review_snapshot.backup()
        _write(db, item, user)
    return dict(id=item["id"], backup=backup)
