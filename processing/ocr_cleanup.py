"""Rehearse additive spelling repairs. Only the offline promoter can commit."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from lexicon_core import book_refs, inflection, lexical, ocr_prose, repair, russian_text
from . import book_attribution, ocr_quality, ocr_variants, russian_cleanup
from .pronunciations import _backup, _check
from .quality import lock
from .storage import atomic_json, read_database, snapshot, write_database

LIVE = Path("/live/lexicon.db")
ROOT = Path("/work/audits/ocr-cleanup")
BACKUPS = Path("/backups")
MODEL = "openai/gpt-6.3-astra"


def content(db, aliases):
    """Inspect actual fields, never promote a loose token match to a repair."""
    changes, held = [], []
    for table, column in russian_cleanup.FIELDS.items():
        if not book_refs.has_table(db, table):
            continue
        pk = "form_id" if table == "lexeme_form_stress" else "id"
        reserved = set()
        for row in db.execute(f"SELECT * FROM {table} ORDER BY {pk}"):
            value = row[column]
            if not value:
                continue
            after = ocr_prose.reviewed_words(value)
            if after != value and table not in russian_cleanup.IDENTITIES:
                # Do not touch an example with a second unresolved script issue.
                if russian_text.mixed_tokens(after):
                    held.append(
                        dict(
                            table=table, id=row[pk], before=value, reason="mixed script"
                        )
                    )
                    continue
            if table in ("lexemes", "lexeme_forms"):
                after = after.replace("́", "") if after != value else value
            if value == after:
                continue
            old = dict(row)
            item = dict(table=table, id=row[pk], before=value, after=after)
            if (
                old.get("active", 1) == 0
                or old.get("lexeme_id") in aliases
                or (table == "lexemes" and row[pk] in aliases)
            ):
                continue
            updates = {column: after}
            if table == "lexeme_forms":
                owner = db.execute(
                    "SELECT lemma,pos,human_status FROM lexemes WHERE id=?",
                    (row["lexeme_id"],),
                ).fetchone()
                if (
                    not owner
                    or tuple(owner)
                    != (
                        row["lemma_at_generation"],
                        row["pos_at_generation"],
                        "unreviewed",
                    )
                    or row["source"] != "pymorphy3"
                    or owner[1] not in inflection.ALLOWED_POS
                    or (
                        book_refs.has_table(db, "lexeme_form_stress")
                        and db.execute(
                            "SELECT 1 FROM lexeme_form_stress WHERE form_id=?",
                            (row["id"],),
                        ).fetchone()
                    )
                    or (after, row["grammemes"])
                    not in inflection.simple_forms(
                        owner[0], owner[1], russian_text.analyzer()
                    )[0]
                ):
                    held.append(dict(item, reason="verify paradigm or stress source"))
                    continue
                updates["form_key"] = inflection.fold(after)
            elif table in russian_cleanup.IDENTITIES:
                held.append(dict(item, reason="identity or source-backed spelling"))
                continue
            else:
                origin = repair.origin(db, table, old)
                prior_review = db.execute(
                    "SELECT 1 FROM content_origins WHERE record_type=? AND record_id=? AND reviewed_hash IS NOT NULL",
                    (table, row[pk]),
                ).fetchone()
                if origin["origin"] != "ai" or prior_review:
                    held.append(dict(item, reason="protected content"))
                    continue
                if (
                    table in ("patterns", "examples")
                    and not db.execute(
                        """
                    SELECT 1 FROM senses s JOIN lexemes l ON l.id=s.lexeme_id
                    WHERE s.id=? AND s.active AND l.human_status='unreviewed' AND l.notes=''""",
                        (row["sense_id"],),
                    ).fetchone()
                ):
                    held.append(dict(item, reason="protected parent"))
                    continue
                if (
                    table in ("constructions", "construction_examples")
                    and not db.execute(
                        "SELECT 1 FROM constructions WHERE id=? AND human_status='unreviewed' AND notes=''",
                        (old.get("construction_id", row[pk]),),
                    ).fetchone()
                ):
                    held.append(dict(item, reason="protected construction"))
                    continue
                if table == "constructions":
                    from .constructions import key

                    updates["pattern_key"] = key(after)
            unique = russian_cleanup.UNIQUE.get(table) or ("sense_id", column)
            values = tuple(updates.get(k, old.get(k)) for k in unique)
            where = " AND ".join(f"{k}=?" for k in unique)
            if (
                values in reserved
                or db.execute(
                    f"SELECT 1 FROM {table} WHERE {where} AND {pk}!=?",
                    (*values, row[pk]),
                ).fetchone()
            ):
                held.append(dict(item, reason="duplicate"))
                continue
            reserved.add(values)
            changes.append(
                dict(item, updates=updates, revision=repair.fingerprint(old))
            )
    return changes, held


def plan(db):
    if not book_refs.has_table(db, book_refs.ATTESTATIONS):
        raise ValueError("Upgrade the dictionary before running OCR cleanup")
    links, proofs, held = ocr_variants.plan(db)
    variants = {
        src for src, (_, role) in lexical.active(db).items() if role == "spelling"
    }
    variants.update(link["source"] for link in links)
    changes, protected = content(db, variants)
    return dict(links=links, proofs=proofs, changes=changes), held + protected


def execute(db, actions):
    for link in actions["links"]:
        lexical.link(db, link["source"], link["target"], "spelling", "ocr-cleanup-v1")
    for row in actions["proofs"]:
        # Plan excluded existing and stale receipts. Never upsert over a decision.
        if db.execute(
            "SELECT 1 FROM _rx_book_attestations WHERE lexeme_id=? AND page_id=?",
            (row["lexeme_id"], row["page_id"]),
        ).fetchone():
            raise ValueError("Existing witness")
    book_attribution.store_proofs(db, actions["proofs"])
    for row in actions["proofs"]:
        if not db.execute(
            "SELECT 1 FROM _rx_current_attestations WHERE lexeme_id=? AND page_id=? AND surface=?",
            (row["lexeme_id"], row["page_id"], row["surface"]),
        ).fetchone():
            raise ValueError("Unverified spelling witness")
    for change in actions["changes"]:
        table = change["table"]
        updates = change["updates"]
        old = dict(
            db.execute(f"SELECT * FROM {table} WHERE id=?", (change["id"],)).fetchone()
        )
        if repair.fingerprint(old) != change["revision"]:
            raise ValueError("Changed record")
        fields = ",".join(f"{name}=?" for name in updates)
        db.execute(
            f"UPDATE {table} SET {fields} WHERE id=?", (*updates.values(), change["id"])
        )
        russian_cleanup.refresh_hashes(db, table, old, updates)
    _check(db)


def diagnostics(db):
    """Include provenance-only flags and all field matches in the private report."""
    pages, books = [], {}
    for pid, bid, pdf, raw, title in db.execute(
        "SELECT p.id,book_id,pdf_page,markdown,title FROM pages p JOIN books b ON p.book_id=b.id ORDER BY p.id"
    ):
        _, changes, issues = ocr_quality.page_checks(raw, contexts=True)
        page = dict(id=pid, book=bid, pdf=pdf, changes=changes, issues=issues)
        pages.append(page)
        summary = books.setdefault(bid, dict(title=title, pages=0, flagged=0, empty=[]))
        summary["pages"] += 1
        summary["flagged"] += bool(issues)
        if not raw.strip():
            summary["empty"].append(pdf)
    return dict(
        books=books, pages=pages, lexical_matches=ocr_quality.lexical_hits(db, pages)
    )


def preview(live, root):
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as tmp:
        copy = Path(tmp) / "trial.db"
        snapshot(live, copy)
        with write_database(copy) as db:
            db.execute("BEGIN IMMEDIATE")
            data = diagnostics(db)
            actions, held = plan(db)
            execute(db, actions)
            if any(plan(db)[0].values()):
                raise RuntimeError("Rehearsal left pending automatic changes")
    revision = repair.fingerprint(actions) if any(actions.values()) else "-"
    report = dict(
        **data,
        actions=actions,
        held=held,
        revision=revision,
        integrity="ok",
        live_mutation="none",
    )
    atomic_json(root / "latest.json", report)
    if revision != "-":
        atomic_json(
            root / (revision + ".json"), dict(actions=actions, revision=revision)
        )
    return report


def apply(live, backups, revision):
    with write_database(live) as db:
        version = db.execute("PRAGMA data_version").fetchone()[0]
        actions, _ = plan(db)
        if not any(actions.values()) or repair.fingerprint(actions) != revision:
            raise ValueError("Dictionary or selection changed. Run the preview again.")
        backup = _backup(live, backups, "ocr-cleanup")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA data_version").fetchone()[0] != version:
            raise ValueError("Dictionary changed during backup. Run again.")
        execute(db, actions)
        if any(plan(db)[0].values()):
            raise RuntimeError("Unexpected follow-up repairs. Rolled back.")
    return dict(
        saved={k: len(v) for k, v in actions.items()},
        backup=str(backup),
        integrity="ok",
        remaining_automatic=0,
    )


def show(report, details=False):
    for book in report["books"].values():
        print(
            f"{book['title']} · {book['flagged']}/{book['pages']} pages flagged · empty PDF pages {book['empty']}"
        )
    actions = report["actions"]
    for link in actions["links"]:
        print(
            f"Link {link['before']} → {link['after']} · {link['relations']} relations · {link['families']} families retained"
        )
    print(
        f"{len(actions['proofs'])} new page witnesses · {len(actions['changes'])} dictionary corrections"
    )
    for item in actions["changes"][: None if details else 8]:
        print(f"{item['table']} #{item['id']} · {item['before']!r} → {item['after']!r}")
    print("Held", dict(Counter(item["reason"] for item in report["held"])))
    for item in report["held"]:
        if "table" not in item and not details:
            print(f"Unchanged · {item['before']} · {item['reason']}")
    if details:
        for item in report["held"] + actions["proofs"]:
            print(json.dumps(item, ensure_ascii=False))
    print("Rehearsal passed. Live dictionary unchanged. Report", ROOT / "latest.json")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("preview", "advise", "apply"))
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--revision")
    parser.add_argument("--model", default=MODEL)
    args = parser.parse_args()
    with lock(ROOT):
        if args.step == "preview":
            from contextlib import redirect_stdout

            with redirect_stdout(sys.stderr):
                report = preview(LIVE, ROOT)
                show(report, args.details)
            print(report["revision"])
        elif args.step == "advise":
            from .ocr_opinions import advise

            advise(ROOT, args.model, args.revision)
        else:
            result = apply(LIVE, BACKUPS, args.revision)
            atomic_json(ROOT / (args.revision + ".saved.json"), result)
            print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
