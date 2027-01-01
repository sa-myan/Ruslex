"""One-workspace book import: resumable AI, additive enrichment, one promotion.

The worker never writes live. This simply orchestrates tested building blocks,
retaining every existing audit, authorization and append-only promotion guard.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .book_status import status as book_status
from .enrichment_merge import apply_enrichment
from .forms import resolve
from .ocr import import_book, inspect
from .promotion import (
    create_workspace,
    plan as promotion_plan,
    promote,
    workspace_paths,
)
from .storage import (
    atomic_json,
    prepare,
    read_database,
    write_database,
    staged_files,
    inputs,
    checked_workspace,
    new_word_ids,
)
from .workflow import run as enrich_run
from .relations_book import (
    scan as scan_relations,
    proposals as relationship_proposals,
    apply_safe as apply_safe_relations,
)
from .constructions import (
    scan as scan_constructions,
    proposals as construction_proposals,
)
from .review_auto import auto_keep_new_words
from .parallel import MAX_WORKERS

REFERENCE_DB = Path("/reference/openrussian.db")

SETTINGS_FILE = "book-run-settings.json"


def announce(stage: str, message: str) -> None:
    print(f"[AI book/{stage}] {message}", file=sys.stderr, flush=True)


def start(
    live: Path,
    workspace: Path,
    source: Path,
    *,
    book: str,
    edition: str,
    first: int | None,
    last: int | None,
    offset: int = 0,
    page_shift: int = 0,
    analyzer=None,
) -> dict:
    """Create one isolated workspace and OCR-import the requested pages."""
    if not book.strip():
        raise ValueError("Book title cannot be empty")
    # Validate input before creating the persistent workspace.
    inspected = inspect(source)
    if inspected["pages"] < 1:
        raise ValueError("OCR has no pages")
    # --page-shift converts OCR-local numbering to physical PDF numbering.
    # Apply it to the AUTOMATIC range as well; otherwise selecting the
    # unshifted bounds would drop the final pages of a partial PDF export.
    first = inspected["first_page"] + page_shift if first is None else first
    last = inspected["last_page"] + page_shift if last is None else last
    if first < 1 or last < first:
        raise ValueError("Invalid physical PDF page range after OCR page shift")
    create_workspace(live, workspace)
    from .book_finish import enroll

    enroll(workspace, book, references=True)
    with write_database(workspace / "candidate.db") as db:
        imported = import_book(
            db,
            title=book,
            edition=edition,
            source=source,
            first=first,
            last=last,
            offset=offset,
            page_shift=page_shift,
            analyzer=analyzer,
        )
    atomic_json(
        workspace / "book-import.json",
        {
            "book": book,
            "edition": edition,
            "ocr_source": str(source),
            "first": first,
            "last": last,
            "offset": offset,
            "page_shift": page_shift,
        },
    )
    return {
        "workspace": workspace.name,
        "ocr": imported,
        "status": book_status(workspace, book),
        "live_mutation": "none",
    }


def retrospective(live: Path, workspace: Path, *, book: str) -> dict:
    """Reuse an imported book's pages, never duplicate OCR or curated lexemes."""
    with read_database(live) as db:
        matched = db.execute(
            "SELECT id,edition FROM books WHERE title=?", (book,)
        ).fetchall()
        if len(matched) != 1:
            raise ValueError("Book must identify exactly one imported edition")
        pages = db.execute(
            "SELECT COUNT(*) FROM pages WHERE book_id=?", (matched[0]["id"],)
        ).fetchone()[0]
        if not pages:
            raise ValueError("Stored textbook has no pages")
    create_workspace(live, workspace)
    from .book_finish import enroll

    enroll(workspace, book, references=True)
    atomic_json(
        workspace / "book-import.json",
        {
            "book": book,
            "edition": matched[0]["edition"],
            "retrospective": True,
            "pages_reused": pages,
        },
    )
    return {
        "workspace": workspace.name,
        "pages_reused": pages,
        "no_ocr_reimport": True,
        "live_mutation": "none",
    }


def _settings(
    workspace: Path,
    *,
    book: str,
    model: str,
    verify_model: str | None,
    expressions: bool,
    dry_run: bool,
) -> dict:
    record = {
        "book": book,
        "model": model,
        "verify_model": verify_model,
        "expressions": expressions,
    }
    file = workspace / SETTINGS_FILE
    if file.exists():
        if json.loads(file.read_text(encoding="utf-8")) != record:
            raise RuntimeError(
                "This workspace is already bound to other model/settings; "
                "resume with the same values"
            )
    elif not dry_run:
        atomic_json(file, record)
    return record


def _select_new_words(workspace: Path) -> list[int]:
    """New admitted words only, never existing hidden or manually curated data."""
    with read_database(workspace / "baseline.db") as base, read_database(
        workspace / "candidate.db"
    ) as candidate:
        old = {row[0] for row in base.execute("SELECT id FROM lexemes")}
        return [
            row[0]
            for row in candidate.execute(
                "SELECT id FROM lexemes WHERE entry_type IN ('word','abbreviation') AND human_status!='hidden' ORDER BY id"
            )
            if row[0] not in old
        ]


def advance(
    live: Path,
    workspace: Path,
    *,
    book: str | None = None,
    model: str | None = None,
    verify_model: str | None = None,
    expressions: bool = True,
    max_batches: int | None = None,
    timeout: int = 300,
    dry_run: bool = False,
    executable: str = "opencode",
    complete: bool = False,
    workers: int = 1,
) -> dict:
    """Advance to the next unfinished step; safe to repeat after interruptions."""
    existing = workspace / SETTINGS_FILE
    if existing.is_file():
        previous = json.loads(existing.read_text(encoding="utf-8"))
        book = book or previous["book"]
        model = model or previous["model"]
        verify_model = verify_model or previous["verify_model"]
        expressions = expressions or previous["expressions"]
    elif book is None:
        imported = workspace / "book-import.json"
        if imported.is_file():
            book = json.loads(imported.read_text(encoding="utf-8"))["book"]
    if not book:
        raise ValueError("No book title specified or recorded in workspace")
    if not model or not model.strip():
        raise ValueError("Model ID is required on the first book-run")
    if verify_model and verify_model == model:
        raise ValueError("Verifier must be a distinct model ID")
    if max_batches is not None and max_batches < 1:
        raise ValueError("max-batches must be positive")
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ValueError(f"workers must be between 1 and {MAX_WORKERS}")
    workspace_paths(workspace)
    _settings(
        workspace,
        book=book,
        model=model,
        verify_model=verify_model,
        expressions=expressions,
        dry_run=dry_run,
    )
    summary = book_status(workspace, book)
    if (workspace / "promotion.json").exists():
        raise RuntimeError("Workspace was already promoted; create a new workspace")

    announce(
        "resume",
        f"{summary['pending_forms']} pending OCR forms; "
        f"book {book!r}; model {model}",
    )
    forms_outcome = None
    if summary["pending_forms"]:
        with (read_database if dry_run else write_database)(
            workspace / "candidate.db"
        ) as db:
            forms_outcome = resolve(
                db,
                workspace=workspace,
                book=book,
                model=model,
                executable=executable,
                batch_size=24,
                max_batches=max_batches,
                timeout=timeout,
                dry_run=dry_run,
                workers=workers,
            )
        summary = book_status(workspace, book)
        if dry_run or summary["pending_forms"]:
            return {
                "stage": "resolve_forms",
                "result": forms_outcome,
                "status": summary,
                "next": "Run book-run again",
                "live_mutation": "none",
            }
        # All mandatory OCR decisions are settled. Continue in this invocation
        # instead of forcing a second manual checkpoint.

    if dry_run:
        return {
            "stage": "enrichment",
            "status": summary,
            "preview": "No model calls or workspace writes in dry-run",
            "live_mutation": "none",
        }

    from lexicon_core import repair
    from . import quality

    with read_database(workspace / "candidate.db") as db:
        has_quality = repair.installed(db)
    stage = workspace / "enrichment"
    announce("enrichment", "OCR forms resolved; preparing vocabulary and page batches")
    if not (stage / "manifest.json").exists():
        # Freeze the new-word selection before enrichment's immutable snapshot.
        stage.mkdir(parents=True, exist_ok=True)
        atomic_json(stage / "new_lexemes.json", _select_new_words(workspace))
        prepared = prepare(workspace / "candidate.db", stage)
    else:
        prepared = None

    # The snapshot freezes exactly the book's admitted, retained lexemes and
    # pages before any model-dependent content is staged.
    for name, count in (("lexemes", 4), ("pages", 2)):
        if name == "pages" and not expressions:
            continue
        announce("enrichment", f"stage {name} starting/resuming")
        progress = enrich_run(
            stage,
            stage=name,
            model=model,
            executable=executable,
            batch_size=count,
            max_batches=max_batches,
            timeout=timeout,
            verify_model=verify_model,
            book=book,
            workers=workers,
        )
        if progress["remaining_batches"]:
            return {
                "stage": "enrich_" + name,
                "prepared": prepared,
                "result": progress,
                "status": summary,
                "next": "Run book-run again",
                "live_mutation": "none",
            }

    if not (workspace / "enrichment_review.json").is_file():
        any_staged = any(staged_files(stage, name) for name in ("lexemes", "pages"))
        if any_staged:
            applied = apply_enrichment(workspace)
        else:
            applied = {"nothing_to_enrich": True}
            atomic_json(
                workspace / "enrichment_review.json",
                {
                    "statistics": applied,
                    "unapplied_relationships": [],
                    "component_words_for_followup": [],
                },
            )
    else:
        applied = {"already_applied": True}

    if has_quality:
        candidate = workspace / "candidate.db"
        evidence_work = workspace / "evidence_quality"
        if not (evidence_work / "applied.json").exists():
            announce("evidence", "Validating useful lexeme-level textbook excerpts")
            progress = quality.run(
                candidate,
                evidence_work,
                kind="evidence",
                model=model,
                book=book,
                max_items=max_batches,
                timeout=timeout,
                only_candidates=True, workers=workers,
            )
            if progress["remaining"]:
                return {
                    "stage": "evidence",
                    "result": progress,
                    "next": "Run book-run again",
                    "live_mutation": "none",
                }
            result = quality.apply(
                candidate, evidence_work, workspace / "quality_backups", confirmed=True
            )
            # quality.apply saves its resumable applied-unit marker.

    if has_quality:
        example_work = workspace / "example_quality"
        if not (example_work / "applied.json").exists():
            announce("examples", "Checking usage patterns and filling example gaps")
            # Book promotion is append-only: audit new meanings here. The
            # dictionary-wide maintain audit handles existing material separately.
            with read_database(workspace / "baseline.db") as base_db, read_database(
                workspace / "candidate.db"
            ) as candidate_db:
                old_senses = {r[0] for r in base_db.execute("SELECT id FROM senses")}
                new_senses = {
                    r[0] for r in candidate_db.execute("SELECT id FROM senses")
                } - old_senses
            progress = quality.run(
                workspace / "candidate.db",
                example_work,
                kind="examples",
                model=model,
                sense_ids=new_senses, workers=workers,
                max_items=max_batches,
                timeout=timeout,
            )
            if progress["remaining"]:
                return {
                    "stage": "examples",
                    "result": progress,
                    "next": "Run book-run again",
                    "live_mutation": "none",
                }
            result = quality.apply(
                workspace / "candidate.db",
                example_work,
                workspace / "quality_backups",
                confirmed=True,
            )
            # quality.apply saves its resumable applied-unit marker.

    if has_quality:
        atomic_json(workspace / "quality_completion.json", {"version": repair.VERSION})

    if complete:
        rel_work = workspace / "relationships"
        announce("relationships", "Checking relationships for all book-attested words")
        rel = scan_relations(
            workspace / "candidate.db",
            rel_work,
            book=book,
            model=model,
            verify_model=verify_model,
            reference=REFERENCE_DB,
            max_batches=max_batches,
            timeout=timeout,
            executable=executable,
            workers=workers,
        )
        if rel["remaining_batches"]:
            return {
                "stage": "relationships",
                "result": rel,
                "next": "Run book-run again",
                "live_mutation": "none",
            }
        review_file = workspace / "book_relationships_review.json"
        rel_report = (
            json.loads(review_file.read_text(encoding="utf-8"))
            if review_file.exists()
            else apply_safe_relations(
                workspace / "candidate.db", rel_work, reference=REFERENCE_DB
            )
        )
        construction_work = workspace / "constructions"
        announce("constructions", "Scanning the book's pages and expressions")
        construction_progress = scan_constructions(
            workspace / "candidate.db",
            construction_work,
            book=book,
            model=model,
            kind="all",
            max_batches=max_batches,
            timeout=timeout,
            executable=executable,
            workers=workers,
        )
        if construction_progress["remaining_batches"]:
            return {
                "stage": "constructions",
                "result": construction_progress,
                "next": "Run book-run again",
                "live_mutation": "none",
            }
        construction_report = construction_proposals(construction_work)
        auto_file = workspace / "book_auto_review.json"
        auto = (
            json.loads(auto_file.read_text(encoding="utf-8"))
            if auto_file.is_file()
            else auto_keep_new_words(
                workspace / "candidate.db",
                workspace / "baseline.db",
                book,
                REFERENCE_DB,
            )
        )
        if not auto_file.is_file():
            atomic_json(auto_file, auto)
        from .book_aftercare import book_coverage
        with read_database(workspace / "candidate.db") as db:
            coverage = book_coverage(db, book)
        if coverage["missing"]:
            announce("coverage", f'{coverage["missing"]} entries have no active meaning. See Review checks after import.')
        atomic_json(workspace / "book_meaning_gaps.json", coverage)
        atomic_json(
            workspace / "book_completion.json",
            {
                "book": book,
                "expressions_scanned": expressions,
                "relationships_completed": True,
                "constructions_completed": True,
                "relationship_auto": len(rel_report["auto"]),
                "relationship_review": len(rel_report["needs_review"]),
                "construction_proposals": len(construction_report["proposals"]),
                "auto_review": auto,
                "meaning_coverage": coverage,
            },
        )
    announce("complete", "AI processing complete; review the promotion plan")
    return {
        "stage": "ready_for_promotion",
        "form_review": forms_outcome,
        "enrichment": applied,
        "status": book_status(workspace, book),
        "plan": promotion_plan(live, workspace),
        "next": "Review plan, then run book-promote --confirm",
        "live_mutation": "none",
    }


def finalize(
    live: Path,
    workspace: Path,
    backups: Path,
    *,
    confirmed: bool,
    complete: bool = False,
) -> dict:
    if not confirmed:
        raise ValueError("Explicit --confirm required")
    settings = workspace / SETTINGS_FILE
    if not settings.is_file():
        raise RuntimeError("Run book-run first")
    if complete:
        completion_file = workspace / "book_completion.json"
        if not completion_file.is_file():
            raise RuntimeError("Full book stages not completed; run book-run")
        recorded = json.loads(completion_file.read_text(encoding="utf-8"))
        if not all(
            recorded.get(x)
            for x in (
                "expressions_scanned",
                "relationships_completed",
                "constructions_completed",
            )
        ):
            raise RuntimeError("Required book stage was skipped")
    if not (workspace / "enrichment_review.json").is_file():
        # Valid for a textbook with no new senses/expressions only if all AI
        # enrichment inputs really had no work.
        from .storage import checked_workspace, inputs

        stage = workspace / "enrichment"
        source = checked_workspace(stage)
        config = json.loads(settings.read_text(encoding="utf-8"))
        with read_database(source) as db:
            expected = sum(
                1
                for _ in inputs(
                    db,
                    "lexemes",
                    book=config["book"],
                    allow_new_ids=new_word_ids(stage),
                )
            )
            expected += (
                sum(1 for _ in inputs(db, "pages", book=config["book"]))
                if config["expressions"]
                else 0
            )
        if expected:
            raise RuntimeError("Incomplete enrichment; finish book-run")
    if expected := os.getenv("RUSLEX_REVIEWED_BOOK"):
        from .intelligent_worker import book_revision, checksum

        if book_revision(workspace) != expected:
            raise ValueError(
                "The reviewed candidate changed. Repeat the import rehearsal."
            )
        upload = Path(
            json.loads((workspace / "book-import.json").read_text())["ocr_source"]
        )
        if checksum(upload) != (workspace / "upload.sha256").read_text():
            raise ValueError("The reviewed OCR input changed")
    prior = workspace / "promotion.json"
    from lexicon_core import repair

    with read_database(workspace / "candidate.db") as candidate_db:
        current_core = repair.installed(candidate_db)
    if current_core and not prior.exists():
        completion = workspace / "quality_completion.json"
        if (
            not completion.exists()
            or json.loads(completion.read_text()).get("version") not in {3, 4, 5, 6, 7, repair.VERSION}
        ):
            raise RuntimeError(
                "Evidence and example checks are required; resume book-run before book-promote"
            )
    result = (
        json.loads(prior.read_text(encoding="utf-8"))
        if complete and prior.exists()
        else promote(live, workspace, backups, confirmed=True)
    )
    if complete and not prior.is_file():
        # A retrospective pass can have zero additive rows. Persist that
        # verified no-op so the idempotent aftercare can still finish safely.
        atomic_json(prior, result)
    media_marker = workspace / "book_media_completion.json"
    imported = workspace / "book-import.json"
    if imported.exists() and not media_marker.exists():
        from lexicon_core import repair

        with read_database(live) as db:
            has_media = repair.installed(db)
        record = json.loads(imported.read_text())
        source = Path(record["ocr_source"]) if record.get("ocr_source") else None
        if has_media and source and source.exists():
            from .source_media import attach

            media_report = attach(
                live,
                source,
                Path("/media"),
                backups,
                book=record["book"],
                confirmed=True,
            )
            atomic_json(media_marker, media_report)
    if not complete:
        return {**result, "book_pipeline": True}
    from .book_finish import enroll_unfinished

    enroll_unfinished(workspace, recorded["book"])
    from .constructions import (
        initialize as construction_init,
        stage as construction_stage,
    )

    construction_marker = workspace / "book_construction_completion.json"
    if construction_marker.is_file():
        saved = json.loads(construction_marker.read_text(encoding="utf-8"))
        if saved.get("book") != recorded["book"] or not saved.get("completed"):
            raise RuntimeError("Invalid construction completion checkpoint")
        construction = saved["result"]
    else:
        construction_init(live, backups)
        construction = construction_stage(
            live, workspace / "constructions", backups, confirmed=True
        )
        atomic_json(
            construction_marker,
            {
                "book": recorded["book"],
                "completed": True,
                "result": construction,
            },
        )
    aftercare_marker = workspace / "book_aftercare_completion.json"
    if aftercare_marker.is_file():
        saved = json.loads(aftercare_marker.read_text(encoding="utf-8"))
        if saved.get("book") != recorded["book"] or not saved.get(
            "all_stages_completed"
        ):
            raise RuntimeError("Invalid aftercare completion checkpoint")
        aftercare = {
            "already_completed": True,
            "completed_stages": saved["completed_stages"],
        }
    else:
        from .book_aftercare import run as finish_capabilities

        aftercare = finish_capabilities(
            live,
            workspace,
            backups,
            REFERENCE_DB,
            book=recorded["book"],
            confirmed=True,
        )
    return {
        **result,
        "book_pipeline": True,
        "constructions": construction,
        "aftercare": aftercare,
        "relationship_review_file": str(workspace / "book_relationships_review.json"),
    }
