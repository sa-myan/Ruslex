"""On-demand VPS processing: OCR → AI review → optional enrichment → promotion.

All commands operate on candidate databases in /work, except 'plan' which
reads the live database and 'promote' which performs a guarded append-only
transaction. The public website never calls this module.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from contextlib import closing, ExitStack
from .parallel import MAX_WORKERS, workspace_writer
from pathlib import Path

from .audit import connect_read_only, make_audit
from . import paronyms
from .constructions import (
    initialize as constructions_init,
    scan as constructions_scan,
    proposals as constructions_plan,
    apply as constructions_apply,
    stage as constructions_stage,
    pages_preview as constructions_pages,
)
from .book_status import status as book_status
from .abbreviations import (
    plan as abbreviation_plan,
    rehearse as abbreviation_rehearse,
    initialize as abbreviation_init,
    categorize as abbreviation_categorize,
)
from .paradigms import (
    initialize as forms_initialize,
    plan as forms_plan,
    backfill as forms_backfill,
    rehearse as forms_rehearse,
)
from .form_stress import (
    initialize as form_stress_initialize,
    plan as form_stress_plan,
    apply as form_stress_apply,
    rehearse as form_stress_rehearse,
)
from .enrichment_merge import apply_enrichment
from .forms import resolve, review_batch, apply_decisions, reopen_excluded
from .openrussian import (
    connect_reference,
    lookup,
    result as reference_result,
    verify_schema,
    reference_fingerprint,
)
from .reference_audit import audit_entries, write_report, suggested_report_path
from .stress_diagnostics import diagnose as diagnose_stress
from .stress_ai import (
    analyze as stress_ai_analyze,
    plan as stress_ai_plan,
    apply as stress_ai_apply,
    parse_approval_ids,
    preview_approvals as stress_ai_approval_preview,
)
from .pronunciations import (
    initialize as stress_initialize,
    backfill_plan as stress_plan,
    apply_backfill as stress_apply,
    rehearse as stress_rehearse,
)
from .pronunciation_review import (
    initialize as review_init,
    plan as review_plan,
    candidates_plan as review_candidates_plan,
    refresh_candidates as review_candidates_refresh,
)
from .ocr import import_book, inspect
from .pos_audit import audit as pos_audit
from .pos_repair import plan as pos_repair_plan, apply as pos_repair_apply
from .sense_cleanup import (
    plan as sense_cleanup_plan,
    initialize as sense_cleanup_init,
    recover as sense_cleanup_recover,
    suggest as sense_cleanup_suggest,
    stage as sense_cleanup_stage,
)
from .participles import (
    plan as participles_plan,
    initialize as participles_init,
    backfill as participles_backfill,
)
from .promotion import create_workspace, plan, promote, workspace_paths
from .storage import atomic_json, inventory, prepare, read_database, write_database
from .workflow import report, run

LIVE_DB = Path("/live/lexicon.db")
WORK_ROOT = Path("/work")
OCR_ROOT = Path("/ocr")
BACKUP_ROOT = Path("/backups")
REFERENCE_DB = Path("/reference/openrussian.db")


def workspace_dir(name: str) -> Path:
    if (
        not name
        or name in {".", "..", "state", "logs", "status", "backups", "provider-receipts"}
        or any(
            char
            not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
            for char in name
        )
    ):
        raise ValueError(
            "Workspace name must contain only letters, numbers, underscore or hyphen"
        )
    return WORK_ROOT / name


def add_workspace(command):
    command.add_argument("name", help="Workspace identifier, e.g. russian_book_2")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    from lexicon_core import exception_review as inbox_review

    ai_review = commands.add_parser(
        "review-ai", help="Get a second AI opinion on open review inbox items"
    )
    review_commands = ai_review.add_subparsers(dest="action", required=True)
    second_pass = review_commands.add_parser("run")
    add_workspace(second_pass)
    second_pass.add_argument("--category", required=True, choices=inbox_review.QUEUES)
    second_pass.add_argument("--model", required=True)
    second_pass.add_argument("--limit", type=int, default=30)
    second_pass.add_argument("--after", type=int, default=0)
    second_pass.add_argument("--workers", type=int, default=1, choices=range(1, MAX_WORKERS+1))
    second_pass.add_argument("--timeout", type=int, default=300)
    upgrade = commands.add_parser(
        "workspace-upgrade",
        help="Rehearse/reuse an unchanged pre-upgrade book workspace",
    )
    add_workspace(upgrade)
    upgrade.add_argument("--confirm", action="store_true")
    quality_ocr = commands.add_parser("ocr-audit", help="Check Russian OCR and compare attached originals offline")
    quality_ocr.add_argument("--text-only", action="store_true", help="Skip independent PDF recognition")
    spelling = commands.add_parser(
        "russian-cleanup",
        help="Inspect or repair mixed Latin and Cyrillic dictionary spellings",
    )
    spelling.add_argument("--confirm", action="store_true")
    spelling.add_argument("--page", type=int, help="Trace a stored page ID to its source OCR export")
    spelling.add_argument("--quote", help="Check this exact quotation on the specified page")
    spelling.add_argument(
        "--details",
        action="store_true",
        help="List every changed and unresolved record",
    )
    audit_dictionary = commands.add_parser("dictionary-audit", help="Check all current word identities, forms, senses and citations offline")
    audit_output = audit_dictionary.add_mutually_exclusive_group()
    audit_output.add_argument("--details", action="store_true")
    audit_output.add_argument("--compact", action="store_true", help="Group open findings with brief context, after repair if confirmed")
    audit_dictionary.add_argument("--confirm", action="store_true")
    resolve_dictionary = commands.add_parser("dictionary-resolve",help="Internal stages of dictionary-finish")
    resolve_dictionary.add_argument("step",choices=["prepare","run","apply"])
    resolve_dictionary.add_argument("--model")
    resolve_dictionary.add_argument("--reuse")
    resolve_dictionary.add_argument("--recovery-workspace")
    resolve_dictionary.add_argument("--workers",type=int,choices=range(1,MAX_WORKERS+1),default=2)
    resolve_dictionary.add_argument("--confirm",action="store_true")
    adverbs = commands.add_parser("adverb-repair", help="Audit comparative components and quantity senses offline")
    adverbs.add_argument("--lemma", required=True, choices=["мало","много"])
    adverbs.add_argument("--confirm", action="store_true")
    refs = commands.add_parser("book-references", help="Recover book provenance from promoted workspaces, without AI")
    refs.add_argument("--confirm", action="store_true")
    baseline = commands.add_parser("dictionary-baseline", help="Save a private offline dictionary and relationship report")
    baseline.add_argument("--compare-to", metavar="TIMESTAMP.json", help="Compare a saved baseline and list short finding labels")
    gaps = commands.add_parser("book-gaps", help="Audit visible entries without a confirmed book, offline")
    gaps.add_argument("--before", metavar="BACKUP.db", help="Compare a previous processing backup by filename")
    gaps.add_argument("--meanings", metavar="WORKSPACE", help="Check saved context-meaning decisions")
    gaps.add_argument("--details", action="store_true", help="Include every current gap and change by entry ID")
    associate = commands.add_parser("book-associate", help="Link clear word and expression occurrences across books offline")
    associate.add_argument("--entry-id", action="append", type=int, default=[])
    associate.add_argument("--details", action="store_true", help="Include each proposed page and surface")
    associate.add_argument("--confirm", action="store_true", help="Save independent lexical witnesses after a backup")
    reconcile = commands.add_parser("book-reconcile", help="Search for missing book references using Russian inflections, offline")
    reconcile.add_argument("--compact", action="store_true", help="Summarize coverage and show proposed witnesses only")
    reconcile.add_argument("--all-books", action="store_true", help="Include missing books for partially referenced entries")
    reconcile.add_argument(
        "--list-missing-meanings",
        action="store_true",
        help="List all scoped entries without a usable active meaning",
    )
    reconcile.add_argument(
        "--proofs-only",
        action="store_true",
        help="Only check strict glossary references. Leave review cards and no-hit labels alone.",
    )
    reconcile.add_argument("--entry-id", action="append", type=int, default=[], help="Limit to these entries and show passages")
    reconcile.add_argument("--confirm", action="store_true", help="Apply validated references and stage unresolved passages for review")
    finish_refs = commands.add_parser("book-reconcile-new", help="Reconcile a newly promoted book")
    add_workspace(finish_refs)
    finish_refs.add_argument("--associate-only", action="store_true")
    finish_refs.add_argument("--confirm", action="store_true", required=True)
    refs.add_argument("--scan", action="store_true",
                      help="Find explicit bilingual glossary references in saved OCR")
    cleanup = commands.add_parser("identity-cleanup", help="Reuse saved audits to resolve lexical identities offline")
    cleanup.add_argument("action", choices=("plan", "apply", "clear"))
    add_workspace(cleanup)
    cleanup.add_argument("--case", action="append", default=[])
    cleanup.add_argument("--token")
    cleanup.add_argument("--confirm", action="store_true")
    cleanup.add_argument("--details", action="store_true")
    cleanup.add_argument("--restored-place", action="append", default=[], metavar="EVENT:LEMMA:ENGLISH",
                         help="Preview a restored place against a saved rejection quote. Repeat for a batch.")
    identity = commands.add_parser("identity-audit", help="Review lexical identities and manual exclusions")
    identity.add_argument("action", choices=("plan","status","run","apply","clear"))
    add_workspace(identity)
    identity.add_argument("--scope", choices=("entries","geography","rejects","usage","imported","gaps","imported-gaps"), default="entries")
    identity.add_argument("--case", action="append", default=[])
    identity.add_argument("--labels-token", help="Approve exactly the label-only changes from plan")
    identity.add_argument("--model")
    identity.add_argument("--workers", type=int, choices=(1,2,3), default=1)
    identity.add_argument("--max-items", type=int)
    identity.add_argument("--details", action="store_true")
    identity.add_argument("--confirm", action="store_true")
    meanings = commands.add_parser("context-meanings", help="Recover missing English meanings from textbook passages")
    meanings.add_argument("action", choices=("plan","status","run","apply"))
    add_workspace(meanings)
    meanings.add_argument("--model", help="Full provider/model ID for run")
    meanings.add_argument("--workers", type=int, choices=(1,2,3), default=1)
    meanings.add_argument("--max-items", type=int)
    meanings.add_argument("--entry-id", type=int, action="append", default=[])
    meanings.add_argument("--details", action="store_true", help="Show private passages on plan or status")
    meanings.add_argument("--compact", action="store_true", help="Summarize protected entries and saved proposals on plan/status")
    meanings.add_argument("--review-lists", action="store_true", help="Separate meaning-only review of protected vocabulary lists")
    meanings.add_argument("--confirm", action="store_true")
    ref_review = commands.add_parser("book-reference-review", help="Review only unresolved book membership")
    ref_review.add_argument("action", choices=("run","plan","status","apply"))
    ref_review.add_argument("name")
    ref_review.add_argument("--model", help="Provider/model ID, defaults to the saved reviewer on resume")
    ref_review.add_argument("--workers", type=int, choices=(1,2,3), default=1)
    ref_review.add_argument("--max-items", type=int)
    ref_review.add_argument("--confirm", action="store_true")
    ref_review.add_argument("--compact", action="store_true", help="Show counts without quotations")
    ref_review.add_argument("--hold", metavar="ENTRY_ID:PAGE_ID", action="append", default=[],
                            help="Keep a staged positive in editor review during plan/status/apply (repeatable)")
    ref_review.add_argument("--explain", action="store_true", help="Report why candidates were excluded (plan/status)")
    ref_review.add_argument("--entry-id", type=int, action="append", default=[],
                            help="Show decisions for one ID or limit a teaching-material, fresh OCR or staged run (repeatable)")
    ref_scope = ref_review.add_mutually_exclusive_group()
    ref_scope.add_argument("--review-teaching-material", action="store_true",
                           help="Review only legacy teaching-format removals for book membership")
    ref_scope.add_argument("--review-staged", action="store_true",
                           help="Review only unresolved, staged passages")
    ref_scope.add_argument("--review-import", action="store_true",
                           help="Limit staged review to the current import receipt")
    ref_scope.add_argument("--review-new-ocr", action="store_true",
                           help="Check fresh OCR pages for entries with unconfirmed sources")
    media = commands.add_parser(
        "source-media", help="Attach local OCR images and original PDF"
    )
    media.add_argument("--book", required=True)
    media.add_argument("--source", type=Path, required=True)
    media.add_argument("--pdf", type=Path)
    media.add_argument("--confirm", action="store_true")
    quality = commands.add_parser(
        "quality", help="Resumable evidence and example/pattern audit"
    )
    quality.add_argument("action", choices=("run", "plan", "apply", "origins"))
    quality.add_argument("name")
    quality.add_argument("--kind", choices=("evidence", "examples"), default="examples")
    quality.add_argument("--model", default="openai/gpt-6.1-sol")
    quality.add_argument("--book")
    quality.add_argument("--max-items", type=int)
    quality.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    quality.add_argument("--confirm", action="store_true")

    family_cmd = commands.add_parser(
        "families", help="Resumable word-family and prefix-branch audit"
    )
    family_cmd.add_argument("action", choices=("run", "plan", "status", "apply"))
    family_cmd.add_argument("name")
    family_cmd.add_argument("--model", default="openai/gpt-6.2-sol")
    family_cmd.add_argument("--book")
    family_cmd.add_argument("--max-items", type=int)
    family_cmd.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    family_cmd.add_argument("--batch-size", type=int, default=8)
    family_cmd.add_argument("--include-assigned", action="store_true")
    family_cmd.add_argument("--confirm", action="store_true")
    for command in ("book-families-run", "book-families-apply"):
        family_book = commands.add_parser(
            command, help="Resume post-promotion book word families"
        )
        add_workspace(family_book)
        family_book.add_argument("--confirm", action="store_true")
        family_book.add_argument("--max-items", type=int)
        family_book.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)

    book_paronym_run = commands.add_parser(
        "book-paronyms-run", help="Resume incremental paronym review for newly imported words")
    add_workspace(book_paronym_run)
    book_paronym_run.add_argument("--max-batches", type=int)
    book_paronym_run.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    book_paronym_apply = commands.add_parser(
        "book-paronyms-apply", help="Stage saved book paronym decisions offline")
    add_workspace(book_paronym_apply)
    book_paronym_apply.add_argument("--confirm", action="store_true")

    paronym_cmd = commands.add_parser(
        "paronyms", help="Whole-dictionary paronym audit and review"
    )
    paronym_actions = paronym_cmd.add_subparsers(dest="paronym_action", required=True)
    paronym_actions.add_parser("init").add_argument(
        "--confirm", action="store_true", required=True
    )
    paronym_run = paronym_actions.add_parser(
        "run", help="Resume an AI check of every stored word"
    )
    paronym_run.add_argument("name")
    paronym_run.add_argument("--model", required=True)
    paronym_run.add_argument("--batch-size", type=int, default=8)
    paronym_run.add_argument("--max-batches", type=int)
    paronym_run.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    paronym_run.add_argument("--timeout", type=int, default=300)
    paronym_actions.add_parser(
        "plan", help="Show saved audit coverage and proposals"
    ).add_argument("name")
    paronym_actions.add_parser(
        "stats", help="Compact audit findings, confidence and review statistics"
    ).add_argument("name")
    paronym_status = paronym_actions.add_parser(
        "status", help="Compact progress and current running/quota state"
    )
    paronym_status.add_argument("name")
    paronym_status.add_argument(
        "--json", action="store_true", help="Return compact structured status"
    )
    paronym_stage = paronym_actions.add_parser(
        "stage", help="Stage proposals for the review inbox"
    )
    paronym_stage.add_argument("name")
    paronym_stage.add_argument("--confirm", action="store_true", required=True)

    commands.add_parser("inventory", help="Read-only statistics on the live dictionary")
    pos_review = commands.add_parser(
        "pos-audit", help="Read-only audit of lexical POS versus OCR morphology"
    )
    pos_review.add_argument("--book", help="Filter entries attested in this book")
    pos_review.add_argument(
        "--limit",
        type=int,
        default=200,
        help="Maximum diagnostic items to display, 1-1000",
    )
    pos_fix = commands.add_parser("pos-repair", help="Guarded legacy POS repair")
    pos_fix_actions = pos_fix.add_subparsers(dest="pos_fix_action", required=True)
    fix_plan = pos_fix_actions.add_parser("plan", help="Read-only repair plan")
    fix_plan.add_argument("--book", help="Filter to one imported book")
    fix_plan.add_argument("--limit", type=int, default=50)
    fix_apply = pos_fix_actions.add_parser("apply", help="Backup-protected repair")
    fix_apply.add_argument("--book", help="Filter to one imported book")
    fix_apply.add_argument("--confirm", action="store_true", required=True)
    cleanup = commands.add_parser(
        "sense-cleanup", help="Semantic review candidates and optional AI suggestions"
    )
    cleanup_actions = cleanup.add_subparsers(dest="sense_cleanup_action", required=True)
    cleanup_actions.add_parser("plan", help="Read-only review counts")
    for name in ("init", "recover"):
        subcommand = cleanup_actions.add_parser(name)
        subcommand.add_argument("--confirm", action="store_true", required=True)
    suggest_action = cleanup_actions.add_parser(
        "suggest", help="One optional AI comparison per verb, staging only"
    )
    suggest_action.add_argument("name", help="Workspace name under /work")
    suggest_action.add_argument("--model", required=True)
    suggest_action.add_argument(
        "--limit", type=int, default=12, help="Maximum number of verbs to process"
    )
    suggest_action.add_argument("--timeout", type=int, default=240)
    stage_action = cleanup_actions.add_parser(
        "stage", help="Stage AI proposals into reviewer queue, without approving"
    )
    stage_action.add_argument("name")
    stage_action.add_argument("--confirm", action="store_true", required=True)
    participles = commands.add_parser(
        "participles", help="Attested participle entries linked to source verbs"
    )
    participle_steps = participles.add_subparsers(
        dest="participle_action", required=True
    )
    participle_plan = participle_steps.add_parser(
        "plan", help="Read-only OCR participle extraction plan"
    )
    participle_plan.add_argument("--book", help="Only forms attested in the given book")
    participle_plan.add_argument("--limit", type=int, default=20)
    for name in ("init", "backfill"):
        command = participle_steps.add_parser(name)
        command.add_argument("--confirm", action="store_true", required=True)
        if name == "backfill":
            command.add_argument("--book", help="Only forms attested in the given book")
    constructions = commands.add_parser(
        "constructions", help="Productive constructions: historical audit"
    )
    actions = constructions.add_subparsers(dest="construction_action", required=True)
    actions.add_parser(
        "init", help="Install construction tables with backup"
    ).add_argument("--confirm", action="store_true", required=True)
    scan_action = actions.add_parser(
        "scan", help="Resume grounded AI scan of pages and expressions"
    )
    scan_action.add_argument("name")
    scan_action.add_argument("--book", help="Exact book title, or omit for all books")
    scan_action.add_argument("--model", required=True)
    scan_action.add_argument(
        "--kind",
        choices=("all", "pages", "expressions"),
        default="all",
        help="Target textbook pages or stored expressions",
    )
    scan_action.add_argument(
        "--first-page", type=int, help="Inclusive physical PDF page (with --last-page)"
    )
    scan_action.add_argument(
        "--last-page", type=int, help="Inclusive physical PDF page (with --first-page)"
    )
    scan_action.add_argument("--max-batches", type=int)
    scan_action.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    scan_action.add_argument("--timeout", type=int, default=300)
    scan_action.add_argument("--dry-run", action="store_true")
    view_pages = actions.add_parser(
        "pages", help="Read-only saved textbook page previews, no AI"
    )
    view_pages.add_argument("--book", required=True, help="Exact imported book title")
    view_pages.add_argument(
        "--start-page", type=int, default=1, help="First physical PDF page to list"
    )
    view_pages.add_argument(
        "--limit", type=int, default=20, help="Number of page previews, 1-100"
    )
    view_pages.add_argument(
        "--contains", default="", help="Optional literal substring in page OCR"
    )
    actions.add_parser("plan", help="Inspect saved proposals").add_argument("name")
    stage_action = actions.add_parser(
        "stage", help="Stage ALL proposals for in-app review, not approval"
    )
    stage_action.add_argument("name")
    stage_action.add_argument("--confirm", action="store_true", required=True)
    approve_action = actions.add_parser(
        "apply", help="Explicitly approve proposed constructions"
    )
    approve_action.add_argument("name")
    approve_action.add_argument(
        "--approve", required=True, help="Comma-separated proposal IDs"
    )
    approve_action.add_argument("--confirm", action="store_true", required=True)
    reference = commands.add_parser(
        "reference", help="Explore the read-only OpenRussian database"
    )
    reference_commands = reference.add_subparsers(
        dest="reference_command", required=True
    )
    reference_commands.add_parser(
        "info", help="Inspect source schema and record counts"
    )
    ref_lookup = reference_commands.add_parser(
        "lookup", help="Find headword readings and translations"
    )
    ref_lookup.add_argument("lemma", help="One Russian dictionary headword")
    ref_lookup.add_argument(
        "--forms", action="store_true", help="Include inflected forms as reference data"
    )
    reference_commands.add_parser(
        "audit", help="Export stress/ё candidates for Ruslex lexemes"
    )
    review = commands.add_parser(
        "pronunciation-review", help="Independent manual stress review queue"
    )
    review_actions = review.add_subparsers(dest="review_action", required=True)
    review_actions.add_parser("plan", help="Read-only pronunciation queue counts")
    review_actions.add_parser(
        "candidates-plan", help="Read-only OpenRussian suggestions preview"
    )
    review_actions.add_parser(
        "candidates-refresh", help="Refresh cached OpenRussian suggestions"
    ).add_argument(
        "--confirm",
        action="store_true",
        required=True,
    )
    review_actions.add_parser("init", help="Install deferral schema").add_argument(
        "--confirm",
        action="store_true",
        required=True,
    )
    stress = commands.add_parser(
        "stress", help="Pronunciation migration and read-only plan"
    )
    stress_actions = stress.add_subparsers(dest="stress_action", required=True)
    stress_actions.add_parser("plan", help="Show safe candidates; no writes")
    stress_actions.add_parser(
        "diagnose", help="Explain remaining headwords; report only"
    )
    stress_actions.add_parser(
        "rehearse", help="Test migration/backfill against an isolated snapshot"
    )
    ai_run = stress_actions.add_parser(
        "ai-run", help="Resumable AI pronunciation exceptions; stages only"
    )
    ai_run.add_argument("name")
    ai_run.add_argument("--model", required=True)
    ai_run.add_argument(
        "--book", help="Only unresolved headwords attested in this imported book"
    )
    ai_run.add_argument("--verify-model")
    ai_run.add_argument("--batch-size", type=int, default=8)
    ai_run.add_argument("--max-batches", type=int)
    ai_run.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    ai_run.add_argument("--timeout", type=int, default=240)
    ai_run.add_argument("--dry-run", action="store_true")
    ai_plan = stress_actions.add_parser(
        "ai-plan", help="Review staged AI decisions; read-only"
    )
    ai_plan.add_argument("name")
    ai_review = stress_actions.add_parser(
        "ai-approval-plan",
        help="Read-only preview of a selected pronunciation approval set",
    )
    ai_review.add_argument("name")
    ai_review.add_argument(
        "--approve", required=True, help="Comma-separated IDs reviewed by the operator"
    )
    ai_apply = stress_actions.add_parser(
        "ai-apply",
        help="Apply verified choices or explicitly approved IDs, after backup",
    )
    ai_apply.add_argument("name")
    ai_apply.add_argument("--confirm", action="store_true", required=True)
    ai_apply.add_argument(
        "--approve", help="Comma-separated lexeme IDs explicitly approved by a human"
    )
    for action in ("init", "backfill"):
        step = stress_actions.add_parser(action)
        step.add_argument("--confirm", action="store_true", required=True)
    abbr = commands.add_parser("abbreviations", help="Classify lexical abbreviations")
    abbr_actions = abbr.add_subparsers(dest="abbr_action", required=True)
    abbr_actions.add_parser(
        "plan", help="Show known candidates and uncertain definitions"
    )
    abbr_actions.add_parser(
        "rehearse", help="Test the safe schema migration on a snapshot"
    )
    for action in ("init", "categorize"):
        abbr_actions.add_parser(action).add_argument(
            "--confirm", action="store_true", required=True
        )
    form_cmd = commands.add_parser("forms", help="Russian inflection paradigms")
    form_steps = form_cmd.add_subparsers(dest="forms_action", required=True)
    form_steps.add_parser("plan", help="Read-only headword form generation preview")
    form_steps.add_parser("rehearse", help="Generate on a disposable DB copy")
    for step in ("init", "backfill"):
        item = form_steps.add_parser(step)
        item.add_argument("--confirm", action="store_true", required=True)
    form_steps.add_parser(
        "stress-plan", help="Read-only OpenRussian inflected stress proposal"
    )
    form_steps.add_parser(
        "stress-rehearse", help="Test inflected stress on an isolated database copy"
    )
    for step in ("stress-init", "stress-apply"):
        item = form_steps.add_parser(step)
        item.add_argument("--confirm", action="store_true", required=True)
    audit_cmd = commands.add_parser(
        "audit", help="Read-only audit of live or staged dictionary"
    )
    audit_cmd.add_argument("--workspace", help="Optional candidate workspace name")
    audit_cmd.add_argument("--sample-size", type=int, default=150)
    create = commands.add_parser(
        "workspace", help="Create isolated baseline and candidate from live"
    )
    add_workspace(create)
    book_progress = commands.add_parser(
        "book-status", help="Summarize an OCR book workspace and what remains"
    )
    add_workspace(book_progress)
    book_progress.add_argument("--book", required=True)
    inspect_command = commands.add_parser(
        "inspect-ocr", help="Preview Mistral OCR export without importing"
    )
    inspect_command.add_argument(
        "input", type=Path, help="Source file or directory inside /ocr"
    )

    book_init = commands.add_parser(
        "book-start", help="Create workspace and import OCR in one step"
    )
    add_workspace(book_init)
    book_init.add_argument("--input", type=Path, required=True)
    book_init.add_argument("--book", required=True)
    book_init.add_argument("--edition", default="")
    book_init.add_argument(
        "--first", type=int, help="Defaults to first page detected in OCR"
    )
    book_init.add_argument(
        "--last", type=int, help="Defaults to last page detected in OCR"
    )
    book_init.add_argument("--offset", type=int, default=0)
    book_init.add_argument("--page-shift", type=int, default=0)
    retro = commands.add_parser(
        "book-retro", help="Complete a stored book without OCR reimport"
    )
    add_workspace(retro)
    retro.add_argument("--book", required=True)
    relation_triage = commands.add_parser(
        "book-relations-triage",
        help="Reassess completed relationship batches without AI calls; preview by default",
    )
    add_workspace(relation_triage)
    relation_triage.add_argument(
        "--confirm",
        action="store_true",
        help="Explicitly update only the candidate relationship report and completion",
    )
    book_run = commands.add_parser(
        "book-run", help="Resume OCR AI resolution and enrichment"
    )
    add_workspace(book_run)
    book_run.add_argument("--book", help="Defaults to title recorded at book-start")
    book_run.add_argument("--model", help="Required on first run, then remembered")
    book_run.add_argument("--verify-model")
    book_run.add_argument(
        "--expressions",
        action="store_true",
        help="Legacy compatibility; full book workflow always scans expressions",
    )
    book_run.add_argument("--max-batches", type=int)
    book_run.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Concurrent independent AI batches (1-3; default 1)",
    )
    book_run.add_argument("--dry-run", action="store_true")
    book_run.add_argument("--timeout", type=int, default=300)
    aftercare = commands.add_parser(
        "book-aftercare",
        help="Resume backup-protected book morphology, stress and review staging",
    )
    add_workspace(aftercare)
    aftercare.add_argument("--book", required=True)
    aftercare.add_argument("--confirm", action="store_true", required=True)
    saved_stress = commands.add_parser(
        "book-stress-suggestions",
        help="Preview or stage saved stress AI proposals as non-authoritative review hints",
    )
    add_workspace(saved_stress)
    saved_stress.add_argument(
        "--confirm",
        action="store_true",
        help="Stage evidence-checked suggestions after backup",
    )
    book_stress_run = commands.add_parser(
        "book-stress-run",
        help="Resume two-model headword stress/yo AI for a promoted book",
    )
    add_workspace(book_stress_run)
    book_stress_run.add_argument("--max-batches", type=int)
    book_stress_run.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    book_stress_run.add_argument("--timeout", type=int, default=240)
    book_stress_run.add_argument("--dry-run", action="store_true")
    book_stress_plan = commands.add_parser(
        "book-stress-plan",
        help="Preview safe post-book stress decisions and exceptions",
    )
    add_workspace(book_stress_plan)
    book_stress_apply = commands.add_parser(
        "book-stress-apply", help="Offline approval of unanimously verified book stress"
    )
    add_workspace(book_stress_apply)
    book_stress_apply.add_argument("--confirm", action="store_true", required=True)
    book_promote = commands.add_parser(
        "book-promote", help="One final safe book promotion"
    )
    add_workspace(book_promote)
    book_promote.add_argument("--confirm", action="store_true", required=True)

    importing = commands.add_parser(
        "import-ocr", help="Import OCR into candidate; never writes live"
    )
    add_workspace(importing)
    importing.add_argument("--input", type=Path, required=True)
    importing.add_argument("--book", required=True)
    importing.add_argument("--edition", default="")
    importing.add_argument("--first", required=True, type=int)
    importing.add_argument("--last", required=True, type=int)
    importing.add_argument("--offset", type=int, default=0)
    importing.add_argument("--page-shift", type=int, default=0)

    forms = commands.add_parser(
        "resolve", help="Classify OCR forms with the configured LLM"
    )
    add_workspace(forms)
    forms.add_argument(
        "--book", required=True, help="Exact book title; avoids touching other books"
    )
    forms.add_argument("--model", required=True)
    forms.add_argument("--batch-size", type=int, default=24)
    forms.add_argument("--max-batches", type=int)
    forms.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    forms.add_argument("--timeout", type=int, default=240)
    forms.add_argument("--retry", action="store_true")
    forms.add_argument("--dry-run", action="store_true")

    review_list = commands.add_parser(
        "review-forms", help="List pending or uncertain OCR forms in candidate"
    )
    add_workspace(review_list)
    review_list.add_argument("--book", required=True)
    review_filter = review_list.add_mutually_exclusive_group()
    review_filter.add_argument(
        "--retry", action="store_true", help="Show uncertain rather than pending forms"
    )
    review_filter.add_argument(
        "--excluded",
        action="store_true",
        help="Show excluded forms, reasons and their allowed analyses",
    )
    review_list.add_argument("--limit", type=int, default=30)
    reopen = commands.add_parser(
        "reopen-excluded",
        help="Reset this book's excluded forms to pending in candidate only",
    )
    add_workspace(reopen)
    reopen.add_argument("--book", required=True)
    reopen.add_argument("--confirm", action="store_true", required=True)

    manual = commands.add_parser(
        "decide-form", help="Manually accept/exclude a candidate OCR form"
    )
    add_workspace(manual)
    manual.add_argument("--book", required=True)
    manual.add_argument("--id", required=True, type=int)
    manual.add_argument(
        "--decision", required=True, choices=("admit", "exclude", "review")
    )
    manual.add_argument(
        "--lemma", help="Required with admit; must be a known morphological option"
    )
    manual.add_argument("--pos", help="Required with admit")

    enrich_prepare = commands.add_parser(
        "enrich-prepare", help="Snapshot candidate for resumable AI enrichment"
    )
    add_workspace(enrich_prepare)
    enrich = commands.add_parser(
        "enrich-run", help="Generate validated enrichment batches"
    )
    add_workspace(enrich)
    enrich.add_argument("--stage", choices=("lexemes", "pages"), required=True)
    enrich.add_argument("--book", help="Process only this textbook (recommended)")
    enrich.add_argument("--model", required=True)
    enrich.add_argument("--batch-size", type=int)
    enrich.add_argument("--max-batches", type=int)
    enrich.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    enrich.add_argument("--timeout", type=int, default=300)
    enrich.add_argument("--verify-model")
    enrich.add_argument("--dry-run", action="store_true")
    enrich_status = commands.add_parser(
        "enrich-report", help="Show enrichment progress"
    )
    add_workspace(enrich_status)
    enrich_status.add_argument("--book", help="Same scope as enrichment runs")
    enrich_apply = commands.add_parser(
        "enrich-apply", help="Add only missing senses and expressions to candidate"
    )
    add_workspace(enrich_apply)
    planning = commands.add_parser(
        "plan", help="Compare candidate to live; rejects existing-record changes"
    )
    add_workspace(planning)
    promotion = commands.add_parser(
        "promote", help="Backup then transactionally append new rows to live"
    )
    add_workspace(promotion)
    promotion.add_argument("--confirm", action="store_true", required=True)

    args = parser.parse_args(argv)
    stack = ExitStack()
    try:
        # Separate CLI invocations must not become competing workspace writers.
        # Read-only status/plan are still available during the run.
        book_writers = {
            "book-run", "book-promote", "book-aftercare", "book-stress-run",
            "book-stress-apply", "book-families-run", "book-families-apply",
            "book-paronyms-run", "book-paronyms-apply", "book-reconcile-new", "import-ocr", "resolve",
            "reopen-excluded", "decide-form", "enrich-prepare", "enrich-run",
            "enrich-apply", "promote",
        }
        if ((args.command in book_writers and not getattr(args, "dry_run", False))
                or (args.command in ("book-stress-suggestions", "book-relations-triage")
                    and args.confirm)):
            stack.enter_context(workspace_writer(workspace_dir(args.name)))
        if args.command == "review-ai":
            from .exception_review import run as review_run

            if not inbox_review.valid_name(args.name):
                raise ValueError("Use an audit name with at most 64 letters, digits, underscores or hyphens")
            result = review_run(
                LIVE_DB, WORK_ROOT / "audits" / "inbox-review" / args.name,
                WORK_ROOT / "status" / "ai-reviews" / f"{args.name}.json",
                name=args.name, category=args.category, model=args.model,
                limit=args.limit, after=args.after, workers=args.workers, timeout=args.timeout,
            )
        elif args.command == "workspace-upgrade":
            from .workspace_upgrade import upgrade

            result = upgrade(LIVE_DB, workspace_dir(args.name), confirmed=args.confirm)
        elif args.command == "dictionary-resolve":
            from . import dictionary_finish, dictionary_review, context_meanings
            work = WORK_ROOT / "audits" / "dictionary-review"
            if args.confirm != (args.step != "run"):
                parser.error("Only prepare and apply require --confirm")
            if args.model:
                context_meanings._model(args.model)
            root = workspace_dir(args.recovery_workspace) if args.recovery_workspace else work
            if args.step == "prepare":
                gaps = workspace_dir(args.reuse) if args.reuse else None
                result = dictionary_finish.prepare(LIVE_DB,BACKUP_ROOT,gaps,recovery_root=root)
            else:
                # Recover first, then rebuild grammatical questions against the
                # new membership snapshot on the next iteration.
                result = dictionary_finish.recover(
                    LIVE_DB, BACKUP_ROOT, root, apply=args.step=="apply",
                    model=args.model, workers=args.workers,
                )
                if result is not None:
                    result["follow_up"] = True
                elif args.step == "run":
                    result = dictionary_review.run(LIVE_DB,work,args.model,args.workers)
                else:
                    result = dictionary_finish.finish(LIVE_DB,BACKUP_ROOT,work,args.model,recovery_root=root)
        elif args.command == "dictionary-audit":
            from .dictionary_audit import run as dictionary_audit
            result = dictionary_audit(LIVE_DB, BACKUP_ROOT, confirmed=args.confirm, details=args.details, compact=args.compact)
        elif args.command == "adverb-repair":
            from .adverb_repair import run as repair_adverb
            result = repair_adverb(LIVE_DB, BACKUP_ROOT, lemma=args.lemma, confirmed=args.confirm)
        elif args.command == "ocr-audit":
            from .ocr_quality import run as audit_ocr

            result = audit_ocr(LIVE_DB, WORK_ROOT / "audits" / "ocr-quality", Path("/media"), text_only=args.text_only)
        elif args.command == "russian-cleanup":
            from .russian_cleanup import clean

            result = clean(
                LIVE_DB, BACKUP_ROOT, confirmed=args.confirm, details=args.details,
                page=args.page, quote=args.quote, ocr_root=OCR_ROOT,
            )
        elif args.command == "dictionary-baseline":
            from . import dictionary_baseline
            result = dictionary_baseline.run(
                LIVE_DB, REFERENCE_DB, WORK_ROOT / "audits" / "dictionary-baseline",
                compare_to=args.compare_to,
            )
        elif args.command == "book-gaps":
            from .book_gaps import audit
            result = audit(
                LIVE_DB, BACKUP_ROOT, before=args.before,
                meanings=workspace_dir(args.meanings) if args.meanings is not None else None,
                details=args.details,
            )
        elif args.command == "book-associate":
            from .book_attribution import associate
            result = associate(LIVE_DB, BACKUP_ROOT, confirmed=args.confirm,
                               entry_ids=args.entry_id, details=args.details)
        elif args.command == "book-reconcile":
            from .morphology_references import reconcile
            result = reconcile(
                LIVE_DB,
                BACKUP_ROOT,
                confirmed=args.confirm,
                all_books=args.all_books,
                entry_ids=args.entry_id,
                list_missing_meanings=args.list_missing_meanings,
                proofs_only=args.proofs_only,
            )
            if args.compact:
                for field in ("entries", "sample", "lexical_enrichment", "blocked_glossary_details", "match_counts", "structured_matches"):
                    result.pop(field, None)
        elif args.command == "book-reconcile-new":
            from .morphology_references import finish
            result = finish(LIVE_DB, workspace_dir(args.name), BACKUP_ROOT, associate_only=args.associate_only)
        elif args.command == "book-references":
            if args.scan:
                from .book_reference_scan import scan

                result = scan(LIVE_DB, BACKUP_ROOT, confirmed=args.confirm)
            else:
                from .book_references import recover

                result = recover(LIVE_DB, WORK_ROOT, BACKUP_ROOT, confirmed=args.confirm)
        elif args.command == "identity-cleanup":
            from . import identity_cleanup
            result = identity_cleanup.execute(
                LIVE_DB, workspace_dir(args.name), BACKUP_ROOT,
                action=args.action, selected=args.case, token=args.token,
                confirmed=args.confirm, details=args.details, restored_places=args.restored_place,
            )
        elif args.command == "identity-audit":
            from . import identity_audit
            result = identity_audit.execute(
                LIVE_DB, workspace_dir(args.name), BACKUP_ROOT,
                action=args.action, scope=args.scope, selected=args.case, model=args.model,
                labels_token=args.labels_token,
                workers=args.workers, max_items=args.max_items, details=args.details,
                confirmed=args.confirm,
            )
        elif args.command == "context-meanings":
            from . import context_meanings
            result = context_meanings.execute(
                LIVE_DB, workspace_dir(args.name) / "context-meanings", BACKUP_ROOT,
                action=args.action, model=args.model, workers=args.workers,
                max_items=args.max_items, entry_ids=args.entry_id, details=args.details,
                compact=args.compact, review_lists=args.review_lists,
                confirmed=args.confirm,
            )
        elif args.command == "book-reference-review":
            from . import book_membership
            workspace = workspace_dir(args.name)
            work = workspace / "book-membership"
            holds = set()
            for raw in args.hold:
                if not args.review_staged or args.action == "run" or args.entry_id or args.explain:
                    raise ValueError("--hold requires --review-staged plan/status/apply without --entry-id or --explain")
                entry, _, page = raw.partition(":")
                if not entry.isdecimal() or not page.isdecimal() or min(int(entry), int(page)) <= 0:
                    raise ValueError("Use --hold ENTRY_ID:PAGE_ID with positive IDs")
                holds.add((int(entry), int(page)))
            staged = args.review_staged or args.review_import
            scope = None
            if args.review_import:
                from . import book_finish, book_stress
                book = book_stress._context(LIVE_DB, workspace)["book"]
                receipt = book_finish.receipt(workspace, book_finish.REFERENCES, book)
                scope = {tuple(pair) for pair in (receipt or {}).get("review_pairs", [])}
                if args.entry_id or args.max_items is not None:
                    raise ValueError("Use --review-staged for a limited review")
                work = workspace / "import-reference-review"
                if not scope or book_finish.receipt(work, "completed.json", book):
                    print(json.dumps({"review_pairs": len(scope), "already_completed": bool(scope),
                                      "new_checks": 0, "live_mutation": "none"}))
                    return
            elif staged:
                work = workspace / "staged-reference-review"
            if args.explain and args.action not in ("plan", "status"):
                raise ValueError("--explain requires plan or status")
            if args.entry_id and (args.action == "apply" or
                                  (args.action == "run" and not (args.review_teaching_material or args.review_new_ocr or staged))):
                raise ValueError("--entry-id requires plan, status, or a teaching-material, fresh OCR or staged run")
            if args.action == "run":
                reviewer = args.model
                if reviewer is None:
                    manifest = work / "manifest.json"
                    if manifest.is_file():
                        reviewer = json.loads(manifest.read_text())["model"]
                    elif staged or args.review_new_ocr:
                        raise ValueError("Use --model PROVIDER/MODEL for the first reference review")
                    else:
                        reviewer = "openai/gpt-6.2-sol"
                result = book_membership.run(
                    LIVE_DB, work, model=reviewer, workers=args.workers, max_items=args.max_items,
                    teaching=args.review_teaching_material, fresh=args.review_new_ocr, staged=staged, scope=scope, entry_ids=args.entry_id,
                )
            elif args.action in ("plan", "status"):
                result = book_membership.plan(
                    LIVE_DB, work, holds=holds, explain=args.explain, entry_ids=args.entry_id,
                    teaching=args.review_teaching_material, fresh=args.review_new_ocr, staged=staged, scope=scope,
                )
            else:
                result = book_membership.apply(
                    LIVE_DB, work, BACKUP_ROOT, holds=holds, confirmed=args.confirm,
                    teaching=args.review_teaching_material, fresh=args.review_new_ocr, staged=staged, scope=scope,
                )
                if args.review_import and not result["remaining_pairs"]:
                    atomic_json(work / "completed.json", {"completed": True, "book": book})
            if args.review_import or args.compact:
                result.pop("positive_proposals", None)
                if "withheld_proposals" in result:
                    result["withheld_proposals"] = [
                        {k: p[k] for k in ("entry_id", "lemma", "page_id", "hold")}
                        for p in result["withheld_proposals"]
                    ]
        elif args.command == "source-media":
            from .source_media import attach

            result = attach(
                LIVE_DB,
                args.source,
                Path("/media"),
                BACKUP_ROOT,
                book=args.book,
                pdf=args.pdf,
                confirmed=args.confirm,
            )
        elif args.command == "quality":
            from . import quality

            work = workspace_dir(args.name) / "quality"
            if args.action == "origins":
                result = quality.backfill_origins(
                    LIVE_DB, WORK_ROOT, BACKUP_ROOT, confirmed=args.confirm
                )
            elif args.action == "run":
                result = quality.run(
                    LIVE_DB,
                    work,
                    kind=args.kind,
                    model=args.model,
                    book=args.book,
                    max_items=args.max_items,
                    workers=args.workers,
                )
            elif args.action == "plan":
                result = quality.plan(LIVE_DB, work)
            else:
                result = quality.apply(
                    LIVE_DB, work, BACKUP_ROOT, confirmed=args.confirm
                )
        elif args.command == "families":
            from . import families

            work = workspace_dir(args.name) / "families"
            if args.action == "run":
                result = families.run(
                    LIVE_DB,
                    work,
                    model=args.model,
                    book=args.book,
                    max_items=args.max_items,
                    only_missing=not args.include_assigned,
                    batch_size=args.batch_size,
                    workers=args.workers,
                )
            elif args.action == "apply":
                result = families.apply(
                    LIVE_DB, work, BACKUP_ROOT, confirmed=args.confirm
                )
            else:
                result = (
                    families.status(LIVE_DB, work)
                    if args.action == "status" else families.plan(LIVE_DB, work)
                )
                if args.action == "status":
                    from .job_logs import latest, log_root

                    record = latest(log_root(), "families", args.name)
                    result["running_now"] = bool(record and record["active"])
                    result["last_run_state"] = record["state"] if record else "unknown"
        elif args.command in ("book-families-run", "book-families-apply"):
            from . import families

            if args.command == "book-families-run":
                result = families.book_run(
                    LIVE_DB, workspace_dir(args.name), max_items=args.max_items, workers=args.workers
                )
            else:
                result = families.book_apply(
                    LIVE_DB,
                    workspace_dir(args.name),
                    BACKUP_ROOT,
                    confirmed=args.confirm,
                )
        elif args.command in ("book-paronyms-run", "book-paronyms-apply"):
            from . import book_paronyms

            if args.command == "book-paronyms-run":
                result = book_paronyms.run(
                    LIVE_DB, workspace_dir(args.name), max_batches=args.max_batches, workers=args.workers)
            else:
                result = book_paronyms.apply(
                    LIVE_DB, workspace_dir(args.name), BACKUP_ROOT, confirmed=args.confirm)
        elif args.command == "paronyms":
            if args.paronym_action == "init":
                result = paronyms.initialize(LIVE_DB, BACKUP_ROOT)
            elif args.paronym_action == "run":
                result = paronyms.scan(
                    LIVE_DB,
                    workspace_dir(args.name),
                    model=args.model,
                    batch_size=args.batch_size,
                    max_batches=args.max_batches,
                    timeout=args.timeout,
                    workers=args.workers,
                )
            elif args.paronym_action == "plan":
                result = paronyms.plan(LIVE_DB, workspace_dir(args.name))
            elif args.paronym_action == "stats":
                result = paronyms.stats(LIVE_DB, workspace_dir(args.name))
            elif args.paronym_action == "status":
                result = paronyms.status(
                    workspace_dir(args.name),
                    provider_state=WORK_ROOT / "state/data/ruslex-ai",
                )
                if not args.json:
                    print(paronyms.format_status(result))
                    return
            else:
                result = paronyms.stage(
                    LIVE_DB,
                    workspace_dir(args.name),
                    BACKUP_ROOT,
                    confirmed=args.confirm,
                )
        elif args.command == "constructions":
            if args.construction_action == "init":
                result = constructions_init(LIVE_DB, BACKUP_ROOT)
            elif args.construction_action == "pages":
                result = constructions_pages(
                    LIVE_DB,
                    book=args.book,
                    start_page=args.start_page,
                    limit=args.limit,
                    contains=args.contains,
                )
            elif args.construction_action == "scan":
                result = constructions_scan(
                    LIVE_DB,
                    workspace_dir(args.name),
                    book=args.book,
                    model=args.model,
                    max_batches=args.max_batches,
                    dry_run=args.dry_run,
                    timeout=args.timeout,
                    kind=args.kind,
                    first_page=args.first_page,
                    last_page=args.last_page,
                    workers=args.workers,
                )
            elif args.construction_action == "plan":
                result = constructions_plan(workspace_dir(args.name))
            elif args.construction_action == "stage":
                result = constructions_stage(
                    LIVE_DB, workspace_dir(args.name), BACKUP_ROOT, confirmed=True
                )
            elif args.construction_action == "apply":
                parts = args.approve.split(",")
                if not parts or any(
                    not x.strip().isascii() or not x.strip().isdecimal() for x in parts
                ):
                    raise ValueError(
                        "Approve comma-separated integer IDs from constructions plan"
                    )
                result = constructions_apply(
                    LIVE_DB,
                    workspace_dir(args.name),
                    BACKUP_ROOT,
                    approved=[int(x.strip()) for x in parts],
                    confirmed=True,
                )
            else:
                parser.error("Unknown constructions operation")
        elif args.command == "pronunciation-review":
            if args.review_action == "plan":
                result = review_plan(LIVE_DB)
            elif args.review_action == "init":
                result = review_init(LIVE_DB, BACKUP_ROOT)
            elif args.review_action == "candidates-plan":
                result = review_candidates_plan(LIVE_DB, REFERENCE_DB)
            elif args.review_action == "candidates-refresh":
                result = review_candidates_refresh(LIVE_DB, REFERENCE_DB, BACKUP_ROOT)
            else:
                parser.error("Unknown pronunciation review operation")
        elif args.command == "abbreviations":
            if args.abbr_action == "plan":
                result = abbreviation_plan(LIVE_DB)
            elif args.abbr_action == "rehearse":
                result = abbreviation_rehearse(LIVE_DB, WORK_ROOT)
            elif args.abbr_action == "init":
                result = abbreviation_init(LIVE_DB, BACKUP_ROOT)
            else:
                result = abbreviation_categorize(LIVE_DB, BACKUP_ROOT)
        elif args.command == "forms":
            if args.forms_action == "plan":
                result = forms_plan(LIVE_DB)
            elif args.forms_action == "rehearse":
                result = forms_rehearse(LIVE_DB, WORK_ROOT)
            elif args.forms_action == "init":
                result = forms_initialize(LIVE_DB, BACKUP_ROOT)
            elif args.forms_action == "backfill":
                result = forms_backfill(LIVE_DB, BACKUP_ROOT)
            elif args.forms_action == "stress-plan":
                result = form_stress_plan(LIVE_DB, REFERENCE_DB)
            elif args.forms_action == "stress-rehearse":
                result = form_stress_rehearse(LIVE_DB, REFERENCE_DB, WORK_ROOT)
            elif args.forms_action == "stress-init":
                result = form_stress_initialize(LIVE_DB, BACKUP_ROOT)
            elif args.forms_action == "stress-apply":
                result = form_stress_apply(LIVE_DB, REFERENCE_DB, BACKUP_ROOT)
            else:
                parser.error("Unknown forms command")
        elif args.command == "stress":
            if args.stress_action == "plan":
                result = stress_plan(LIVE_DB, REFERENCE_DB)
            elif args.stress_action == "diagnose":
                result = diagnose_stress(LIVE_DB, REFERENCE_DB, WORK_ROOT)
            elif args.stress_action == "ai-run":
                result = stress_ai_analyze(
                    LIVE_DB,
                    REFERENCE_DB,
                    WORK_ROOT,
                    name=args.name,
                    model=args.model,
                    verify_model=args.verify_model,
                    batch_size=args.batch_size,
                    max_batches=args.max_batches,
                    timeout=args.timeout,
                    dry_run=args.dry_run,
                    book=args.book,
                    workers=args.workers,
                )
            elif args.stress_action == "ai-plan":
                result = stress_ai_plan(LIVE_DB, REFERENCE_DB, WORK_ROOT, args.name)
            elif args.stress_action == "ai-approval-plan":
                result = stress_ai_approval_preview(
                    LIVE_DB,
                    REFERENCE_DB,
                    WORK_ROOT,
                    args.name,
                    parse_approval_ids(args.approve),
                )
            elif args.stress_action == "ai-apply":
                result = stress_ai_apply(
                    LIVE_DB,
                    REFERENCE_DB,
                    WORK_ROOT,
                    BACKUP_ROOT,
                    args.name,
                    approved_ids=parse_approval_ids(args.approve),
                )
            elif args.stress_action == "rehearse":
                result = stress_rehearse(LIVE_DB, REFERENCE_DB, WORK_ROOT)
            elif args.stress_action == "init":
                result = stress_initialize(LIVE_DB, BACKUP_ROOT)
            else:
                result = stress_apply(LIVE_DB, REFERENCE_DB, BACKUP_ROOT)
        elif args.command == "reference":
            with connect_reference(REFERENCE_DB) as dictionary:
                if args.reference_command == "info":
                    enabled = verify_schema(dictionary)
                    result = {
                        "reference_file": str(REFERENCE_DB),
                        "headwords": dictionary.execute(
                            "SELECT COUNT(*) FROM words"
                        ).fetchone()[0],
                        "reference_sha256": reference_fingerprint(REFERENCE_DB),
                        "available_tables": enabled,
                        "optional_record_counts": {
                            table: dictionary.execute(
                                "SELECT COUNT(*) FROM " + table
                            ).fetchone()[0]
                            for table, present in enabled.items()
                            if present
                        },
                        "source": "OpenRussian (user-provided reference dump)",
                        "data_mutation": "none",
                    }
                elif args.reference_command == "lookup":
                    matches = lookup(dictionary, args.lemma)
                    result = {
                        "query": args.lemma,
                        "matches": [
                            reference_result(word, dictionary, include_forms=args.forms)
                            for word in matches
                        ],
                        "count": len(matches),
                        "warning": "Reference readings are candidates, not verified Ruslex pronunciations.",
                    }
                elif args.reference_command == "audit":
                    with read_database(LIVE_DB) as lexicon:
                        rows = audit_entries(dictionary, lexicon)
                    result = write_report(rows, suggested_report_path(WORK_ROOT))
                    result["reference_sha256"] = reference_fingerprint(REFERENCE_DB)
                    atomic_json(Path(result["csv"]).parent / "summary.json", result)
                else:
                    parser.error("Unknown reference subcommand")
        elif args.command == "inventory":
            result = inventory(LIVE_DB)
        elif args.command == "pos-audit":
            if not 1 <= args.limit <= 1000:
                raise ValueError("--limit must be between 1 and 1000")
            result = pos_audit(LIVE_DB, book=args.book, limit=args.limit)
        elif args.command == "pos-repair":
            if args.pos_fix_action == "plan":
                result = pos_repair_plan(LIVE_DB, book=args.book, limit=args.limit)
            else:
                result = pos_repair_apply(
                    LIVE_DB, BACKUP_ROOT, book=args.book, confirmed=True
                )
        elif args.command == "sense-cleanup":
            action = args.sense_cleanup_action
            if action == "plan":
                result = sense_cleanup_plan(LIVE_DB)
            elif action == "init":
                result = sense_cleanup_init(LIVE_DB, BACKUP_ROOT)
            elif action == "recover":
                result = sense_cleanup_recover(LIVE_DB, BACKUP_ROOT, confirmed=True)
            elif action == "suggest":
                result = sense_cleanup_suggest(
                    LIVE_DB,
                    workspace_dir(args.name),
                    model=args.model,
                    limit=args.limit,
                    timeout=args.timeout,
                )
            elif action == "stage":
                result = sense_cleanup_stage(
                    LIVE_DB, BACKUP_ROOT, workspace_dir(args.name), confirmed=True
                )
        elif args.command == "participles":
            if args.participle_action == "plan":
                if not 1 <= args.limit <= 200:
                    raise ValueError("--limit must be between 1 and 200")
                result = participles_plan(LIVE_DB, book=args.book, limit=args.limit)
            elif args.participle_action == "init":
                result = participles_init(LIVE_DB, BACKUP_ROOT)
            else:
                result = participles_backfill(
                    LIVE_DB, BACKUP_ROOT, book=args.book, confirmed=True
                )
        elif args.command == "audit":
            if not 0 <= args.sample_size <= 1000:
                raise ValueError("--sample-size must be between 0 and 1000")
            source = LIVE_DB
            output_root = WORK_ROOT / "audits"
            if args.workspace:
                staging = workspace_dir(args.workspace)
                _, source = workspace_paths(staging)
                output_root = staging / "audits"
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
            directory = output_root / stamp
            with closing(connect_read_only(source)) as db:
                result = make_audit(db, directory, args.sample_size, seed=20261122)
            result = {"report": str(directory / "audit_summary.md"), **result}
        elif args.command == "book-start":
            from .book_pipeline import start

            source = args.input.resolve()
            if not source.is_relative_to(OCR_ROOT):
                raise ValueError("OCR input must be under /ocr")
            result = start(
                LIVE_DB,
                workspace_dir(args.name),
                source,
                book=args.book,
                edition=args.edition,
                first=args.first,
                last=args.last,
                offset=args.offset,
                page_shift=args.page_shift,
            )
        elif args.command == "book-retro":
            from .book_pipeline import retrospective

            result = retrospective(LIVE_DB, workspace_dir(args.name), book=args.book)
        elif args.command == "book-relations-triage":
            from .book_relation_triage import (
                preview as relation_preview,
                apply as relation_apply,
            )

            result = (
                relation_apply(workspace_dir(args.name), REFERENCE_DB, confirmed=True)
                if args.confirm
                else relation_preview(workspace_dir(args.name), REFERENCE_DB)
            )
        elif args.command == "book-stress-suggestions":
            from .book_stress_suggestions import (
                preview as suggestions_preview,
                stage as suggestions_stage,
            )

            result = (
                suggestions_stage(
                    LIVE_DB,
                    REFERENCE_DB,
                    workspace_dir(args.name),
                    BACKUP_ROOT,
                    confirmed=True,
                )
                if args.confirm
                else suggestions_preview(
                    LIVE_DB, REFERENCE_DB, workspace_dir(args.name)
                )
            )
        elif args.command == "book-stress-run":
            from .book_stress import run as post_book_stress

            result = post_book_stress(
                LIVE_DB,
                REFERENCE_DB,
                workspace_dir(args.name),
                max_batches=args.max_batches,
                timeout=args.timeout,
                dry_run=args.dry_run,
                workers=args.workers,
            )
        elif args.command == "book-stress-plan":
            from .book_stress import plan as post_book_stress_plan

            result = post_book_stress_plan(
                LIVE_DB, REFERENCE_DB, workspace_dir(args.name)
            )
        elif args.command == "book-stress-apply":
            from .book_stress import apply as post_book_stress_apply

            result = post_book_stress_apply(
                LIVE_DB,
                REFERENCE_DB,
                workspace_dir(args.name),
                BACKUP_ROOT,
                confirmed=args.confirm,
            )
        elif args.command == "book-aftercare":
            from .book_aftercare import run as book_aftercare

            result = book_aftercare(
                LIVE_DB,
                workspace_dir(args.name),
                BACKUP_ROOT,
                REFERENCE_DB,
                book=args.book,
                confirmed=args.confirm,
            )
        elif args.command == "book-promote":
            from .book_pipeline import finalize

            result = finalize(
                LIVE_DB,
                workspace_dir(args.name),
                BACKUP_ROOT,
                confirmed=args.confirm,
                complete=True,
            )
        elif args.command == "inspect-ocr":
            source = args.input.resolve()
            if not source.is_relative_to(OCR_ROOT):
                raise ValueError("OCR input must be under /ocr, mounted read-only")
            result = inspect(source)
        else:
            workspace = workspace_dir(args.name)
            if args.command == "workspace":
                result = create_workspace(LIVE_DB, workspace)
            else:
                _, candidate = workspace_paths(workspace)
                if args.command == "book-run":
                    from .book_pipeline import advance

                    result = advance(
                        LIVE_DB,
                        workspace,
                        book=args.book,
                        model=args.model,
                        verify_model=args.verify_model,
                        expressions=True,
                        complete=True,
                        max_batches=args.max_batches,
                        timeout=args.timeout,
                        dry_run=args.dry_run,
                        workers=args.workers,
                    )
                elif args.command == "book-status":
                    result = book_status(workspace, args.book)
                elif args.command == "import-ocr":
                    source = args.input.resolve()
                    if not source.is_relative_to(OCR_ROOT):
                        raise ValueError("OCR input must be under /ocr")
                    with write_database(candidate) as db:
                        result = import_book(
                            db,
                            title=args.book.strip(),
                            edition=args.edition.strip(),
                            source=source,
                            first=args.first,
                            last=args.last,
                            offset=args.offset,
                            page_shift=args.page_shift,
                        )
                elif args.command == "resolve":
                    with write_database(candidate) as db:
                        result = resolve(
                            db,
                            workspace=workspace,
                            book=args.book,
                            model=args.model,
                            batch_size=args.batch_size,
                            max_batches=args.max_batches,
                            timeout=args.timeout,
                            retry=args.retry,
                            dry_run=args.dry_run,
                            workers=args.workers,
                        )
                elif args.command == "review-forms":
                    if not 1 <= args.limit <= 100:
                        raise ValueError("--limit must be 1-100")
                    with read_database(candidate) as db:
                        result = {
                            "forms": review_batch(
                                db,
                                args.book,
                                args.limit,
                                retry=args.retry,
                                excluded=args.excluded,
                            )
                        }
                elif args.command == "reopen-excluded":
                    with write_database(candidate) as db:
                        result = reopen_excluded(db, args.book, confirmed=True)
                elif args.command == "decide-form":
                    with write_database(candidate) as db:
                        matches = review_batch(
                            db, args.book, 100000, retry=False
                        ) + review_batch(db, args.book, 100000, retry=True)
                        matching = [item for item in matches if item["id"] == args.id]
                        if not matching:
                            raise ValueError(
                                "Form ID not in this book's pending/review queue"
                            )
                        entries = (
                            [{"lemma": args.lemma, "pos": args.pos}]
                            if args.decision == "admit"
                            else []
                        )
                        if args.decision == "admit" and (
                            not args.lemma or not args.pos
                        ):
                            raise ValueError("Admit requires --lemma and --pos")
                        result = apply_decisions(
                            db,
                            matching,
                            {
                                "results": [
                                    {
                                        "id": args.id,
                                        "decision": args.decision,
                                        "confidence": "high",
                                        "entries": entries,
                                        "reason": "Manually reviewed on VPS",
                                    }
                                ]
                            },
                            "manual",
                        )
                elif args.command == "enrich-prepare":
                    result = prepare(candidate, workspace / "enrichment")
                elif args.command == "enrich-run":
                    result = run(
                        workspace / "enrichment",
                        stage=args.stage,
                        model=args.model,
                        executable="opencode",
                        batch_size=args.batch_size
                        or (4 if args.stage == "lexemes" else 2),
                        max_batches=args.max_batches,
                        timeout=args.timeout,
                        dry_run=args.dry_run,
                        verify_model=args.verify_model,
                        book=args.book,
                        workers=args.workers,
                    )
                elif args.command == "enrich-report":
                    result = report(workspace / "enrichment", book=args.book)
                elif args.command == "enrich-apply":
                    result = apply_enrichment(workspace)
                elif args.command == "plan":
                    result = plan(LIVE_DB, workspace)
                elif args.command == "promote":
                    result = promote(
                        LIVE_DB, workspace, BACKUP_ROOT, confirmed=args.confirm
                    )
                else:
                    parser.error("Unknown command")
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except KeyboardInterrupt:
        parser.exit(
            130,
            "Stopped. Saved batches are retained; rerun the same command to resume.\n",
        )
    except (ValueError, RuntimeError, FileNotFoundError, FileExistsError) as exc:
        parser.exit(1, f"ERROR: {exc}\n")
    finally:
        stack.close()


if __name__ == "__main__":
    from .job_logs import run_logged

    raise SystemExit(run_logged(main))
