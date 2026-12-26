# Core repair release

One coordinated application/worker/database upgrade, followed by resumable corpus audits. No production database or paid AI provider was used while developing this change.

## What changes

- Hidden dictionary entries and constructions become actual deletions with private, guarded Undo. Deleted URLs and identities remain reserved; imports cannot silently recreate them. Normal searches, links, selectors, statistics and direct routes exclude them for every role.
- A versioned SQLite migration normalizes INFN/VERB and PRON/NPRO aliases, preserves meanings and notes, redirects merged entry URLs, and removes exact duplicate symmetric relationship mappings. It checks integrity, foreign keys and idempotence.
- Paronyms replace synonyms only in the same meaning scope. Generic relationship decisions gain full source snapshots, reviewer attribution and guarded Undo. Aspect partners appear once with their separate meaning mappings. Relationships, including paronyms, have a regular catalogue.
- Meaning, example and pattern provenance is separate from human review. Known AI content is labelled; exact saved-batch matches can backfill provenance. Unknown legacy origin stays Unverified. New construction records/examples also retain AI origin.
- A casual review stream offers Reviewed, Skip, Edit and Undo without a mandatory backlog target. Draft notes/edits and review/search navigation are remembered within the browser session and account. Ordinary modified clicks retain native new-tab behavior.
- Example audits reuse existing sentences, associate examples with same-meaning patterns, flag doubtful material and generate only missing coverage. Generated sentences pass a second AI check and keep their AI label. Existing human examples and notes are preserved. Editing a pattern/example invalidates its old coverage hash.
- Evidence audits check actual page context and meanings. Only high-confidence supported excerpts are published; removed links remain recoverable. New book evidence is held privately until this check. It remains lexeme-level evidence, not a token annotation system. Counts describe pages/excerpts rather than resolved token frequency.
- Evidence links carry the surface and supporting context into the Markdown reader for safe highlighting and scrolling. Optional source attachments serve available diagrams/PDFs through the same protected reader permission.
- Processing observers get a read-only status page with bounded progress logs, heartbeat, quota waits and retry time. Worker state, credentials and Docker access are never mounted into the web app. Full CLI logs survive container removal.

## Deploy on the VPS

Run from the existing Ruslex checkout. Until this PR is merged, use its branch; after merge, use the normal main-branch update. Do not discard local changes to make a pull succeed.

```bash
git switch feat/book-end-to-end-auto-triage
git pull --ff-only
./process.sh jobs
```

Finish or stop active processing containers before the schema upgrade. Checkpointed batches survive a stop. `deploy` refuses a pending core schema migration while processing containers are running. Keep the deployment window free of other manual database writers/promoters.

```bash
./manage.sh build
./manage.sh repair --rehearse
./manage.sh test
./process.sh build
./process.sh repair-state
./manage.sh deploy
./manage.sh health
./manage.sh check
```

Rehearsal and smoke testing operate on disposable database copies. Deploy stops web writes, backs up both databases, applies the core lexicon repair and Django permission migration, then recreates and health-checks only Ruslex web. It leaves shared Caddy alone. The extra `repair-state` creates/repairs the new status directory even if this machine already has the old state-ready marker.

In Django admin, explicitly grant **Processing observer** to accounts that should see the Processing page. **Query user** remains a separate explicit grant. Editor, Reviewer and staff status alone do not confer database-query or processing access.

## Independent book occurrences (core version 10)

The schema upgrade installs the private source table and updates the shared
occurrence view. It leaves the corpus and completed reviews in place. After
the deployment checks above, run the offline backfill once.

```bash
./process.sh book-associate --confirm
./process.sh book-gaps
```

Use [the association guide](BOOK_PROCESSING.md#associate-words-and-expressions-before-reviewing-meanings)
for a preview or a scoped run. New book finishes include the pass. Historic
finish receipts stay closed.

## Reference and name review (core version 9)

The coordinated deployment archives only positive checks produced by
`deterministic:shared-expression-v1` in `_rx_retired_expression_checks`.
It preserves their witnesses, original source history, approved examples,
independent checks and all processing workspaces. The same upgrade adds
private usage labels and clear decisions. After deployment, follow
[Name review](BOOK_PROCESSING.md#review-how-names-are-used) and run the
full reference scan. Use the original staged audit name to reuse results.

## Paronym explanations (core schema version 2)

Saved paronyms now have a public **Difference in usage**, separate from private relationship notes. Approving an audit keeps its AI explanation with the pair; **Edit mode → Edit** on either word page lets an editor change or clear the displayed text. The original AI explanation remains available, and Undo refuses to discard later edits. The Relationships catalogue also displays the contrast.

The ordinary backed-up deployment above applies this small additive upgrade. Pause active AI processing before deployment, then resume its exact existing command/name/model afterwards. Saved AI results do not need to be regenerated for this change. Already-approved explanations are recovered from saved audit records only when the pair and both meaning scopes match. Private notes are never copied into the public explanation. Existing core version 1 provenance, review snapshots and recovery history are preserved; its earlier cleanup is not repeated.

An unfinished book workspace created under core version 1 can use `./process.sh workspace-upgrade BOOK_WORKSPACE` and then the same command with `--confirm` before continuing. This keeps paid output and already-validated evidence, and refuses reuse if the live baseline changed.

Check an already-approved pair, edit its difference in usage from one word page, then open the other word and the Relationships catalogue. Both should show the edit; **Original AI explanation** should still contain the saved AI text. Check that an account without editor permission has no editing controls.

## Word families (core schema version 3)

The same backed-up deployment adds explicit families, editable membership, prefix branches and a family review queue. Earlier cleanup and paronym backfill are not repeated when core version 2 is already installed. [Word families](WORD_FAMILIES.md) documents discovery, status/logs, review, Undo and the manual acceptance checks.

`maintain` now also discovers families after evidence/examples/provenance. `book-finish` runs a book-scoped family audit after promotion and stress, using the book's saved model. It applies clear AI agreements and stages uncertain cases. Book status keeps this stage unfinished until application succeeds. A second pass with the same AI is a consistency check, not independent reference verification.

## Book references (core schema version 5)

The backed-up additive migration preserves earlier cleanup, saved processing
and private provenance, but no longer exposes unconfirmed import or derived
references as actual book occurrences. Follow
[Recover book references](BOOK_PROCESSING.md#recover-book-references-without-restoring-rejected-evidence)
after deployment. The first recovery pass reuses historical decisions without
AI calls; a distinct resumable review checks only unresolved eligible
word/book pairs. Keep completed workspaces and checkpoints. Unchanged
v3/v4 quality-completion receipts are still valid.

## Audit existing evidence and example coverage

After deployment, this foreground command performs guarded deterministic POS repair, evidence, examples, reliable provenance backfill, then word-family discovery, with a backup before each data-application phase:

```bash
./process.sh maintain core_cleanup_v1 --model openai/gpt-6.1-sol
```

Run it in a persistent terminal such as an existing tmux session if it should continue after SSH disconnects. Rerun the exact same command/name/model after interruption. Completed unchanged units are reused; changes in source/meaning invalidate only affected units. Provider quota recovery waits and retries; malformed output is retried with bounds, and evidence batches split when necessary. Terminal failures leave saved work and logs available.

If an evidence item still fails the excerpt check after retries, the audit
logs its key, saves the unresolved result, and continues. Existing evidence
for that item stays in place. For a new book, the proposal stays in the private
audit files. Check the `unresolved_excerpt` count with
`./process.sh quality plan AUDIT_NAME-evidence` for a maintenance run.

To inspect before applying, or try a small sample instead:

```bash
./process.sh quality run evidence_trial_v1 --kind evidence --max-items 5 --model openai/gpt-6.1-sol
./process.sh quality plan evidence_trial_v1
./process.sh quality apply evidence_trial_v1 --confirm
```

`quality apply` applies completed, current proposals, including a deliberately partial trial. It does not imply a whole-corpus audit is finished. `maintain` rejects `--max-items` to avoid confusing a partial trial with complete maintenance. A new model or scope needs a new audit name. POS repair leaves ambiguous/dependent cases blocked and reports them; it does not guess a merge. New book audits check newly added meanings, preserving append-only promotion; existing dictionary material is handled by this maintenance command.

Check activity and persistent logs from another terminal:

```bash
./process.sh jobs
./process.sh logs
./process.sh logs core_cleanup_v1-evidence --follow
./process.sh logs core_cleanup_v1-examples --follow
```

The observer page shows new runs after the updated worker is installed. A stale heartbeat means stopped or unreachable, not proof of a running process. Successful partial runs show Paused. Completed AI analysis is distinct from staging proposals or saving approved relationships. The current paronym audit still uses its original commands/name:

```bash
./process.sh paronyms status paronyms_all_v1
./process.sh paronyms stats paronyms_all_v1
./process.sh paronyms run paronyms_all_v1 --model openai/gpt-6.1-sol
./process.sh paronyms logs paronyms_all_v1 --follow
```

## Preserve unfinished book work

Already-promoted books do not need candidate rebasing; continue their existing aftercare. An unpromoted pre-upgrade workspace must pass a separate rehearsal before reuse:

```bash
./process.sh workspace-upgrade BOOK_WORKSPACE
./process.sh workspace-upgrade BOOK_WORKSPACE --confirm
./process.sh book-run BOOK_WORKSPACE
./process.sh plan BOOK_WORKSPACE
```

Replace `BOOK_WORKSPACE` with the actual existing name. The upgrade retains original baseline/candidate/manifest under `before-core-upgrade`, preserves IDs and saved AI files, updates the baseline checksum, and moves new old-style evidence into contextual validation. `book-run` completes the new evidence/example checks before publication.

Automatic reuse is refused if live data changed since the baseline or lexical aliases need remapping. This is a safety boundary, not a reason to force promotion. Keep the original workspace and its paid output for deliberate reconciliation. The command never overwrites current human edits or guesses ID translations. No universal rebase of arbitrary historical workspaces is claimed.

## Reader images and original PDF

New book finalization attempts attachment when the original OCR source is available. Existing books can be attached explicitly using their exact stored title and source files already under the host OCR directory:

```bash
./process.sh source-media --book 'BOOK TITLE' --source /ocr/BOOK.zip
./process.sh source-media --book 'BOOK TITLE' --source /ocr/BOOK.zip --confirm
```

Add `--pdf /ocr/ORIGINAL.pdf` for a separately available original PDF. Preview reports missing/ambiguous assets. Only exact matching page text is attached; duplicate page text is not guessed. ZIP/directory companion PNG/JPEG/WebP images are supported. Files are bounded to 50 MB each; SVG and arbitrary active files are excluded. Missing originals and unmatched export formats remain unavailable rather than fabricated. The original PDF opens at the physical page in a separate tab for comparison.

## What to check

Use a temporary entry for mutation checks. Perform the permission checks with genuinely separate accounts or signed-out sessions.

| Check | Expected result |
| --- | --- |
| Search with book/range/tag filters, open a word, return and reload | Filters/page and useful position persist |
| Ctrl/Cmd-click and middle-click word, aspect and source links | Native new tabs work |
| Type a note, save another part of the entry, navigate away/back | Unsaved draft remains; Save/Discard is explicit |
| Open a verb with several mappings to one aspect partner | One partner heading; each distinct meaning mapping retained; participles remain collapsible |
| Open the Relationships catalogue and select paronym | Saved active paronym relations appear without SQL access |
| Approve a meaning-scoped paronym on a disposable/test pair | Only that scoped synonym is replaced; unrelated scopes remain; Undo preserves later edits |
| Inspect possessive её and common-noun том after maintenance | Unsuitable homograph/name evidence is gone; supported excerpts remain |
| Follow an excerpt into its full textbook page | Correct form/context highlighted and scrolled into view, or an honest missing-match message |
| Inspect an entry with several patterns | Covered patterns point to same-meaning examples; missing coverage is explicit; AI content is labelled |
| Review, skip and Undo casual proofreading | No mandatory target; AI origin survives review |
| Open an expression/constituent with linked constructions | Reciprocal stable construction links appear; fixed phrases and productive schemas stay separate |
| Delete a temporary entry/construction | Gone from search, direct routes, relations and active statistics; Undo restores stable IDs |
| Attempt to recreate the deleted identity before Undo | Rejected, including canonical legacy POS aliases |
| Signed-out/ordinary/Editor account opens query/status/reader APIs directly | Denied without each required permission; query-only does not permit editing |
| Query console schema or indirect view attempts to read `_rx_*` | Private recovery/suppression metadata is denied |
| Start a bounded audit, stop it, inspect status/logs and resume | Saved units retained, no duplicate examples, stale heartbeat never claims running forever |
| Open an attached diagram/PDF as reviewer and anonymously | Reviewer sees the actual source; anonymous GET/HEAD denied |
| Add an accent to a test abbreviation display | Canonical initialism capitalization remains correct |

## Failure and rollback

Core schema upgrades cannot be rolled back safely by changing the image alone. If the first core deployment fails, the launcher keeps web stopped rather than starting incompatible old code. Keep workers stopped, inspect the error, and prefer fixing/redeploying this version. If restoring is necessary, restore the **paired lexicon/admin backup printed during this stopped-web deployment**, then run the matching older code/image. See `./manage.sh restore --from BACKUP_DIRECTORY --confirm` and `docs/DEPLOYMENT.md`; verify no active writers or unresolved SQLite WAL sidecars first. Do not manually copy a live SQLite file.

Quality applications and attachment operations also print their own backup paths. For an individual deleted record/evidence link, use guarded in-app Undo first; it refuses conflicts rather than overwriting later work.

## Validation boundaries

Automated checks cover disposable legacy/current databases, migration/idempotence/recovery, scoped paronyms, API permissions and stale decisions, worker isolation/resumption, source attachment paths, frontend compilation and rendering helpers. Paid model output, the real corpus, and VPS Docker deployment must be verified there. A local browser connection was unavailable during the implementation; the visual/interaction checks above remain part of deployment acceptance.

Validation on 11 December 2026: 266 Python tests run (5 optional-environment tests skipped), full synthetic Django API smoke passed, 74 frontend tests passed, Svelte check reported 0 errors/warnings, production frontend build passed, and both shell launchers passed syntax checks.

## Morphological book references (core schema version 6)

The version 5 upgrade path adds a review queue, last-scan no-hit labels and
an updated membership view. An editor can resolve an uncertain check using
a validated passage. Rejected checks still veto publication. The migration
does not run a scan, repeat core cleanup, reset old decisions or invalidate
version 5 quality receipts. Follow the coordinated release steps above.
[Preview the morphological search](BOOK_PROCESSING.md#reconcile-book-references-by-russian-inflection)
before staging any historical review.

## Names and lexical decisions (core schema version 7)

Use the coordinated upgrade above. Finish pending promotions and check
`./process.sh jobs` first. Starting from v6 this adds the optional
`lexeme_names` table and a version receipt. Deployment itself makes no name
decisions and starts no AI. For a frozen unpromoted workspace use the
documented workspace upgrade checks. Keep the original snapshots.

Search defaults to vocabulary including geographical names. Use **Filters →
Names and vocabulary** to include everything or isolate places, people or
organization-only labels. The API accepts `identity=vocabulary`, `geography`,
`person`, `organization`, `aside` or `all`. Direct links and entry IDs survive.
An edited headword invalidates a stale label. Adding a meaning, note, confirmed
occurrence or kept decision brings a set-aside entry back into vocabulary.
Place capitalization is for display. The stored lookup key stays unchanged.

See [the identity audit](BOOK_PROCESSING.md#lexical-identity-and-rejection-audit)
for reviewing older admissions and checking manual rejections.

## Reversible lexical grouping (core schema version 8)

Use the coordinated deployment and checks above. Finish active promotions first.
The upgrade adds lexical_links and an index. It does not rerun the original
cleanup, backfill labels, reopen completed books or modify saved AI checkpoints.
An unpromoted old workspace still needs the normal workspace-upgrade preview
and confirmation after a schema change. Never replace its baseline by hand.

After deployment follow [Reuse saved identity and meaning reviews](BOOK_PROCESSING.md#reuse-saved-identity-and-meaning-reviews-core-version-8).
Preview before restoring any individual rejection. Confirm the grouped filter,
direct links and Vocabulary follow-up queue. Verify book coverage again after
applying changes. Do not use a fresh AI run as a migration step.
