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

## Review in one terminal session

For relationships, families and paronyms, run this from an interactive terminal
to authorize a paid review of unanswered tasks using two workers.

```sh
./process.sh intelligent-review batch --ask openai/gpt-6.3-astra
```

Omit `--ask openai/gpt-6.3-astra` for an offline run. Either way the command
starts a separate plan, reuses matching votes and answers, and leaves older
plans intact. It scans all pending and deferred items in these queues. Manual
selections and exclusions from an older plan apply only to that plan.

The summary groups rehearsed approvals by change and gives examples. In
addition to ordinary ready approvals, the batch can close verified duplicate
placements while preserving the existing note. It can include a new family
membership with a direct parent when all valid earlier votes approve and the
additional review gives high-confidence approval. The same model may have
provided both opinions. Changed evidence, failed rehearsals, unresolved
conflicts, rejections, group closures, corrections and reversals stay out.

Type `details` to list every selected proposal and reason. Enter leaves the
plan available under the printed run ID. Only typing the exact displayed
`APPLY N` saves the reviewed selection. The writer checks the revision and
live evidence again and backs up the dictionary. A fresh offline count follows
automatically. Redirected input, redirected output and `--json` always stop
before application. For individual adjustments use the saved run with the
commands below.

## Start with existing votes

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
multiple IDs. Rejects, edited explanations, narrower scopes, existing link
reversals, parent additions and group closures require individual selection.
Certain protected decisions, such as replacing an existing synonym, remain
outside the bulk workflow. Leaving them pending does not block other items.

## Rehearse existing family placements

```sh
./process.sh intelligent-review duplicates "$RUN" --revision "$REV"
```

This replaces the selection with family proposals marked for preservation
in the saved plan, including ones blocked in an earlier rehearsal. It excludes
the ordinary ready batch. The command makes no model calls or live changes.
It checks the existing placement and any required direct parent link. A new
matching membership can account for a snapshot difference only when all
other checked evidence is unchanged. If later confirmed, the decision closes
the review item and keeps existing memberships, notes and links intact.

The ready count reflects a separate rehearsal of the default batch. The
rehearsed count refers to the current selection. Check any previous and
current block reasons, inspect the selected rows, then use the new revision
for further commands.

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

