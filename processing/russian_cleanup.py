"""Preview and repair unambiguous mixed-script dictionary text offline."""

from collections import Counter

from lexicon_core import book_refs, repair, russian_text as ru
from . import paradigms, script_audit
from .pronunciations import _backup, _check
from .storage import read_database, write_database

# Historical evidence, notes, translations, raw OCR and model results are immutable.
FIELDS = {
    "lexemes": "lemma",
    "lexeme_forms": "form",
    "lexeme_pronunciations": "stressed",
    "lexeme_form_stress": "stressed",
    "patterns": "pattern",
    "examples": "russian",
    "construction_examples": "russian",
    "constructions": "pattern",
    "expression_components": "surface",
}
IDENTITIES = {
    "lexemes",
    "lexeme_forms",
    "lexeme_pronunciations",
    "lexeme_form_stress",
    "expression_components",
}
UNIQUE = {
    "lexemes": ("lemma", "pos"),
    "lexeme_forms": (
        "lexeme_id",
        "lemma_at_generation",
        "pos_at_generation",
        "form",
        "grammemes",
    ),
    "lexeme_pronunciations": ("lexeme_id", "stressed"),
    "construction_examples": ("construction_id", "russian"),
    "constructions": ("pattern_key",),
}


def protected(db, row, lemma):
    if row["human_status"] != "unreviewed" or repair.suppressed(db, lemma, row["pos"]):
        return True
    # Changing an identity could invalidate an adjudication or revive a stale form.
    for table in (
        "lexeme_book_checks",
        "lexeme_book_prior",
        "book_reference_review",
        "book_reference_no_hits",
        "_rx_evidence",
        "lexeme_forms",
        "lexeme_pronunciations",
    ):
        if (
            book_refs.has_table(db, table)
            and db.execute(
                f"SELECT 1 FROM {table} WHERE lexeme_id=? LIMIT 1", (row["id"],)
            ).fetchone()
        ):
            return True
    return False


def plan(db):
    fixes, review = [], []
    for table, column in FIELDS.items():
        if not book_refs.has_table(db, table):
            continue
        pk = "form_id" if table == "lexeme_form_stress" else "id"
        targets = set()
        for row in db.execute(f"SELECT * FROM {table} ORDER BY {pk}"):
            old = row[column]
            if not old or not ru.FOREIGN.search(old):
                continue
            if (
                table not in IDENTITIES
                and ru.CYR.search(old)
                and not ru.mixed_tokens(old)
            ):
                continue
            new = (
                ru.plain(old)
                if table in {"lexemes", "lexeme_forms"}
                else ru.dictionary_reading(old)
            )
            item = {"table": table, "id": row[pk], "column": column, "before": old}
            if "active" in row.keys() and not row["active"]:
                review.append({**item, "reason": "archived"})
                continue
            if (
                new == old
                or ru.mixed_tokens(new)
                or (table in IDENTITIES and ru.FOREIGN.search(new))
            ):
                review.append({**item, "reason": "ambiguous_or_latin"})
                continue
            if table == "lexemes" and protected(db, row, new):
                review.append({**item, "reason": "protected_identity"})
                continue
            updates = {column: new}
            if table == "lexeme_forms":
                updates["form_key"] = paradigms.fold(new)
            if table == "constructions":
                from .constructions import key

                updates["pattern_key"] = key(new)
            if table in UNIQUE:
                fields = UNIQUE[table]
                values = tuple(updates.get(name, row[name]) for name in fields)
                where = " AND ".join(f"{name}=?" for name in fields)
                if (
                    values in targets
                    or db.execute(
                        f"SELECT 1 FROM {table} WHERE {where} AND {pk}!=?",
                        (*values, row[pk]),
                    ).fetchone()
                ):
                    review.append({**item, "reason": "collision"})
                    continue
                targets.add(values)
            fixes.append(({**item, "after": new}, pk, updates, dict(row)))
    return fixes, review


def refresh_hashes(db, table, old, updates):
    if table not in ("examples", "patterns", "constructions", "construction_examples"):
        return
    before = repair.fingerprint(repair.record_content(table, old))
    after = repair.fingerprint(repair.record_content(table, {**old, **updates}))
    if book_refs.has_table(db, "content_origins"):
        # Only transfer matching provenance. Never turn a stale review into an approval.
        for field in ("content_hash", "reviewed_hash"):
            db.execute(
                f"""UPDATE content_origins SET {field}=?
                WHERE record_type=? AND record_id=? AND {field}=?""",
                (after, table, old["id"], before),
            )
    if table in ("examples", "patterns") and book_refs.has_table(
        db, "example_patterns"
    ):
        part = table[:-1]
        db.execute(
            f"""UPDATE example_patterns SET {part}_hash=?
            WHERE {part}_id=? AND {part}_hash=?""",
            (after, old["id"], before),
        )


def clean(
    source,
    backups,
    *,
    confirmed=False,
    details=False,
    page=None,
    quote=None,
    ocr_root=None,
):
    if quote and (page is None or len(quote) > 1000):
        raise ValueError("Supply --page ID and a quote of up to 1000 characters")
    with (write_database if confirmed else read_database)(source) as db:
        version = db.execute("PRAGMA data_version").fetchone()[0]
        trace = (
            script_audit.trace(db, page, quote, ocr_root) if page is not None else None
        )
        scan = script_audit.inventory(db, FIELDS, details)
        old_links = script_audit.legacy_links(db)
        fixes, review = plan(db)
        pages = tokens = 0
        remaining = Counter()
        preserved = Counter()
        preserved_excerpts = []
        excerpts = []
        morphology_hits = context_hits = 0
        if book_refs.has_table(db, "pages"):
            for pid, bid, printed, text in db.execute(
                "SELECT id,book_id,printed_page,markdown FROM pages ORDER BY id"
            ):
                if not ru.FOREIGN.search(text):
                    continue
                contextual = ru.context_readings(text)
                has_mixed = False
                for match in ru.TOKEN.finditer(text):
                    token = match[0]
                    if not ru.CYR.search(token) or not ru.FOREIGN.search(token):
                        continue
                    has_mixed = True
                    tokens += 1
                    if match.start() in contextual:
                        context_hits += 1
                        continue
                    if ru.alternative_i(token):
                        morphology_hits += 1
                        continue
                    if ru.corrected(token) != token:
                        continue
                    if len(ru.ocr_options(token)) == 1:
                        morphology_hits += 1
                        continue
                    reason = ru.preserved_reason(match)
                    if reason:
                        preserved[reason] += 1
                    else:
                        remaining[token] += 1
                    if details:
                        target = preserved_excerpts if reason else excerpts
                        target.append(
                            {
                                **({"reason": reason} if reason else {}),
                                "book_id": bid,
                                "page_id": pid,
                                "printed_page": printed,
                                "token": token,
                                "known_spellings": list(ru.ocr_options(token)),
                                "excerpt": text[
                                    max(0, match.start() - 90) : match.end() + 90
                                ],
                            }
                        )
                pages += int(has_mixed)
        report = {
            **({"page_trace": trace} if trace else {}),
            "database_before": scan,
            "possible_old_link_errors": len(old_links),
            "links_to_check": old_links[: None if details else 12],
            "dictionary_fixes": len(fixes),
            "fixes_by_field": dict(
                Counter(x["table"] + "." + x["column"] for x, *_ in fixes)
            ),
            "manual_review": len(review),
            "changes": [item for item, *_ in fixes[: None if details else 12]],
            "unresolved": review[: None if details else 12],
            "original_ocr": {
                "pages_with_mixed_tokens": pages,
                "mixed_tokens": tokens,
                "automatically_normalized_for_reading": tokens
                - remaining.total()
                - preserved.total(),
                "preserved_verbatim": preserved.total(),
                "preserved_by_reason": dict(preserved),
                **({"preserved_excerpts": preserved_excerpts} if details else {}),
                "normalized_with_morphology": morphology_hits,
                "normalized_with_context": context_hits,
                **({"unresolved_excerpts": excerpts} if details else {}),
                "remaining_mixed_tokens": remaining.total(),
                "remaining_distinct_spellings": len(remaining),
                "unresolved_spellings": dict(
                    remaining.most_common(None if details else 12)
                ),
            },
            "ai_calls": 0,
            "live_mutation": "none",
        }
        if not confirmed or not fixes:
            if confirmed:
                _check(db)
                report.update(
                    applied=0, remaining_automatic_repairs=len(fixes), integrity="ok"
                )
            return report
        backup = _backup(source, backups, "russian-spelling")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA data_version").fetchone()[0] != version:
            raise RuntimeError("Database changed during cleanup. Preview again.")
        for item, pk, updates, old in fixes:
            table = item["table"]
            assignments = ",".join(f"{name}=?" for name in updates)
            db.execute(
                f"UPDATE {table} SET {assignments} WHERE {pk}=?",
                (*updates.values(), item["id"]),
            )
            refresh_hashes(db, table, old, updates)
        _check(db)
        pending, _ = plan(db)
        if pending:
            raise RuntimeError("Another automatic repair would be needed. Rolled back.")
        return {
            "remaining_automatic_repairs": 0,
            "integrity": "ok",
            **report,
            "applied": len(fixes),
            "backup": str(backup),
            "live_mutation": "backup_guarded_repair",
        }
