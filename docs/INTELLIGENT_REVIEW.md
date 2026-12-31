# CLI review and book import

Use the existing non-root RusLex deployment account with Docker Compose access
and the same UID as `PUID` in `.env`. Work from `/srv/apps/ruslex`. Run
`./process.sh build` after checking out this version. The processing image
contains the review code and uses Django as a local library. The website,
admin database, user service and browser can all stay offline.

Each command runs in the foreground. Use tmux if it needs to survive an SSH
disconnect. The command prints a run ID before lengthy work. Keep that ID to
continue. Only one modifying workflow may run at a time. Status and history
remain available in another terminal.

## Compare learner meanings before a larger run

New vocabulary, expression and missing-meaning prompts ask for distinct Russian
concepts, with translation alternatives, grammar and contextual uses kept together.
Figurative, technical and stress contrasts still matter. Existing import checkpoints
and review decisions stay valid. No external dictionary is downloaded.

Start with `./process.sh senses pilot`. The default is two workers and
`openai/gpt-6.3-astra`. Open **Review inbox → Sense comparison** as an editor.
Compare up to 24 entries, including simple, complex, technical and linked words
where available. This screen only reads reports. Select **Held for review** to
inspect uncertain or protected cases. No need to decide every row. Follow a word
link for the source entry. The sample is deliberately varied and cannot estimate
how often a change is needed across the whole dictionary.

The terminal prints the revision after each run. Use at least the first 12
characters. The following operations are separate decisions.

1. Only after reviewing the sample, use `./process.sh senses full --approve PILOT_REVISION`
   to prepare the full comparison with the same model. This can make thousands
   of calls. Refresh the website to inspect the result.
2. Only if satisfied, run `./process.sh senses publish --confirm FULL_REVISION`.
   This switches on a reversible reading view. The editor still edits the
   originals. An entry changed after comparison blocks publication. Regenerate
   the full plan if needed.
3. To return to the original view use `./process.sh senses disable --confirm ACTIVE_REVISION`
   with the revision printed at publication. This also stops import refreshes.

Only high-confidence groupings and clarifications that pass a separate check
by the same model can appear in the reading view. Kept and follow-up entries,
curated definitions, conflicting readings or tags, and merges touching a
sense-specific link are protected. Splits, missing meanings, saved recovery
suggestions and disagreements are preview-only. This workflow never writes
to the dictionary, resolves review queues or modifies an earlier decision.
An edited entry automatically falls back to its original cards.

Repeat an interrupted command with the same arguments. Completed answers in
`/work/audits/learner` are keyed by model, instructions and entry evidence.
The worker also checks saved review-check proposals against current evidence
for words without active meanings. They appear as unconfirmed suggestions.
Previous relationship and family decisions remain in their own audits.
After publication, book-finish also prepares a new comparison. Unchanged
answers are reused. If interrupted, use `./process.sh senses refresh`.
A changed review policy requires a new pilot before continuing.
Publication always requires the new revision. Disabling the view leaves
the import guidance, reports and cached answers intact.

## Check existing decisions

**Review inbox → Relationships** includes both book and dictionary proposals.
Use the type filter for paronyms, synonyms, antonyms, aspect pairs, derivations
or related words. Word families keep their own queue. Previously decided
lists both sources. R and P identify book and dictionary records with
independent IDs, histories, notes and undo checks. Exact duplicates share one
card. A deferral takes priority and an existing decision suppresses a duplicate
card. Different meaning pairs stay distinct. Source tables and old audits are
retained, so raw table counts may exceed the number of cards.

An unspecified meaning means that the proposal lacks a selection. A missing
meaning means the word has no usable active gloss. For a synonym, antonym or
paronym, fill in missing selections before approving. If the evidence changed,
select both meanings against the current evidence. Check the synonym
replacements shown for the selected meanings. A concurrent edit invalidates
the preview. Defer anything you cannot confirm.

**Review inbox → Review checks** is an editor-only, read-only report.
It lists missing meanings across visible entries, duplicate and conflicting
scopes, invalid links, and decisions that may disagree with the current
dictionary. Some legitimate later edits also trigger warnings. Expand a
finding and use **Inspect decision** to open its history. Use Undo only after
checking the evidence. For links without a review record, use the word page.
New imports record coverage in `book_meaning_gaps.json` before promotion and
again during aftercare. This includes older entries encountered in the book.

A server-side count needs no model or live writes.

```sh
./process.sh review-check
```

For a targeted paid review run the following in an interactive server terminal.

```sh
./process.sh review-check --ask openai/gpt-6.3-astra
```

1. The worker previews missing meanings supported by exact textbook excerpts.
   This includes kept entries with no sense history. Protected entries, deleted
   or inactive meanings and meaning-dependent reference decisions remain for
   inspection. Type `SAVE MEANINGS` only if you accept all displayed additions.
   Enter or noninteractive input skips them. The offline promoter verifies
   the exact preview and backs up before adding senses. It adds no book links.
2. An independent check covers individual relationship and family approvals
   and rejections, questionable live links and selected cases with incomplete
   meaning scope. It withholds the old verdict and private review notes.
   It reuses matching checks by evidence, model and prompt. Structural checks
   cover all visible decisions and the live graph, including automatic links.
   **AI flags** shows high-confidence disagreements and suggestions, never
   automatic reversals. A flag is advisory and disappears if its evidence
   changes. This feature does not evaluate unrelated queues such as OCR.
3. The normal second pass reuses compatible saved audits and checkpoints,
   requests outstanding eligible tasks and leaves its preview under
   **AI second pass**. Inspect it before confirming. No relationship or family
   changes are saved by this command. Run the same command to resume.

## Finish a saved batch on the site

Prepare the batch in the server terminal. To leave the results for an editor
without a terminal prompt, run this from the deployed checkout.

```sh
./process.sh intelligent-review batch --inbox
```

This uses saved answers only. For a deliberate model recheck, add
`--ask PROVIDER/MODEL`. Leave out `--inbox` to keep the terminal confirmation.
Both paths use the same selection and count, including every item in a group.
Build the processing image and deploy the website from the same commit when
upgrading so that both use the same review rules.

Open **Review inbox → AI second pass** as an editor. **Inspect decisions**
lets you search the batch. Filters only change the view. **Batch details**
shows the run ID, model, date and breakdown. **Apply** opens a confirmation
for the whole batch. Saving rechecks the selection and live evidence under
the CLI locks, creates a verified backup and records the signed-in editor.
The website cannot prepare a replacement batch or run a model.

The page follows the latest accessible backlog run, including a run still
in progress or stopped by an error. A newer batch invalidates a confirmation
from an old tab. Reload to check the current result. If evidence changed,
prepare a fresh batch from the terminal. If a save was interrupted, check
the run and dictionary before retrying. A completed batch shows its receipt
and the current manual queues, including deferred items. The backup name is
under **Batch details**. Older private site previews stay private to their
creator. Individual audits and source corrections are under **Advanced
review tools**.

## Clear a manual backlog from saved results

Wait for any running worker to finish. If an earlier batch is waiting for
confirmation, press Enter to keep its plan without applying it. Run this in a
terminal for pending and deferred family, relationship and paronym proposals.

```sh
./process.sh intelligent-review batch
```

This is offline. It reads the existing audit reports, matching Astra answers
and completed individual checkpoints from interrupted work. No audit name,
run ID, file transfer or additional model pass is needed. To use saved
follow-up answers from a different model, add `--model PROVIDER/MODEL`.

Each run builds a new plan against today's dictionary. Earlier plans and
reviewer edits remain on disk. An exclusion in an older plan applies only
to that plan. The summary counts original votes and additional answers
separately because they can cover the same item.

The batch rehearses high-confidence approvals and rejections, including
direct parents and matching family groups. A rejection closes the proposal
and leaves the dictionary entry intact. Identical placements are processed
together while preserving the separate review records. Existing memberships
and their notes are retained. A missing parent, family prefix correction,
paronym explanation or narrower scope needs support for that specific change.
Opposing decisions, unresolved uncertainty, reversals of existing links,
synonym replacement and failed checks stay in the manual queue.

The terminal lists counts and examples. Type `details` to see each selected
change. Press Enter to stop or type the displayed `APPLY N` to confirm the
whole selection. N counts review items, including every member of a group.
A typo leaves the confirmation prompt open. The writer rechecks the revision
and live evidence under lock, verifies a backup, then saves the selection in
one transaction. A fresh offline count follows.
Redirecting input or output or using `--json` disables confirmation.

## Recheck the manual queue with another model

When a better model becomes available, replace PROVIDER/MODEL with its ID.
This is the optional paid path.

```sh
./process.sh intelligent-review batch --ask PROVIDER/MODEL
```

The worker only receives actionable requests. A matching earlier audit by
the chosen model counts as a review even when it abstained. A valid saved
answer takes precedence over making another call for the same task. Changed
material needs fresh assessment. A different model can evaluate outstanding
proposals from older models. Items approved or rejected in the meantime are
outside the queue. This command uses the same rehearsal and confirmation as
the offline batch. It does not start a recurring job.

## Inspect a plan or use the basic preview

```sh
./process.sh intelligent-review
./process.sh intelligent-review list
```

The default scans pending and deferred relationships, families and paronyms
without a model call. For all eight queues, including vocabulary, meanings,
stress, OCR and constructions, use `./process.sh intelligent-review --all-queues`.
It reads the original AI reports, checks evidence, groups duplicates, identifies
conflicting placements, detects cycles and rehearses the ready selection on a
disposable copy. The live database is mounted read-only during review.

Set `RUN` to the printed ID and `REV` to the first 12 or more characters of
the revision shown by status. A revision identifies a specific reviewed plan.

```sh
./process.sh intelligent-review status "$RUN"
./process.sh intelligent-review show "$RUN" --tier selected | less
./process.sh intelligent-review show "$RUN" --tier human --queue families
./process.sh intelligent-review show "$RUN" --tier uncertain --limit 20
./process.sh intelligent-review show "$RUN" --search писать
./process.sh intelligent-review show "$RUN" --key families:42
./process.sh intelligent-review show "$RUN" --json > review.json
```

A star marks a selected proposal. Use `--key` for its evidence, source pages,
prior votes, dependencies and any grouped decisions. Group closures can cover
multiple IDs. The basic preview uses a smaller default selection than
`batch`. It is useful for inspecting individual exceptions. A separate
rehearsal keeps the ready count stable when selecting a subset.

## Change the selection or request another opinion

For example, to rehearse just two selectable rows, substitute keys from your report.

```sh
./process.sh intelligent-review select "$RUN" --revision "$REV" \
  --base none --include families:42 --include paronyms:11
```

The default base is the current selection. Use `--base ready` to start from
the ready tier. Repeat `--exclude` to remove individual keys. For rows with
manual choices in the report, use `--approve` or `--reject`. These choices
only change the rehearsal. For larger selections, `--file edits.json` accepts
a JSON object like `{"exclude":["families:42"],"approve":["paronyms:11"]}`.
Inspect the new selection and revision before applying.

To request optional paid work, run one of the following commands. The first
creates a separate run with the previous queue scope. The second starts a
new run with model assistance.

```sh
./process.sh intelligent-review ask "$RUN" --model openai/gpt-6.3-astra --workers 2
./process.sh intelligent-review run --ask openai/gpt-6.3-astra --workers 2
```

The chosen provider can receive dictionary and textbook excerpts, prior AI
reasons and available OpenRussian readings for unresolved proposals. Matching
responses are reused. A saved family decision can survive new peers only when
an earlier matching snapshot proves that existing evidence and prior peers
remain unchanged. Changed proposals and conflicting votes require reassessment.
Model errors and uncertain decisions stay visible. No model is called by
`show`, `status`, `select`, `rebuild` or `apply`.

## Confirm only after inspection

Replace the example count with the exact value printed by the latest review.

```sh
./process.sh intelligent-review apply "$RUN" --revision "$REV" --confirm 'APPLY 12'
```

The offline writer rechecks the entire plan against the locked database.
A verified backup in `$DATA_ROOT/lexicon/review-backups` precedes the
transaction. Changes to evidence invalidate application. Source corrections
are separate. Inspect their matching page IDs, excerpts and revisions first.

```sh
./process.sh intelligent-review corrections
./process.sh intelligent-review correct rename:123 --revision "$REV" --page 456 --confirm 'исправление'
```

For a spelling or alias correction, type the proposed new spelling. For a
contrast use `contrast:ID` and `--confirm 'CORRECT ID'` without a page.

## Import a book

Supply a Mistral OCR ZIP, JSON or Markdown file on the host, up to 256 MiB.
Use an absolute path. Import processing uses the specified paid model.
Optionally set `--verify-model` to a different provider/model, `--first` and
`--last` for the PDF page range, `--shift` for OCR to PDF numbering and
`--offset` for printed numbering. Configure the provider as described in
[Book automation](BOOK_AUTOMATION.md).

```sh
./process.sh book-import /path/to/book.zip --title 'Book 3' \
  --model openai/gpt-6.2-sol --workers 2
```

The worker stages the book in an isolated workspace. The offline rehearsal
tests append-only promotion on a copy. Use the new run ID and inspect the
page samples, proposed additions and OCR exceptions. Once reviewed, use the
printed revision and exact title.

```sh
./process.sh intelligent-review show "$RUN"
./process.sh intelligent-review promote "$RUN" --revision "$REV" --confirm 'IMPORT Book 3'
```

Here `promote` authorizes dictionary import and book aftercare. It leaves
public reading access unchanged. The reviewed source, candidate and baseline
must still match. Aftercare includes AI work and validated additions for
stress, families, paronyms and references. Reference model steps depend on
`RUSLEX_REFERENCE_MODEL`. A fresh inbox rehearsal follows across the selected
queues, including older pending work. Only an explicit `--ask` on book import
authorizes additional inbox AI calls. The resulting inbox plan requires its
own review and `apply` confirmation.

## Recovery

- Use `./process.sh intelligent-review resume "$RUN"` after an interrupted
  preparation or model call. Successful answers are checkpointed. Check that
  no earlier processing container is still working before resuming.
- Use `./process.sh intelligent-review rebuild "$RUN"` to refresh evidence
  offline and reset the selection. Inspect the dictionary and backup first
  if interrupted during a write.
- Promotion and aftercare are separate resumable stages. The book may already
  exist after a failure. Inspect status and repeat the explicit `promote`
  confirmation for the same run when ready. Avoid starting a duplicate import.
- Private plans and previous rehearsals live under `$DATA_ROOT/admin/intelligent`.
  Keep original votes in `processing/status/ai-reviews`, worker outputs in
  `processing/status/intelligent`, checkpoints in `processing/intelligent-cache`
  and book workspaces in `processing/import_<run-id>` under the data root.
  Monitor space as described in [Operations](OPERATIONS.md).

