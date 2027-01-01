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

For [visual proofreading](WORD_FORMS.md#proofread-pages-against-private-pdfs),
run `./process.sh proofread` before comparing senses. For a new import,
pairing `book.zip` with `book.proof.pdf` opts into paid Astra image checks
and automatic use of accepted readings before extraction. Leave out the
companion to keep the ordinary import workflow.

## Book-based dictionary with independent C meanings

The recommended pilot runs in tmux on the server after rebuilding the worker
and deploying the matching website.

```sh
./process.sh senses corpus --workers 1
```

This preview selects up to 48 entries, including simple, technical and
multi-meaning words where available. In **Review inbox → Sense comparison**,
A shows the original data for reference. C is generated from the headword,
part of speech, entry type and linked textbook passages. There is no B step.
A separate check verifies the additions before the pilot compares C to A.
The comparison is for understanding changes. Even an A vote cannot replace
a verified C entry. Entries without a confirmed meaning stay held.

Each matched page and surface contributes text windows, including distant
uses on the same page. Overlapping contexts may share a window. This mode
removes the 12-passage sample limit. Coverage depends on existing word
references and literal surface matches. It cannot discover unlinked words.
The worker processes up to 24 windows at a time and may make many calls for
common words. Repeat the same command to resume. Prior pilots are archived.
The corrected verifier can reuse matching drafts from the first corpus pilot.
It rechecks them under the new policy, so a row can have cached stages even
when it still needs model calls.

### From verified uses to a dictionary entry

After all evidence batches, the worker gives an editor the entire verified
inventory for one headword. An independent request to the same model checks
the proposed organization. This takes two additional calls per changed entry
before any corrections. Matching earlier evidence checks and batch splits
are reusable. The editor and its checker never see A. The advisory quality
vote now compares A to the organized reading.

A textbook selects the concept. Its definition should apply in ordinary new
contexts too. For example, the dictionary use of русско-китайский can illustrate
a general relational adjective. For любовь, affection can have several uses
within a single heading. The editor applies separate criteria for nouns,
verbs, adjectives, adverbs, predicates, conjunctions, particles and expressions.
Prepositions are organized by case and function. Verb patterns, noun and
adjective patterns, and fixed expressions appear in expandable sections.
They remain on the preposition page without creating extra numbered meanings
or modifying a different word's relationships.

Every verified use must occur once in the proposed organization. Expanding
the group in Sense comparison shows its examples and evidence. Use numbers
in the proposed links refer to those individual uses. The terminal reports
`added_uses` for individual verified uses, `added_senses` for new numbered
meanings and `reference_uses` for uses in expandable reference sections
across ready cards. The pilot's `focus` summarizes русско-китайский, любовь,
на, надо, идти, объект, реактор, мощность, слушать and ЯОО where available.
A rejected organization gets a correction and a fresh check. An incomplete
or unverified result remains held.

### Reading the revised pilot

Use the same corpus command after updating the worker. Matching evidence
checkpoints remain reusable. The new organization and its independent check
need fresh answers. The website keeps the previous pilot for comparison.

* The numbered headings describe transferable meanings. A weather use of
  идти can sit under a process heading. An example with a nuclear reactor
  can illustrate the general concept of a reactor.
* Verb government shows the question and case, including ordinary direct
  objects such as слушать кого/что (вин.). A clause with как belongs in
  constructions. A conversational formula such as Слушаю вас! can have
  its own translation under **Fixed expressions**.
* **Technical terms** can include ядерный реактор and мощность дозы.
  The open slot in реактор + на + каких нейтронах makes it a construction.
  A term, formula or collocation links to an existing visible expression
  when its wording matches and its component link identifies a single
  target. Unmatched phrases stay readable as text. No relationship is
  created by the model. New or hidden expression links take effect on reload.
* For prepositions, expand **Patterns by type**. Each pattern keeps its
  original use number and can be classified separately. The checker sees
  every retained pattern even when the summary highlights none. Later
  books can add patterns to established uses without moving old ones.
  The report's `classified_patterns` counts the assignments on ready cards.
* The report's `abbreviations` shows stored types and possible legacy
  misclassifications. The reader and search recognize ЯОО even on an old
  noun record stored as a word. The comparison flags the stored type.
  New OCR imports recognize ЯОО. A saved expansion takes precedence over
  an expansion extracted from the verified notes. An expansion can link
  to a unique matching expression. The pilot leaves lexical IDs, stored
  types, editorial decisions and the published dictionary unchanged.

### Evidence and practice sentences

A meaning needs a literal, whole-form quotation from the indexed raw text.
The practice example is original. The verifier checks its Russian, English
translation and fit to the supported use. Its characters and setting can be
different from the book. A rejected draft gets one correction with feedback
and another verification. If needed, the worker splits the disputed batch
up to three times and checks each half independently. A 24-window batch
can narrow to 12, then 6, then 3 windows. The worker continues through
later batches even when one group remains unresolved.

The terminal distinguishes available new passages (`new_windows`) from
`verified_windows` and `unresolved_windows`. Verification counts include
confirmed cases where no addition was needed. `corrections` and `splits`
describe the result including resumed stages. `calls` counts new requests.
The website displays verified senses on partial cards with the unresolved
ranges and reasons. Their advisory comparisons are excluded from the main
vote totals. Partial cards stay held from publication. They cannot overwrite
an established card. The existing source checks still apply.

The model must distinguish word-specific grammar from general lessons.
Keep case government, unusual forms and meaningful contrasts. Leave standard
copula and tense rules to grammar notes. Inflected forms can appear in
examples. For instance, `(кому) + надо + инфинитив` expresses an obligation.
Another tense or an omitted person alone does not create a sense. A newly
attested need for an amount may support an additional sense.

### After approving the C pilot

Only after inspecting the sample, use its new revision to prepare the full
dictionary. This can require thousands of model calls.

```sh
./process.sh senses full --strategy corpus --approve PILOT_REVISION --workers 1
```

### Automatic expression completion

Full corpus runs and subsequent refreshes include one additional pass. The
approved pilot and the sense prompts stay unchanged. The original page scan
still runs for each new book. Completion starts from verified C word cards,
excluding expression cards to prevent recursion. It considers concrete
technical terms, formulas and collocations. It skips government and open
constructions. Both discovery paths use the same expression registry, page
validation and insertion code.

For example, мощность and доза can both suggest мощность дозы. The worker
looks for contiguous textbook evidence including inflected surfaces. It
asks the model to identify a reusable expression and check the proposed
components and passages independently. Ambiguous components, previous
removals and unsupported phrases stay out of the additions. An exact
existing owner can gain missing component links and verified occurrences.
A new expression must also pass normal C generation and verification.
No old book needs another page extraction run. A phrase that exists only
in a generated example cannot create a dictionary record.

The worker rehearses the changes on a temporary SQLite copy. Leave room
for this copy, the publication backup and the saved checkpoints. Resume
an interruption with the same command. The additional model stages are
cached separately. Avoid editing the live dictionary while running a full
comparison and before publishing a plan with expression changes.

Open **Review inbox → Sense comparison → Inspect expression changes**.
New entries, extended entries, links and page references are counted
separately. Expand held candidates to see reasons. They do not block
their source words. Links to new entries become available on publication.

### Publishing a reviewed plan

Use the command printed by the worker with the **full** revision. For a
plan with additions it looks like this.

```sh
./process.sh senses publish --confirm FULL_REVISION --include-expressions
```

Without additions the printed command omits `--include-expressions` and
runs in a read-only container. A plan with additions requires the flag,
a matching database baseline and a verified backup. The offline promoter
replays checkpoints and adds references, missing components and new
expression records in a transaction. An error before commit rolls back
the additions. If activation is interrupted after commit, retry the same
publication command before making other edits. A changed baseline needs
a fresh preview. Use the original full command before first activation,
or `./process.sh senses refresh` after activation.

This switches reading cards, search glosses and search tags to the C release. Original records and IDs
remain in the database and can be inspected under the original cards.
Editing and existing links still target the original data. No guessed link
is installed. A held entry without a verified C card shows a missing book
meaning. Use `./process.sh senses disable --confirm ACTIVE_REVISION` to
restore the historical view. **Disabling the reading view keeps published expression additions.** Retain both `processing/status/learner` and
`processing/audits/learner` when backing up.

After C publication, the ordinary book finish workflow prepares a refresh.
It compares source fingerprints against that release and sends only unseen
windows with the established C inventory. Established keys and order stay
fixed. New evidence can confirm the current use or add a supported pattern.
The editor can attach a new use to an established heading or append a new
group. Previously published definitions and group membership stay locked. An unresolved addition
keeps the prior card when its sources still apply. Changed or missing old
evidence needs inspection. Resume with `./process.sh senses refresh` if
interrupted. Each refreshed plan needs its own publication confirmation.
The full run and refresh omit pilot quality votes. No scheduled model runs
or live edits are enabled by the pilot.

## Compare the current dictionary, revisions and independent drafts

Run `./process.sh senses compare` on the server. The older `pilot` name also
works. This command uses the on-demand worker and a read-only dictionary. It
can make paid model calls. Default settings are two workers and
`openai/gpt-6.3-astra`. Use `--workers 1` for lower concurrency. There is no
automatic fallback to another model. Resume with exactly the same command.

Open **Review inbox → Sense comparison** as an editor. There are up to 48
entries, 24 per page. Selection mixes recurring reference words, long entries,
simple words, technical terms, linked words and other entry types where
available. The sample is intentionally varied. Vote shares are descriptive
and cannot predict how often a model will win across the dictionary.

| Column | What it uses |
| --- | --- |
| A · Current | Active stored senses and a sample of their examples. If a meaning is missing, an applicable earlier recovery suggestion is shown separately as unconfirmed. |
| B · Revised | Existing meanings, examples, grammar, links and evidence. A second call checks eligible changes. |
| C · Fresh | Only the lemma, part of speech, entry type and up to 12 unmodified OCR windows selected from the source pages. Each meaning must quote its attested form in context. New practice examples are generated separately. |

If a page has a supported OCR reading, B and C also receive the suggestion
alongside the original passage. C must still quote the original verbatim.
The independent OCR audit and its PDF comparisons remain local. See
[OCR quality](WORD_FORMS.md#check-ocr-quality-across-books).

Fresh drafts and newly generated book entries use one pattern per construction.
For example, `(кому) + надо + инфинитив` covers both an explicit dative and
an omitted one. A past form belongs in a note or example. A noun or quantity
can warrant a separate pattern when the passages support it. The processor
consolidates repeated notation within a single sense before comparison.
Existing entries and saved import batches keep their original patterns.

After updating the generation or judging instructions, rebuild the processing
image and run `./process.sh senses compare` again. Changed stages make new model
calls. Matching revision checkpoints remain reusable. The previous pilot stays
in the audit archive. Use the new pilot revision for any subsequent full run.

C receives no old definitions, decisions, model-generated examples, saved
quotes or answer keys. Source locations still depend on the available book
references and morphology matches. A literal quotation verifies the wording.
Interpreting the passage still requires judgment. Follow **Evidence** to see
the original page. Only after C is generated does a separate call to the same
model compare all three. Incomplete comparisons stay outside the vote counts.

Use **One original meaning**, **Three or more meanings**, **Technical tags**
and the vote filters to inspect the differences. **New review list** shows
entries with unresolved meanings or fresh proposals to check. The worker
compares proposed links, family parents, aspect and stress against current
records and previous review statuses where available. Existing rejections
stay in history. The new list is a separate preview. It never empties the live
inbox or installs generated graph edges, family memberships or pronunciations.

### After reviewing the pilot

Stop after the comparison until you have chosen a strategy. The full run can
use thousands of model calls. Use the first 12 or more characters of the
current pilot revision. A pilot from the previous two-column policy cannot
authorize it.

1. Prepare the full report with `./process.sh senses full --strategy best --approve PILOT_REVISION`.
   Use the same `--model` if you specified one. The three older strategies build the
   comparison. **best** accepts eligible winners from B or C and keeps A on
   ties. **fresh** limits replacements to eligible C winners. **revised**
   uses B's independent checks for eligibility regardless of the vote.
2. Inspect the new report on the site. Only if satisfied, use
   `./process.sh senses publish --confirm FULL_REVISION`. Offline replay
   checks current inputs and saved answers before switching the reading view.
   The original IDs, notes, examples, active links and review decisions remain
   intact. Edit mode continues to use the originals.
3. To return to the original cards and stop import refreshes, run
   `./process.sh senses disable --confirm ACTIVE_REVISION` with the revision
   printed at publication. Reports and checkpoints remain available.

A new C card can include original definitions, examples, patterns and tags.
Publication requires high confidence, a favorable check and a complete mapping
of old meanings to new groups. Missing meanings, splits, unsupported additions,
kept or follow-up entries and curated definitions are protected. Merges cannot
cross incompatible readings, labels or sense-specific links. Source changes
invalidate the affected cards. A changed pilot requires another comparison.

### New books and model upgrades

Vocabulary, expression and missing-meaning prompts already distinguish core
Russian concepts from contextual translations and grammar. No external
dictionary is downloaded. After the first publication, book-finish and
book-import also prepare an incremental full comparison using the published
model and strategy. The worker reads current entries and reuses matching
checkpoints. Changed cards still require a separate publication. Resume an
interrupted refresh with `./process.sh senses refresh`.

For a new model run `./process.sh senses compare --model PROVIDER/MODEL`.
Review the previous and latest pilots on the site. The published model stays
in use until a new full plan is explicitly published. A policy change also
requires a new pilot. Cache keys include the model ID, stage instructions and
inputs. If a provider silently changes a model behind the same ID, use a
distinct versioned ID to force a separate trial.

The server retains stage responses, versioned plans and staged review lists
under `/work/audits/learner`. Only the latest pilot, prior distinct pilot,
full preview and reading releases need to be visible to the web container.
No manual file transfer is required.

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
  --model openai/gpt-6.3-astra --workers 1 --guided
```

Use `--guided` in a terminal or tmux for the complete interactive workflow.
It authorizes book-specific reference model calls using the configured
`RUSLEX_REFERENCE_MODEL` or the supplied book model as a fallback. The
active reading release determines the model for its own refresh. The
optional `--ask` flag remains separate for extra inbox review. Supplying
a matching `book.proof.pdf` enables visual proofreading.

1. Check the staged book report, then type the displayed `IMPORT …`
   confirmation. Enter stops before promotion.
2. After promotion, the workflow processes stress, families, paronyms
   and references. For an active corpus release it also prepares the
   refreshed reading cards and expression changes.
3. Inspect the website preview. Type the displayed `PUBLISH` or
   `PUBLISH WITH EXPRESSIONS` at the terminal to save the reviewed
   revision. Enter keeps the book and leaves the refresh staged. If
   refresh fails, rerun `./process.sh senses refresh` independently.
4. The follow-up inbox rehearsal leaves human decisions for review.

Omit `--guided` for separate terminal commands or machine-readable output.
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

