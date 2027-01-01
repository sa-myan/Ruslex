# Ruslex textbook workflow (draft PR #13)

For CLI imports and reviewed promotion, see [Intelligent review](INTELLIGENT_REVIEW.md).
The commands below remain available for diagnostics and individual stages.
New books use reviewed OCR readings and spelling safeguards automatically.
For existing entries and optional model advice see
[OCR cleanup](WORD_FORMS.md#clean-existing-ocr-derived-entries).

PR #13 is stacked on PR #11. **Do not merge or deploy either until synthetic and VPS tests pass and the user approves the release.** No existing curated database rows are replaced by AI.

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

For [visual proofreading](WORD_FORMS.md#proofread-pages-against-private-pdfs),
run `./process.sh proofread` before comparing senses. For a new import,
pairing `book.zip` with `book.proof.pdf` opts into paid Astra image checks
and automatic use of accepted readings before extraction. Leave out the
companion to keep the ordinary import workflow.

After [book-based C publication](INTELLIGENT_REVIEW.md#book-based-dictionary-with-independent-c-meanings),
both book-finish paths automatically prepare a staged refresh for the new
evidence. Previously confirmed learner senses stay in order. Check the
report and publish its revision separately.

## Guided import

From tmux on the server, run the following after the first corpus publication.

```sh
./process.sh book-import /path/to/book.zip --title 'Book Three' --model openai/gpt-6.3-astra --workers 1 --guided
```

The [guided workflow](INTELLIGENT_REVIEW.md#import-a-book) pauses for
book approval and again for publication of the refreshed reading cards.
It uses the configured reference model or the supplied book model.
The existing page extractor discovers expressions during preparation.
[Expression completion](INTELLIGENT_REVIEW.md#automatic-expression-completion)
checks verified card phrases for missed entries and occurrences during
the refresh. It leaves uncertain phrases separate from held word meanings.

## Processing a NEW book

Supply a Mistral OCR ZIP, JSON, per-page directory, or page-marked Markdown under `/srv/data/ruslex/ocr/`. Use an identifier unique to this import and a distinct book title for each edition.

```sh
./process.sh book-start book3 --input /ocr/book3.zip --book 'Book Three'
./process.sh book-run book3 --model 'provider/primary-model' --max-batches 1
./process.sh book-run book3
./process.sh book-status book3 --book 'Book Three'
./process.sh plan book3
```

On the first run, you can add `--verify-model 'provider/independent-model'` for
independent checks. Later runs reuse the saved model settings. The
`--max-batches 1` trial is optional and checks provider access before a full run.

OpenCode is unchanged. If you have set up the optional
[Antigravity provider](OPERATIONS.md#optional-google-antigravity-provider),
the new workspace can use one model from each provider, for example:

```sh
./process.sh book-run book3 --model openai/gpt-6.2-sol \
  --verify-model antigravity/gemini-4-hydrogen-medium --max-batches 1
```

Or use Antigravity as the primary model and OpenCode as the verifier.
Verify the exact Gemini model slug with `./process.sh antigravity models`.
Verification only occurs at the existing independent-check stages; selecting
a second provider does not duplicate every AI call. Keep both saved model IDs
unchanged when continuing a workspace.

`book-run` resumes OCR classification, word and sense enrichment, expression
extraction, relationship and construction discovery, and vocabulary
auto-review. It also checks textbook excerpts and fills example gaps for new
senses when the core schema is installed. Every full `book-run` includes
expression scanning.

For page numbering, OCR formats, and individual recovery commands, see the
[book processing reference](BOOK_PROCESSING.md). Follow terminal progress or
check persistent logs with `./process.sh logs book3 --task book-run --follow`.

### Optional parallel AI requests

The default remains sequential for backwards compatibility. To perform up to
three independent AI requests concurrently in **one** coordinator:

```sh
./process.sh book-run book3 --workers 3
```

The worker count applies to OCR classification, word/meaning enrichment,
expression extraction, evidence and example quality checks, relationships and
constructions. On a 2 GB VPS, start with two if resource usage is unknown.
Workers do not change the audit manifest or identity of saved results, so the
same workspace can be resumed with another worker count. OCR validation retries
an invalid batch twice, then splits it into smaller independent batches. Only
validated decisions are committed in original batch order; rejected responses
are kept under `form_reviews/rejected`. A persistent singleton failure stops
safely and leaves that form pending, rather than inventing a decision.

The same worker limit is available for finalization:

```sh
./process.sh book-finish book3 --confirm --workers 3
```

This forwards the limit to stress/ё, families and dedicated paronyms. Individual
audit analysis commands also accept `--workers 1|2|3`; promotion, reference
checks and SQLite application remain serialized. Independent file-only audits
each own disjoint atomic checkpoint paths. A proposal and its required critic
or verifier remain a single task; no nested worker pools are created. Book
jobs share three model-request slots. Explicitly larger server-mode learner
rebuilds can use up to twelve shared slots. See [worker benchmarking](OPERATIONS.md#compare-ai-runners-on-the-vps).
Provider cooldown waits do not consume slots. Do not run competing mutation commands for
the same workspace, or apply unrelated live data while a book is being
prepared. The workspace writer lock refuses overlapping book commands.

Do not change the checkout or rebuild images while a processing command is
actively running. Existing containers do not gain new code mid-run. To use
a new version, first let the current invocation finish or stop it cleanly,
then rebuild and resume with the same workspace. Parallel requests can
still hit shared provider quotas; timing is not guaranteed to scale linearly.

**Before changing live data**, examine the `plan` output and backup requirements. Once accepted:

```sh
./process.sh book-finish book3 --confirm
./process.sh book-status book3 --book 'Book Three'
```

To review unresolved references during finish, choose any available full
provider/model ID supported by `book-run`. For example, after reviewing the
plan, use this **instead of** the offline reference option above.

```sh
./process.sh models
./process.sh book-finish book3 --confirm --model openai/gpt-6.2-sol --workers 3
```

Here `--model` (also `--reference-model`) selects only the reference and
dictionary reviewer for this invocation. It takes precedence over
`RUSLEX_REFERENCE_MODEL` in the shell, then the project's `.env`. Leave both
unset to choose per invocation. With no selection, reference processing uses
offline checks only. The main import, stress, family and paronym stages keep
their saved model settings.

To switch reviewers after an interruption, repeat the command with the
same workspace and a different `--model`. Completed steps stay complete.
The worker reuses validated checks for unchanged evidence, including
abstentions, and records the original reviewer on each decision. A switch
alone does not request a second opinion or invalidate older checkpoints.

On core schema version 3 or later, `book-finish` runs these steps in order.
The optional `--workers 3` affects only its AI analysis stages.

1. Promote the book with a backup, preserve its recorded page associations independently of curated evidence, generate inflections and link attested
   participles. Stage relationship and construction proposals for review.
   The offline [lexical association pass](BOOK_PROCESSING.md#associate-words-and-expressions-before-reviewing-meanings)
   runs immediately after promotion and aftercare. It checks the new book
   against eligible entries and new entries against older books. It saves
   one page per newly established pair and its own completion receipt.
2. Analyze unresolved headword stress and ё for words attested in the book.
   Stage saved unresolved stress suggestions in the pronunciation editor
   (no additional AI calls), then apply eligible source-backed readings and
   fill supported stress on inflected forms.
3. Discover [word families](WORD_FAMILIES.md#future-books) using the saved book
   model and the existing dictionary. Save clear assignments and queue doubtful
   proposals for review.
4. Run dedicated paronym discovery for newly promoted word entries only,
   using all stored words (including older books) as possible targets.
   The finish stage combines explained book nominations with the dedicated
   scan in the paronym inbox. It normalizes word order together with sense
   order and keeps the most specific validated proposals first. A narrower
   mapping already stored or under review blocks a broader repeat. Different
   senses and partial mappings on opposite sides remain separate. Existing
   decisions and paid checkpoints are retained. Synonym removal still needs
   approval in the paronym review.
5. For newly created workspaces, run the offline
   [morphological reference search](BOOK_PROCESSING.md#reconcile-book-references-by-russian-inflection)
   across the new book for all eligible entries and across older books for
   newly promoted entries, including expressions. Preserve existing citations
   and check exact glossary rows. Require independent proof for expressions. Stage unresolved passages in **Review inbox → Book
   references**. The offline scan has its own receipt. Previously finished
   workspaces keep their original requirements.
6. If a reference model was selected, after lexical association the
   worker checks possible names and titles with hits in the new book against
   existing contexts. The promoter applies guarded usage labels separately.
   The final scan reuses newly reviewed place passages before building the
   unresolved reference queue.
   This extra pass uses the same model and worker limit. A completed offline
   reference receipt prevents reopening name checks on a finished book.
   For unresolved membership the worker checks up to two pages per
   eligible entry and book from this import, stopping at a confirmed witness.
   The offline promoter rechecks the queue and applies saved decisions.
   Uncertainty stays in the inbox. Resume an interrupted pass with the same
   workspace. Existing finish receipts without a review scope
   cannot trigger a new paid review.
7. With the same optional reference model, finish checks for
   [remaining first links](BOOK_PROCESSING.md#resolve-first-links-in-the-remaining-filter-results)
   after the staged review. Only recorded gaps scoped to the current
   import that still lack every book link qualify. The worker reuses
   existing decisions and groups eligible passages by entry. The promoter
   validates the results, saves links and exclusive labels separately,
   queues unresolved passage decisions under **Book references** and
   records completion. Older receipts without this scope skip the pass.
8. The [dictionary cleanup](BOOK_PROCESSING.md#finish-dictionary-cleanup-on-the-server)
   scans all current entries and applies verified repairs with backups.
   The optional reference model also reviews unresolved grammatical
   conflicts and duplicate candidates across the dictionary. This check
   uses its own shared checkpoints and can include older books. It does
   not repeat OCR or reopen completed import stages. The detailed report
   is stored under `processing/audits/dictionary-review/latest.json`.
9. If cleanup removes the last citation for an entry, the same command
   searches for independent evidence before finishing. It skips the removed
   pages and those already supporting another reading of the same lemma.
   Only newly unlinked entries enter this pass. The search uses the same
   workspace and model, then the dictionary is checked again. Inconclusive
   entries remain visible in **Not from a book**.

New and unfinished book workspaces use versioned finish requirements.
A book with no new word entries completes paronyms with zero AI calls.
The audit lives under `BOOK_WORKSPACE/book_paronym_audit`, not in a previous
whole-dictionary audit; each validated source checkpoint is retained.
The existing historical finished books are not enrolled or re-audited
automatically. A pre-upgrade interrupted book with already applied stress
readings may be unable to revalidate old unresolved votes: the raw votes
are kept, and status explicitly reports `legacy_not_recorded` rather than
replaying AI or staging stale evidence.

If interrupted, rerun the same `book-finish` command after investigating the
error. It reuses the saved checkpoints.

The AI cannot publish unreferenced guesses, unsupported POS conversions, or meaning-distinct stress variants without reviewer intervention. A verifier must be a **different model ID**. If no verifier was configured, supported stress AI proposals still require manual decisions.

## Completing an ALREADY IMPORTED book without OCR duplication

For the prior technical textbook:

```sh
./process.sh book-retro book2_completion --book technical_book2
./process.sh book-run book2_completion --model 'provider/primary-model' --max-batches 1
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

New imports stage these suggestions automatically during `book-finish`. For a historically completed single-model workspace, the commands below remain available. When `book-finish` has completed with no independent verifier, the saved stress results are still **advisory**. They must not become dictionary pronunciations merely because Sol labeled them high confidence. To see the existing decisions and attach them to the website's ordinary pronunciation editor, without another model call:

```sh
./process.sh book-stress-suggestions book2_completion_1
# Review the counts; then explicitly stage only the suggestions:
./process.sh book-stress-suggestions book2_completion_1 --confirm
```

The first command is read-only with respect to the live dictionary. The second uses the network-disabled, backup-backed promoter and creates a separate `pronunciation_ai_suggestions` table with book provenance, model, action, reading, confidence and rationale. Only currently unresolved, non-hidden headwords attested in that book are staged. Repeated staging is idempotent and does not overwrite reviewer decisions. **No pronunciation record is created by staging.** The website's `Stress and ё` review UI displays the Sol suggestion with an unverified warning; a human must select and save a reading. Existing OpenRussian source alternatives stay separate.

All completed AI batches are retained. This command may follow a completed
`book-finish`, including a run where zero stress readings were automatically
applied. For new finishes its receipt avoids trying to revalidate evidence
changed by the application of verified readings.

The incremental paronym stage can also be resumed individually if necessary:

```sh
./process.sh book-paronyms-run book3
./process.sh book-paronyms-apply book3 --confirm
```

Normally just rerun `book-finish book3 --confirm`; no separate invocation
or whole-dictionary paronym scan is required. `book-status` reports advisory
stress staging, paronym progress and completed application.

## The review inbox

Sign in and open **Review inbox**. [Review and editing](REVIEW.md) describes
the permissions for each queue. Editors can review pending vocabulary, OCR forms,
pronunciation, meanings, relationships, constructions, and word families.
Turn on **Edit mode** to admit an OCR reading or correct a missing
canonical headword with the original textbook evidence visible. New
constructions require explicit approval. The dedicated [paronym audit](PARONYMS.md)
runs separately.

The review-only role can review vocabulary and constructions; only editors can modify pronunciation, OCR identities, relationship edges, and meanings. Uncertain cases can remain pending: this does not block import of otherwise verified data. The review inbox is not an assertion that every unresolved word is an error.

## What a complete run means

A book is automatically processed only when `book-status` shows:

- `all_extraction_scans_complete: true`
- `aftercare_complete: true`
- `headword_ai_complete: true`
- `all_automatic_stages_complete: true`

On core schema version 3 or later, also check `stages.word_families: complete`. This
indicates that the family stage finished and applied its results. Unresolved
OCR forms, readings without source support, meaning conflicts, relationship
and construction proposals, and uncertain family assignments can still
require review.

## Operations and safety

- Never run both AI workers and the deployment build concurrently on the 2 GB VPS.
- Always run `./manage.sh backup` and `./manage.sh test` before a production web release.
- Rebuilding/testing the branch does not apply the database schema. The web UI may show an uninitialized review category until the matching backup-protected aftercare step finishes.
- GitHub CI tests and synthetic database tests do not replace a real OCR/AI test on the VPS.
- Do not merge PR #13 directly into `main` while its base is PR #11. Merge PR #11 first, then rebase/retarget #13 and verify its checks again.

### Processing providers and growth

The existing one-command workflow and saved model settings remain unchanged.
Optional quota-only failover is documented in [Operations](OPERATIONS.md#optional-quota-only-dual-provider-processing).
Keep the original requested model when resuming. An explicitly independent
verifier remains independent. Completed stages are never repeated merely to
switch providers.

Preparation reuses indexed word senses, attestation adjudications, and
paronym target lookups. Family candidate retrieval still considers the
existing dictionary but caches spelling trigrams and loads word/sense rows in
bulk. New books remain scoped to their eligible data; shared reference and
candidate lookups can still grow with the dictionary. These improvements do
not change what the model sees, validation thresholds, or persisted input
fingerprints. AI latency and provider limits remain the dominant cost of large
uncompleted scans.

### Resuming after a source-media permission error

The promoter saves `promotion.json` before attaching OCR images. If the run
fails writing `/media/.stage-…`, the dictionary promotion may already have
committed. Resume the same workspace with `book-finish`; it reuses the saved
promotion and continues with the attachments and aftercare.

The updated launcher provisions the source-media directory owner and mode
before promotion with a network-isolated setup container. The one-shot
`./process.sh repair-media` command performs the same repair by itself. It
only adjusts the mounted directory, leaving all existing files and database
rows intact.

### Review open items with a newer model

After finalization, an optional independent AI pass can assess open and
deferred inbox items. Use a new audit name for a new model or slice:

```sh
./process.sh review-ai run dvr2_families_second --category families \
  --model PROVIDER/MODEL --limit 30 --workers 3
```

Replace `PROVIDER/MODEL` with the model ID you want to use. Supported categories
are `lexemes`, `ocr`, `pronunciations`, `meanings`, `relationships`, `constructions`,
`paronyms`, and `families`. The pass reads the current live inbox for that
category across books. `--limit` accepts up to 200 items. Use the reported
`last_id` with `--after` and a new audit name to continue a larger queue. To
resume an interrupted pass, use the original audit name and options. It
keeps its own checkpoints and never changes a book's model settings or
replays its extraction. Keep saved audit names private and load completed
results in **Review inbox → AI second pass → Advanced review tools** as an Editor.

Eligible high-confidence recommendations can be selected and applied
together. The application uses the normal review checks and refuses
decisions if the evidence or review status has changed. Abstentions and
lower-confidence recommendations remain for human review. Pronunciation
choices, meaning merges and removals, new family creation, and paronym
proposals involving existing synonym links remain individual decisions.

#### Combine saved relationship, paronym and family audits

1. As an Editor, open **Review inbox → AI second pass → Advanced review tools → Combine audits**.
   Pick individual reports or use the group button for names ending in
   `_relationships_NN`, `_paronyms_NN` and `_families_NN` with a common
   prefix. Check the report names and counts before continuing. A single
   audit in these queues uses the same checks. The combined limit is 32
   reports and 2,000 decisions.
2. **Run preflight** copies the current lexicon to a private temporary
   directory, verifies evidence fingerprints and rehearses the normal review
   operations there. The copy is discarded. This never calls a model or
   updates the saved reports, checkpoints or live review queues. Nothing
   starts selected.
3. Compare the original proposals with the second opinions. A changed record
   is labeled as current and held. Filter by queue, recommendation or status.
   **Eligible but blocked** isolates previously eligible items held by the
   current checks. Examples include duplicates, competing approvals, circular
   derivations and inconsistent family prefixes. A rejection closes the
   proposal without repairing it.
4. **Download review JSON** exports all decisions across all filters and any
   selection rehearsal or application report, excluding confirmation tickets.
   Treat the download as private editorial data. Stop here for review.
5. After review, select only the ready decisions you want. **Select all**
   covers all pages matching the active filters. Changing filters keeps the
   existing selection. **Review selection** runs another disposable rehearsal
   with just those items. Check the totals across all filters. Each preflight
   or selection ticket is tied to the editor and reports and expires in one hour.
6. Only a separate typed confirmation and **Back up and apply** can save a
   combined selection. The server rechecks the evidence under a write lock,
   verifies a backup and commits the ready selection in one transaction.
   A failed check or write cancels the whole transaction. The receipt lists
   applied and skipped decisions and the pending or deferred totals across
   the affected queues. If the connection drops during a save, run a fresh
   preflight to check what was recorded.

#### Review shortcuts and source checks

- **Consolidated families** groups matching approvals for the same word,
  family, branch, prefix and parent. Check the displayed note and alternatives.
  The first nonempty note in item ID order takes precedence. A single selection
  covers the displayed group and each decision counts toward the confirmation.
  The saved proposals remain available. Undo the lead decision to restore all
  prior review states.
- **Existing memberships** compares placement, direct parent and usage note.
  A fully covered proposal can close without rewriting the member. Differences
  and missing links stay visible for review.
- **Derivation cycles** shows the return path, with a stored link ID or proposed
  decision for each step. Check those arrows before editing a relationship.
  **Overlapping paronyms** shows the more specific sense IDs.
- **Download standalone approvals** saves the selected independent approvals
  as a private JSON list. **Load approval list** replaces the current selection
  locally. Only ready approvals with the same audit, item ID and vote fingerprint
  are selected. Rejections, groups, redundant placements, changed and blocked
  decisions are skipped. Inspect the skipped list and run **Review selection**.
  A file cannot authorize a save.
- **AI second pass → Advanced review tools → Source corrections** reads the linked textbook pages for
  flagged spelling candidates. **Download source checks** exports excerpts
  and page IDs without authorization tickets. Check the original page and
  intended meaning before confirming a spelling. An existing destination
  gets a spelling link. A rename keeps the entry ID and must preserve the
  same book occurrences. Check the official country name separately from
  the ordinary adjective. The reversed play/lose explanation has a separate
  correction that also approves the pair and preserves the original AI text.
  Each correction needs its own typed confirmation and verified backup.
  Re-run preflight after any live edit.

The web service reads version 1 reports under
`DATA_ROOT/processing/status/ai-reviews/` through a read-only mount.
The original audit manifests and decision checkpoints remain in
`DATA_ROOT/processing/audits/inbox-review/` outside the web container.
