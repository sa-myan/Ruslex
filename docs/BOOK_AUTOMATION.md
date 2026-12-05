# Ruslex textbook workflow (draft PR #13)

This document is the canonical workflow for the new book automation. PR #13 is stacked on PR #11. **Do not merge or deploy either until synthetic and VPS tests pass and the user approves the release.** No existing curated database rows are replaced by AI.

## First: test the branch without changing the running website

On your VPS:

```sh
cd /srv/apps/ruslex
git status --short
git fetch origin
git switch --detach origin/feat/book-end-to-end-auto-triage
./manage.sh doctor
./manage.sh build
./manage.sh test
./process.sh build
./process.sh doctor
```

This intentionally does **not** run `./manage.sh deploy`. `./manage.sh test` operates on isolated database copies. `./process.sh build` builds the separate on-demand processor. The live app and original database remain on their previous release.

If you have uncommitted local changes, preserve them first; do not run `git switch` until `git status --short` is clean.

## Processing a NEW book

Supply a Mistral OCR ZIP, JSON, per-page directory, or page-marked Markdown under `/srv/data/ruslex/ocr/`. Use an identifier unique to this import and a distinct book title for each edition.

```sh
./process.sh book-start book3 --input /ocr/book3.zip --book 'Book Three'
./process.sh book-run book3 --model 'provider/primary-model' --verify-model 'provider/independent-model' --max-batches 1
./process.sh book-run book3
./process.sh book-status book3 --book 'Book Three'
./process.sh plan book3
```

`book-run` resumes all unfinished OCR classification, word/sense enrichment, page expression extraction, book-wide relationship analysis, construction extraction, and conservative vocabulary auto-review.

### Optional parallel AI requests

The default remains sequential for backwards compatibility. To perform up to three independent OpenCode model requests concurrently in **one** coordinator, use:

```sh
./process.sh book-run book3 --workers 2
# or, if API request/token limits and VPS memory permit:
./process.sh book-run book3 --workers 3
```

This works when resuming an existing workspace; `--workers` is not part of its immutable model/edition settings. OCR classification responses are applied serially to the candidate SQLite database. Enrichment, relationship, and construction batches use saved per-batch files, and successfully finished batches are reused on the next invocation. Neither two `book-run` commands on the **same** workspace nor two independent operators writing that workspace at once are supported. Do not change branch/image while a processing command is actively running. A running invocation cannot be sped up in place: a later run uses the rebuilt processor image. Parallel requests may hit API rate/token limits and do not necessarily reduce cost; use 2 first, increasing to 3 only after testing. To verify performance, compare the logged start/saved batch times rather than assuming linear speedup. A first small batch is optional but recommended to validate model access. Completed batches are reused; do not change model or verifier for an existing active workspace.

**Before changing live data**, examine the `plan` output and backup requirements. Once accepted:

```sh
./process.sh book-finish book3 --confirm
./process.sh book-status book3 --book 'Book Three'
```

`book-finish` wraps three explicit phases: network-disabled guarded book promotion and aftercare; networked AI analysis of unresolved book-attested stress/ё; and network-disabled application of independently agreed, source-backed readings plus safe inflected-form stress. The work is restartable. If interrupted, rerun exactly the same `book-finish` command after investigating the error. Do not delete its checkpoint files.

The AI cannot publish unreferenced guesses, unsupported POS conversions, or meaning-distinct stress variants without reviewer intervention. A verifier must be a **different model ID**. If no verifier was configured, supported stress AI proposals still require manual decisions.

## Completing an ALREADY IMPORTED book without OCR duplication

For the prior technical textbook:

```sh
./process.sh book-retro book2_completion --book technical_book2
./process.sh book-run book2_completion --model 'provider/primary-model' --verify-model 'provider/independent-model' --max-batches 1
./process.sh book-run book2_completion
./process.sh book-status book2_completion --book technical_book2
./process.sh plan book2_completion
# ONLY when promotion and live changes are approved:
./process.sh book-finish book2_completion --confirm
./process.sh book-status book2_completion --book technical_book2
```

This reuses saved pages and existing entries. If the original live dictionary changes during staging, promotion intentionally refuses; do not bypass baseline validation.

## Reduce relationship review clutter without new AI calls

For a completed, **unpromoted** textbook, first preview conservative relationship triage:

```sh
./process.sh book-relations-triage book2_completion_1
```

This is read-only and uses saved batch JSON. It reports how many suggestions will remain for review, how many are deferred for optional future inspection, and how many aspect pairs match reciprocal OpenRussian declarations and the stored verb aspects. The default policy defers vague `related` links, unverified derivations, low-confidence links, and synonym/antonym proposals that do not identify *both* senses. Nothing is silently discarded: deferred entries remain in the report and original batches.

After reviewing the counts and deciding to use the policy:

```sh
./process.sh book-relations-triage book2_completion_1 --confirm
./process.sh book-status book2_completion_1 --book technical_book2
./process.sh plan book2_completion_1
```

This confirmed operation runs in the network-disabled rehearsal container, saves copies of the original review report, book completion JSON, and candidate database in `relationship_triage_original/`, and updates **only** the candidate dictionary and its workspace reports. It does not promote to the live database or use OpenAI. Do not rerun `book-run` after a completed relationship triage; proceed to inspect the new promotion plan. The confirmed triage is deliberately one-shot and requires inspection if re-invoked.

**Important:** An automatic aspect pair is accepted only if both verbs have compatible opposite aspects and OpenRussian independently lists the pairing reciprocally. For a single-model import, the reference evidence is the independent check. Other semantic relations remain subject to human review.

## Reuse completed single-model stress AI suggestions in the review editor

When `book-finish` has completed with no independent verifier, the saved stress results are still **advisory**. They must not become dictionary pronunciations merely because Sol labeled them high confidence. To see the existing decisions and attach them to the website's ordinary pronunciation editor, without another model call:

```sh
./process.sh book-stress-suggestions book2_completion_1
# Review the counts; then explicitly stage only the suggestions:
./process.sh book-stress-suggestions book2_completion_1 --confirm
```

The first command is read-only with respect to the live dictionary. The second uses the network-disabled, backup-backed promoter and creates a separate `pronunciation_ai_suggestions` table with book provenance, model, action, reading, confidence and rationale. Only currently unresolved, non-hidden headwords attested in that book are staged. Repeated staging is idempotent and does not overwrite reviewer decisions. **No pronunciation record is created by staging.** The website's `Stress and ё` review UI displays the Sol suggestion with an unverified warning; a human must select and save a reading. Existing OpenRussian source alternatives stay separate.

All completed AI batches are retained. This command may follow a completed `book-finish`, including a run where zero stress readings were automatically applied. The UI change requires a tested website release before it becomes visible to reviewers.

## The review inbox

After the UI release is deployed, sign in with **Editor** permission and enable `Edit & review mode`. Use **Review inbox** for pending vocabulary, OCR forms, pronunciation, meanings, relationships, and constructions. Editors can select a supplied OCR morphological reading or explicitly correct an absent canonical headword, with original textbook evidence visible. Any newly admitted lexeme remains unreviewed rather than being auto-published as fully vetted.

The review-only role can review vocabulary and constructions; only editors can modify pronunciation, OCR identities, relationship edges, and meanings. Uncertain cases can remain pending: this does not block import of otherwise verified data. The review inbox is not an assertion that every unresolved word is an error.

## What a complete run means

A book is automatically processed only when `book-status` shows:

- `all_extraction_scans_complete: true`
- `aftercare_complete: true`
- `headword_ai_complete: true`
- `all_automatic_stages_complete: true`

These flags refer to processing stages, **not to zero human exceptions**. Residual OCR ambiguity, unsourced pronunciations, meaning conflicts, relationships and construction judgments still require reviewer decisions. The system abstains instead of guessing. `book-status` does not promise that every possible linguistic relationship has been discovered.

## Operations and safety

- Never run both AI workers and the deployment build concurrently on the 2 GB VPS.
- Always run `./manage.sh backup` and `./manage.sh test` before a production web release.
- Rebuilding/testing the branch does not apply the database schema. The web UI may show an uninitialized review category until the matching backup-protected aftercare step finishes.
- GitHub CI tests and synthetic database tests do not replace a real OCR/AI test on the VPS.
- Do not merge PR #13 directly into `main` while its base is PR #11. Merge PR #11 first, then rebase/retarget #13 and verify its checks again.
- The older `docs/BOOK_PROCESSING.md` documents manual and diagnostic commands; for this draft automated workflow use **this file**.
