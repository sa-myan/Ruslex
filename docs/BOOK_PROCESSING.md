# Book processing reference

Processing checks storage before starting jobs and writing SQLite snapshots.
See [storage and retention](OPERATIONS.md#storage-and-retention) for backup
rotation, low disk warnings and safe cleanup.

This pipeline is **separate from the public Django/Svelte website**. All commands
run on the VPS and use the second, *on-demand* Compose project defined in
`docker-compose.processing.yml`.

**Nothing here overwrites existing lexemes, senses, personal notes, relations,
reviews, or source pages.** New information is staged and promoted only after
checks. The old v3 corpus import and OCR form classification were adapted;
the unsafe replacement-style enrichment DB rebuild has been removed from the
public CLI.

## For a new book

Follow [Book automation](BOOK_AUTOMATION.md#processing-a-new-book) for the
standard `book-start`, `book-run`, and `book-finish` workflow. This reference
covers OCR setup, individual processing commands, and diagnosis.

The importer distinguishes words, abbreviations, and expressions. It
recognizes familiar initialisms and dotted abbreviations and flags unfamiliar
uppercase strings for AI interpretation. See [Abbreviations](ABBREVIATIONS.md)
for schema setup on older installations.

To rehearse the pipeline and forms migration on disposable data, run
`sh scripts/verify_book_pipeline.sh` in an isolated Git worktree.

## Lexical identity and morphological-form POS (import integrity)

The importer now records original `form_pos` separately from canonical
dictionary `pos`. In particular, participles and gerunds normalized by
pymorphy3 to a known verb infinitive become `VERB` headwords, whereas regular
short adjectives are linked to their full adjective lemmas. Lexical short-only
adjectives such as `рад` stay `ADJS` rather than being silently mapped to
`ADJF`. Unverified participles/gerunds without a defensible canonical
headword remain human-review items; the model cannot insert them as independent
`PRTF`, `PRTS`, or `GRND` dictionary words.

**This affects future imports, not the historical rows already promoted.**
To inspect the existing dictionary without writes:

```sh
./process.sh pos-audit --limit 200
./process.sh pos-audit --book technical_book2 --limit 200
```

The audit lists entries with infinitive-shaped lemmas but participial/gerund
POS, known short-only adjective errors, and potentially independent
participial or short adjective headwords requiring manual judgment. It
reports target-identity collisions, linked senses and stored word-form counts;
no records are automatically relabeled. Resolve collisions and form-generation
implications before introducing a guarded backup-based correction command.
Do not rebuild or reimport the whole book to correct an already-promoted entry.

## Attested participles and linking to verbs

Participles found in admitted OCR surface forms can be extracted into
separate searchable `PRTF` and `PRTS` entries. They have their OWN
textbook references, a link to the verified infinitive, and, for short
participles, a link to an attested full participle when one is present.
No unattested participles are automatically added, and ambiguous
adjective/participle analyses are withheld. The workflow never invents
dictionary senses or alters existing entries.

```sh
./process.sh participles plan --book technical_book2 --limit 20
./process.sh participles init --confirm
./process.sh participles backfill --book technical_book2 --confirm
./process.sh participles plan --book technical_book2 --limit 20
```

`plan` is read-only. `init` and `backfill` take backups and run inside the
network-disabled promoter. Each backfill is idempotent. Generated participles
are initially `unreviewed`; parent verbs that had no prior entry are added
as `followup`. Existing entries, including misclassified infinitives, are
*not* silently repurposed. They remain available for a separate repair audit.
`--book` is optional if you want to scan every imported book.


## Repairing old headwords with incorrect POS

`pos-audit` exempts verified, verb-linked `PRTF` and `PRTS`
entries. Legacy infinitives mistakenly stored as `PRTF`, `PRTS`, or
`GRND` and common short-only adjectives incorrectly marked `ADJF`
are diagnosed separately.

```sh
./process.sh pos-repair plan --limit 50
./process.sh pos-repair plan --book technical_book2 --limit 50
# Only after inspecting the complete plan:
./process.sh pos-repair apply --confirm
```

The repair is intentionally conservative. When the canonical POS has no
existing lexeme, it relabels the entry. When there is an existing verb,
it copies the legacy entry's senses, examples, patterns, tags,
attestations, external links and readings into the correct entry, keeps
the original as a hidden archival record with an ID pointer, and does
not destroy references. Existing duplicate meanings are preserved for
review rather than guessed away. If the source participates in
relationships, expression composition, review queues or other
independently linked entities, the action is blocked.

Where the canonical verb **already has active meanings**, copied non-exact
legacy senses are staged as **inactive** for editorial review, not published
as new active meanings. Original archived senses retain their active flags.
Where the canonical verb has no active meanings, inherited active senses
remain active, so newly created verbs are not left definitionless.
The read-only plan reports both `new_senses_staged_inactive` and
`new_senses_kept_active`.

The live apply operation is transactional and starts with an online
backup. The plan never writes. Review the result, then run the normal
dictionary and search smoke tests.

## Semantic review of imported dictionary meanings

The POS repair automatically installs and populates the small, provenance-backed
semantic review queue for every newly copied sense. It does not publish dubious
translations. If an older POS repair already ran before this feature was
installed, use `init` and then `recover` to link uniquely matching archived
senses without changing their contents. Recovery cannot identify all active
legacy senses with certainty and intentionally skips ambiguous matches.

```sh
./process.sh pos-repair apply --confirm
./process.sh sense-cleanup plan
./manage.sh build
./manage.sh test
./manage.sh deploy
```

Open **Semantic review** from the editor sidebar (`/sense-cleanup`). This
displays the candidate, current meanings, Russian examples/patterns, source
page excerpts and optional AI recommendation. One-click Keep, Merge, Reject,
Defer, Skip and Undo are available, with keyboard shortcuts K/M/X/D/N/U when
not typing. Merge requires an explicit target; transfers missing examples,
patterns and tags but retains the old candidate and the archived original.
Undo verifies added records still match before reverting them. Review
decisions do not require the LLM and never overwrite live translations.

Optional cost-conscious **one model request per verb** suggestions:

```sh
./process.sh sense-cleanup suggest cleanup_v1 --model YOUR_OPENCODE_MODEL --limit 12
./process.sh sense-cleanup stage cleanup_v1 --confirm
./process.sh sense-cleanup plan
```

Suggestions remain proposals until a human approves them on the site.
`suggest` runs in the read-only processing worker and resumes from /work.
`stage` uses the network-disabled promoter, checks each proposal against
the original live input fingerprint, and makes a backup before updating
recommendation metadata only. No model output can directly merge or delete
sense records. Review all active inherited meanings as well as inactive
ones; substantive translation quality is not guaranteed by the pipeline.

## 0. One-time processing setup

```bash
cd /srv/apps/ruslex
./manage.sh init         # idempotent; creates /srv/data/ruslex/ocr and processing
./process.sh build       # Python morphology + OpenCode in separate image
./process.sh doctor      # verify private state directory permissions
./process.sh version     # verify OpenCode installation
./process.sh auth        # log in inside its persistent private /state directory
./process.sh inventory   # read-only live dictionary overview
./process.sh audit       # write a read-only audit report under processing/audits/
```

Do not store API credentials in Git or the public website `.env`. OpenCode
state lives on the VPS under `/srv/data/ruslex/processing/state`; protect and
back it up. The process image uses OpenCode v2.4.0 by default; optionally
[install and authenticate Antigravity](OPERATIONS.md#optional-google-antigravity-provider)
for a separate Google account. Account connection, model
IDs, quotas, and billing remain provider-specific. AI **calls have not been
verified against your provider** in the development environment; do a
`--max-batches 1` trial first.

The processing worker has `/live` **read-only**, `/ocr` **read-only**, and
`/work` writable. Its only internet requirement is provider access. Only the
separate **network-disabled promoter** receives write access to `/live`.

You can also audit an isolated candidate with `./process.sh audit --workspace book2_2026`
after creating that workspace. Audit output is a Markdown summary and CSV
review queues under its `audits/` directory; the audit does **not** remove
suspected duplicates or edit any lexical record. When auditing live, results
are written to `/srv/data/ruslex/processing/audits/`.

## 1. Inspect a new OCR source (no database changes)

Place your Mistral OCR JSON, ZIP, Markdown, or per-page folder under
`/srv/data/ruslex/ocr`. For example, upload by SFTP or download directly
from a known source onto the VPS.

```bash
./process.sh inspect-ocr /ocr/book2.zip
```

Check first/last physical PDF pages and sample text. The parser supports
Mistral JSON `pages[index,markdown]`, Markdown exports, `<!-- page: N -->`
markers, and per-page folders containing `markdown.md` and metadata. It
ignores per-page headers/footers when a main Markdown body exists. It does
**not** do OCR itself or receive PDFs directly; produce OCR before this step.

**Book identity:** OCR import stores title **and edition**. Subsequent AI
commands currently select by title; they deliberately refuse ambiguous titles
shared by several editions. Use a distinct title for each imported edition if
you intend to process multiple editions of the same textbook, or extend the
CLI with edition-scoped selection before doing so. There is no silent
cross-edition processing.

`--first`, `--last`, `--offset` and `--page-shift` are intentionally explicit:

- `first/last`: the physical 1-based PDF pages to import.
- `page-shift`: added to the OCR-export page numbers when extraction started
  in the middle of a textbook. **Use only if the inspected ZIP's first page
  starts at 1 despite corresponding to a later physical PDF page.** For
  example, OCR pages 1–119 extracted from physical PDF pages 3–121 require
  `--page-shift 2`. When the ZIP already reports pages 3–121, omit this flag.
  Automatic first/last bounds are calculated *after* the shift to avoid
  dropping the final pages.
- `offset`: physical page number minus printed textbook page number.
  When PDF and printed numbers match, leave this at 0.

For the technical textbook imported under title `technical_book2` with no
edition, after verifying its ZIP's actual numbering:

```sh
./process.sh inspect-ocr /ocr/technical_book2.zip
# ONLY if the inspection starts at page 1 and the content is PDF page 3:
./process.sh book-start technical_book2_import --input /ocr/technical_book2.zip \
  --book technical_book2 --page-shift 2
# If inspection already begins at page 3, omit --page-shift 2 instead.
```

## 2. Make a fresh, isolated workspace

```bash
./process.sh workspace book2_2026
```

Creates `/srv/data/ruslex/processing/book2_2026/` containing:

- `baseline.db`: sealed, checksummed snapshot of the dictionary now.
- `candidate.db`: a separate writable copy for OCR and AI results.
- `manifest.json`: source reference, checksum and creation time.

No live data is changed. Each workspace is intended for **one promotion**.
Do not manually edit `baseline.db`, modify the manifest, or reuse the workspace
for later unrelated releases.

## 3. Import the selected pages into the candidate

```bash
./process.sh import-ocr book2_2026 \
  --input /ocr/book2.zip \
  --book 'Second Russian Book' --edition '2026' \
  --first 1 --last 240 --offset 8
```

The importer adds `books`, `pages`, `surface_pages`, and `reviews` only to the
candidate. `pymorphy3` generates alternative lemmas and parts of speech for
AI or human confirmation; it does **not** automatically pick the first
analysis as truth. Re-importing the same unchanged physical page is safe;
changing an already imported page is rejected (use a new edition/source).

Existing word IDs, senses, notes, and review decisions stay intact.

## 4. Resolve OCR forms using AI (resumable)

First see a free preview without a model call:

```bash
./process.sh resolve book2_2026 \
  --book 'Second Russian Book' --model 'provider/model-id' --dry-run
```

Then deliberately process a small batch:

```bash
./process.sh resolve book2_2026 \
  --book 'Second Russian Book' --model 'provider/model-id' \
  --batch-size 12 --max-batches 1
```

If results are appropriate, repeat without `--max-batches` until all
**pending** forms have decisions. The AI gets actual contexts and multiple
pymorphy3 options. It must select an allowed lemma/POS, exclude OCR debris,
or mark uncertain cases for human review. A malformed/incomplete response
aborts that batch without applying its decisions. Raw responses are saved to
`form_reviews/` for inspection.

### Inspect and recover questionable technical-term exclusions

The form-classification model must not exclude a genuine unfamiliar
technical term or abbreviation simply because it is absent from pymorphy3's
dictionary. The correct fallback is **needs_review**. Exclude only clear
non-words, OCR fragments and nonlexical letter demonstrations.

Check any exclusions after a short trial:

```sh
./process.sh review-forms technical_book2_import --book technical_book2 --excluded --limit 100
```

If these include genuine technical terms, restore the excluded forms to the
candidate's pending queue after reviewing the displayed evidence:

```sh
./process.sh reopen-excluded technical_book2_import --book technical_book2 --confirm
./process.sh book-run technical_book2_import --max-batches 1
```

This does **not** touch the live lexicon, admitted entries or textbook pages.
Only forms previously classified `excluded` for the selected book are reopened.
Their earlier AI decisions are retained in the saved `form_reviews/` JSON files;
a repeat AI response never overwrites the previous JSON file. If a technical
word has no *correct* analysis among the supplied options, do not fabricate a
lemma—use the uncertain queue and investigate the morphology separately.

### Inspect and correct uncertain forms

```bash
./process.sh review-forms book2_2026 --book 'Second Russian Book' --retry
./process.sh review-forms book2_2026 --book 'Second Russian Book'

# Accept a specific review ID with one of its EXISTING morphological options:
./process.sh decide-form book2_2026 --book 'Second Russian Book' \
  --id 12345 --decision admit --lemma 'книга' --pos NOUN
# Or exclude:
./process.sh decide-form book2_2026 --book 'Second Russian Book' \
  --id 12345 --decision exclude
```

The `--id` in the examples is illustrative; use an actual ID from `review-forms`.
A form marked uncertain may also remain for future review, but make a
conscious decision before promoting. New `lexeme_pages` occurrences are linked
only to admitted analyses; an existing lexeme is reused, never replaced.

### Quick progress check (any time after OCR import)

Instead of inspecting raw SQLite tables or guessing what remains, run:

```bash
./process.sh book-status book2_2026 --book 'Second Russian Book'
```

This read-only report gives page count, pending and uncertain forms,
attested lexemes, new entries and the next safe step. An uncertain form
can be deferred; pending forms cannot be promoted. Use model batches
for the routine form decisions, and manually review only unresolved cases.

### Reusable AI pronunciation exception pass

OpenRussian automatically supplies safe headword stress during ordinary
promotion; this does **not** call an LLM. After promoting the book and
adding its important senses, optionally run an AI pass on the **few
remaining unresolved pronunciations from that book**:

```bash
./process.sh stress ai-run book2_stress \
  --book 'Second Russian Book' --model 'provider/model-id' --dry-run
./process.sh stress ai-run book2_stress \
  --book 'Second Russian Book' --model 'provider/model-id' \
  --verify-model 'provider/different-model-id' \
  --batch-size 8 --max-batches 1
# Repeat the same command without --max-batches to finish.
./process.sh stress ai-plan book2_stress
```

The LLM sees each Ruslex meaning with stable sense IDs, short attested
book contexts, and *separate* source glosses for every competing reading.
Its output is strictly validated and saved in resumable batch files.
Missing-reference suggestions stay **human-review only**. Only
independently agreeing, high-confidence, source-backed homograph readings can
qualify for automatic application. With one model, validated results are
**actionable proposals**, not automatic approvals.

For the current 43-case run, finish all batches *before* reclassifying `мгу`
as an abbreviation: reclassification intentionally invalidates the old input
manifest. Inspect the decisions using `ai-plan`. A human may approve
individual IDs, including source-backed single-model decisions and
well-supported AI stress suggestions (which are not labeled as source-backed).
For example, after evaluating the complete preview:

```bash
./process.sh stress ai-plan book2_stress
./manage.sh backup
./process.sh stress ai-apply book2_stress --confirm --approve 21,93
```

Only include IDs after checking their proposed pronunciation against reliable
linguistic evidence. `--approve` is never inferred from model confidence.
The promoter rejects arbitrary IDs and incomplete AI runs, revalidates each
source ID, and rejects stale meanings or case lists. Explicitly approved
unsupported-source suggestions are stored with `source=manual`, not
`source=openrussian`. Omit `--approve` to apply only entries that meet
the strict independent-model eligibility rule.

This runs with no network, automatically creates another database backup and
rechecks live evidence. Existing pronunciation records are never replaced.
Different meanings, conflicting variants, unsupported sources and uncertain
model outputs can remain in the review queue for the normal editor.

This optional pass is a continuation of the book-processing workflow,
not a replacement for the existing form and sense validation stages.

## 5. Review the proposed changes and promote

```bash
./process.sh plan book2_2026
./manage.sh backup
./process.sh promote book2_2026 --confirm
```

Promotion independently creates a new `before-promotion-*.db` backup.
It first verifies:

1. Candidate, baseline and live schemas match.
2. Every row existing in the baseline is unchanged in the candidate.
3. Live dictionary still matches the original baseline (including your manual
   edits, user review decisions and notes).
4. No existing record has been deleted or modified.
5. Newly imported OCR forms are not still in `pending` status.
6. SQLite integrity and foreign keys pass.

Only new rows are inserted with a single live SQLite write transaction. The
promoter has **no network** and cannot call an AI provider.

**Important:** If someone edits the dictionary on the website after workspace
creation, promotion will refuse to proceed. Keep the old workspace for audit;
create a new workspace from the current live database and re-import its source.
Do not disable the live-change checks or copy a candidate DB over the live DB.

### After importing a book

Newly admitted lexemes begin **unreviewed**. Open **Review inbox → Vocabulary**
to mark valid words as `kept` or reject bad candidates. Editors can turn on
[Edit mode](REVIEW.md) to adjust linguistic information.

## 6. Enrich missing senses (optional, separate promotion)

After reviewing the imported words on the website, start a **new** workspace.
Only kept words **without senses** from the selected book will be sent to the
model. Existing manually maintained senses are left untouched.

```bash
./process.sh workspace book2_enrichment
./process.sh enrich-prepare book2_enrichment
./process.sh enrich-run book2_enrichment \
  --stage lexemes --book 'Second Russian Book' \
  --model 'provider/model-id' --dry-run
./process.sh enrich-run book2_enrichment \
  --stage lexemes --book 'Second Russian Book' \
  --model 'provider/model-id' --max-batches 1
# Repeat without --max-batches when the initial results are satisfactory.
./process.sh enrich-run book2_enrichment \
  --stage pages --book 'Second Russian Book' \
  --model 'provider/model-id' --max-batches 1
./process.sh enrich-report book2_enrichment --book 'Second Russian Book'
./process.sh enrich-apply book2_enrichment
./process.sh plan book2_enrichment
./process.sh promote book2_enrichment --confirm
```

`enrich-run` only saves *validated proposal batches*. `enrich-apply` inserts
senses only on entries that still have none, and creates genuinely new
attested expressions. It never deletes/rebuilds senses. Existing expressions
can receive new source attestations but not rewritten meanings.

Model-suggested synonym, aspect, derivation and other relationships are saved
in `enrichment_review.json` **without automatically inserting them**. Review
and add them through Ruslex's sense-specific relationship editor, which is
safer than generating incorrect directional or sense-scoped links.

**Patterns:** AI prompts use case notation where appropriate, but validation
now accepts ordinary Russian conjunction/discourse patterns (e.g. `не X, а Y`)
which do not end with a grammatical-case marker.

## 7. What happens if something fails?

| Failure | Effect / recovery |
| --- | --- |
| Model quota/timeout/invalid JSON | Current batch not applied; previous validated batches remain in workspace |
| Interrupted import | Already committed unchanged pages skip on retry |
| OCR page changed | Refuse overwrite; investigate source or create a new edition |
| Incomplete form decisions | `plan` reports pending; `promote` refuses |
| Another person edits live dictionary | `promote` refuses, never erases their work |
| Model invents expression attestation | Strict source verification rejects the batch |
| Uncertain relationship | Stored as a suggestion, not an automatic DB link |
| Deployment restarts website | Processing workspace remains on host; no connection to web lifecycle |

## 8. Security and costs

AI text is untrusted source content. The model receives selected OCR text and
is configured with denied tool permissions; it does not get database write
access. Enforced boundaries are Docker's filesystem mounts and a separate,
network-disabled promotion operation. The OpenCode configuration denies tools at both the agent-permissions and
policy levels; the optional Antigravity profile uses its own denied tool
permissions and an isolated working directory. These are additional defenses,
not a substitute for filesystem
mount boundaries and a network-disabled promoter.

Workspaces and original OCR are private data; they can grow substantially.
Model use may incur charges and outbound data transfer. Do not send material
to an external AI provider unless you have the necessary rights.

## Optional OpenRussian headword reference (no AI and no promotion)

The `./process.sh reference` command provides read-only OpenRussian
headword lookup, optional forms, verb partners, and an audit for stress/ё
candidates. It is independent of the Mistral OCR and enrichment pipelines.
The reference file lives at `/srv/data/ruslex/reference/openrussian.db`;
it is not the live dictionary. See [OPENRUSSIAN.md](OPENRUSSIAN.md).

~~~sh
./process.sh reference lookup 'читать' --forms
./process.sh reference audit
~~~

Audit CSV rows are suggestions; this stage **does not** alter Ruslex lemmas,
forms, senses, or stress. Pronunciation storage is handled by a separate versioned migration and
source-backed backfill. See [PRONUNCIATION.md](PRONUNCIATION.md).

## Compare textbook vocabulary in Dictionary

Open **Filters: book, page, tags, grammar** and set each book to **Include**,
**Exclude**, or **Ignore**. To find entries in Book 2 that Ruslex has not
recorded in Book 1, include Book 2 and exclude Book 1. Choose **At least one**,
**All**, or **Exactly one** when including several books. Every excluded book
removes any entry associated with that book under the chosen basis. With no included books, the
comparison starts from the whole dictionary.

By default membership uses recorded book associations, not only saved evidence. If you restrict the page range
while including several books, select which included book the range applies
to. Book membership and exclusions still use the full books. Other dictionary
filters and the unique entry count apply to the same results, and the URL
preserves your selections.

### Recover book references without restoring rejected evidence

Schema version 5 separates private import provenance from confirmed book
occurrences. Raw admissions (including wrong homographs) and derived
associations are retained for processing and diagnostics, not published as
occurrences. The default filter, entry page and reference page list use the
surviving contextual evidence plus securely matched positive membership
witnesses. The contextual-only filter still uses saved excerpts only.

Finish active work and deploy the core schema and processing image first.
Keep the completed workspaces, candidates and saved quality-audit files.

```bash
./process.sh book-references
./process.sh book-references --confirm
./process.sh book-references
```

This phase makes **no AI requests**. It checks the identity, book, edition,
page and OCR text of historical candidates, retains previous rejection
decisions, and reuses exact high-confidence saved positive evidence when
available (the old input fingerprint, current meanings and verbatim source
must agree). It never republishes a rejected excerpt. The confirmation
creates a backup; the first and last commands are read-only. Broad
version-4 provenance is also prevented from appearing as public occurrences.

If associations still lack confirmation, run the dedicated review:

```bash
./process.sh book-reference-review plan recovered_refs_v1
./process.sh book-reference-review run recovered_refs_v1 --model openai/gpt-6.2-sol --workers 3
./process.sh book-reference-review plan recovered_refs_v1
./process.sh book-reference-review apply recovered_refs_v1 --confirm
./process.sh book-references
```

Optional trial: add `--max-items 10` to the run command; rerun the same name
and model without the limit to continue. Only missing word/book pairs with
a viable candidate page are checked. Already confirmed pairs, rejected
lexemes, absent forms and derived references need no requests. A generic
historical removal is conservatively a veto; the narrow exception is an
explicitly attested vocabulary-list use without suitable example context.
Even then a fresh, high-confidence verbatim witness is required. Results
are saved per input, parallel batches share page text, and the review
stops checking a pair once a witness is accepted. Rejected and uncertain
results stay private; identity, meaning, source or prior-decision changes
invalidate the relevant saved proposal. Apply is backed up, explicit, and
does not edit any contextual evidence or lexical content.

When the plan has no eligible pairs, add `--explain` to see why candidates
were excluded. Add `--entry-id ID` once per entry to see its page IDs and
saved decisions. The reason counts can overlap because an entry can have
several candidate pages for one book. This report uses no AI and writes no data.

To audit missing links in Dictionary search, clear other filters and set
**Not from a book** to **Include**. This gives the same result as excluding
every real book with **Confirmed book occurrences**, **Any** status, no page
range, and the option to exclude pending and deferred matches turned off.
The goal is for only manual entries and legitimate legacy exceptions to
remain. Check unexpected results for missed evidence. A missing confirmed
link alone cannot establish how an entry was created.

**Not from a book** is a live selection without its own pages or database
record. Its URL and API parameter is `not_from_book=include` or
`not_from_book=exclude`. Exclude keeps entries with at least one confirmed
link. Leave it on Ignore when excluding every real book. Including it with
a real book under **All** gives an empty intersection.

**Book reference basis** controls matches in real books and page ranges.
The default counts saved contextual evidence and other confirmed occurrences,
such as a validated glossary or paradigm. **Saved contextual evidence only**
can leave a confirmed glossary entry in results when excluding its book.

**Book reference status** checks the entry across all books regardless of
basis. **Any** adds no condition. **Confirmed book reference** requires at
least one confirmed occurrence. The two remaining source categories divide
the unlinked results. **Unconfirmed book source** has recorded book history.
**No recorded book source** has none. **Pending or deferred book review**
can also match an entry already confirmed in another book. **No hits in
last full scan** requires a saved scan with no match and no current confirmed
link. OCR gaps can still hide a real occurrence.

The review restores a witness per missing pair. Additional occurrences of
the same entry on other pages may remain unconfirmed.

For legacy stress, pronunciation and form drills, use a separate audit with
`--review-teaching-material` on each command. This option only reconsiders
removals whose recorded reason identifies a qualifying teaching format and
objects to the lack of an example. A quote must establish the lexeme's identity
from a paradigm, glossary or meaningful context. Unlabelled lists, spelling
matches, conflicting decisions, titles and derived links remain insufficient.
For a trial, pass repeatable `--entry-id ID` on `run` to limit the audit and on
`plan` to see the proposed source quotes. A confirmed apply uses the scope of
the saved run. It preserves the earlier contextual-example decisions and
resolves membership blocks only for accepted witnesses.

Run `./process.sh book-references --scan` to scan saved OCR for entries with
book history and no confirmed source. It reports exact headword hits and
proposes a reference only for a complete bilingual glossary row matching the
current headword and one unique dictionary entry's stored English gloss.
Prior exclusions on the page still apply. Inspect the quoted proposals
before adding `--confirm` to publish them with a backup. Neither command uses AI.

If strict glossary scanning finds no evidence, use a separate
`book-reference-review` with `--review-new-ocr`. The plan and run shortlist
contextual lines containing an exact headword on previously unreviewed pages.
The scope only covers entries with recorded provenance and no confirmed book
source. It prioritizes pages with existing provenance, with at most two
candidate pages per entry and book in a run's initial scan. Run requires
`--max-items` and a full provider/model ID for the first run.
The provider stays on that model. Inspect `positive_proposals` and their
verbatim quotes with `plan --review-new-ocr` before any confirmed apply.
Run and plan leave the live dictionary untouched.

Under Dictionary → Filters → Books, **Book reference status** distinguishes
confirmed references, unconfirmed book sources, and entries with no recorded
book source. This status applies across all books and can be combined with
the existing book and page filters.

Future evidence audits request an independent membership decision in the
same model call. A suitable short glossary witness may establish membership
without being published as a contextual example. Existing evidence receipts,
model checkpoints and lexical processing scopes remain unchanged; neither
the recovery nor the targeted review reruns enrichment, stress, families,
examples or relationships.

### Associate words and expressions before reviewing meanings

On core version 10, run the offline pass once for the existing dictionary
after upgrading both images and the database. The preview is optional.

```sh
./process.sh book-associate
./process.sh book-associate --entry-id 1341 --details
./process.sh book-associate --confirm
./process.sh book-gaps
```

The default scope covers every missing entry and book combination, including
words without a translation, new manual entries and entries already linked
to a different book. `--entry-id` is repeatable. The detailed preview includes
the original spelling, page ID and character offset. Treat it as private.
The promoter checks for concurrent edits, makes a backup before writing and
checks that the resulting set contains every old pair and exactly the planned
additions. A repeat with no new proofs makes no backup and writes nothing.

Each added pair needs a representative occurrence in the original OCR.
For a single word, known dictionary readings must agree on the lemma and
part of speech. For an expression, the entire phrase must match, including
its function words. The scan also checks capitalization, geographical
context, competing entries, titles, phonetic drills and prior objections.
For example, a sorting list containing боти́нки can establish ботинок.
A personal use of Владимир cannot prove the city. An old rejection of an
example, even a manual one, can coexist with the new occurrence. Uncertain
checks, identity conflicts and archived expression inferences stay separate.
Entries set aside as names, hidden entries and grouped aliases stay out of
the pass. The scan uses no model and leaves prior decisions and saved
checkpoints in place.

`first_links_in_filter` counts previously visible entries that gain their
first link. `filter_after` measures the result after grouping. `proposed_pairs`
also includes additional books for already sourced entries. The count of
`unresolved_pairs_with_hits` covers possible matches across all scanned books.
It does not measure missing entries or how many model calls to make.

The standard book filter, reference pages and **Not from a book** all use
these occurrences. The verified-example filter still requires a contextual
example. An edit to a translation leaves a lexical occurrence intact.
Changing the entry identity, moving the page to a different book or editing
the page text invalidates the occurrence. Run `book-associate --confirm`
again after such corrections. Use the original `context-meanings` audit
name for unfinished definitions. A newly linked entry can still use its
saved proposal without rechecking or counting its book twice.

### Resolve first links in the remaining filter results

Use the same workspace that holds your context and identity decisions.
The offline plan covers entries visible after excluding all books. An
entry with a link to any book is already out of scope. Run this after
`book-associate` on existing data.

```sh
./process.sh identity-audit plan gaps_v1 --scope gaps
./process.sh identity-audit run gaps_v1 --scope gaps --model openai/gpt-6.2-sol --workers 2
./process.sh identity-audit plan gaps_v1 --scope gaps --details
./process.sh identity-audit apply gaps_v1 --scope gaps --confirm
./process.sh book-gaps
```

Only `run` can contact a provider. Skip it when `remaining_ai_entries` is
zero. The plan and apply steps work offline with any completed subset.
Use `--max-items` on run to cap new cases or repeat `--case entry-123` to
restrict a command to selected IDs. Rerunning with the same workspace
and model resumes the saved cases. Detailed output is private.

The pass tries deterministic evidence and matching saved identity, usage
and context decisions first. Remaining candidates require usable textbook
context. The worker reviews up to 16 passages together for one entry.
No definition is inserted. A high-confidence witness must resolve to an
exact form and quote on the current page. Previously rejected or uncertain
membership forms, deferred cards and retired expression witnesses are excluded
from automatic linking on those pages. The scanner keeps looking for a different
valid occurrence in the same book. A previous example removal can coexist
with a valid book link.

A general identity review can answer a different question. For example,
a place and a person may share a name even when one passage clearly names
the place. `prior_reviews_needing_membership` shows inconclusive answers
that need a focused passage check. A completed gap check takes precedence,
including an abstention. The earlier explanation can inform the new check.
The earlier checkpoint is retained. For up to 150 selected entries,
`held_entries` groups IDs and lemmas by reason.

Deploy the web and processing images together before applying this version.
`new_editor_cards` counts additional entries going to **Review → Book references**.
For unresolved readings with usable context the promoter queues one form
on one page, including up to four excerpts. Existing pending or deferred work
takes precedence. An uncertain membership check may go directly to an editor.
Explicit membership rejections stay closed. An editor can supersede an old
example removal for membership on a dedicated card. Approval retains the
history and leaves the rejected example unpublished. Changes to the text,
identity, definitions, history or selected excerpts invalidate the card.
A pending card alone never makes the entry count as linked.

`first_links_ready` counts entries receiving a book link. `set_aside_ready`
reports people, organizations and title-only uses separately. Those labels
require exclusive use across all hits. They move the entry to a separate
filter and retain the underlying data. Kept entries, notes and explicit
label clears are protected. `held` includes unresolved identities and
insufficient evidence. These entries can remain visible. Run the plan with
`--details` to inspect their IDs and reasons. No raw hit is sufficient by
itself to credit a book.

### Finish dictionary cleanup on the server

For an existing dictionary with the saved `gaps_v1` workspace, run

```bash
./process.sh dictionary-finish --confirm --reuse gaps_v1 --model openai/gpt-6.2-sol
```

Keep the workspace on restart. You can change `--model` for unfinished work. Omit `--reuse gaps_v1` to
skip first-link work. Omit `--model` to run offline, applying only validated
local repairs and any requested saved first-link decisions. The default is
two workers. Use `--workers 1` to reduce peak memory.

1. With `--reuse`, first-link recovery uses current gap, identity and
   context decisions in that workspace. With a model, it checks outstanding
   membership questions that have usable evidence. Existing editor cards
   stay in the review queue. It skips manual-only entries without book history.
2. The offline promoter verifies dictionary-wide repairs and takes a backup
   before applying each batch of changes. If a saved example quotes a unique
   inflection of the same noun or verb, it can correct the indexed form while
   retaining the quotation and archiving the old record. Two plausible
   forms, a conflicting reading or protected evidence prevent this repair.
3. With a model selected, the read-only worker asks about competing grammatical
   readings of one occurrence, missing homograph definitions with evidence,
   and possible duplicate expressions with matching glosses but different
   explanations. Entry information and source passages go to the provider.
   The SQLite file stays on the server. The worker saves decisions including
   abstentions under `processing/audits/dictionary-review/checks` by model
   and evidence revision. On restart, the worker also looks up checks from
   previous reviewers, including checkpoints saved before model switching
   was supported. It preserves the original reviewer for each result.
4. The network-disabled promoter reconstructs the proposals, verifies exact
   quotations for occurrence and definition decisions, and checks that the
   chosen reading already owns the disputed occurrence. It records rejected
   competing claims to prevent automatic recovery of the same mistake. A
   proposed gloss is skipped if it would invalidate existing citations.
   Grouping retains both entry IDs. Each write stage commits separately.
   An error rolls back that stage. Restart with the same command.
5. The final scan checks database integrity, foreign keys and remaining
   automatic repairs. A lost last citation triggers a targeted search before the
   next dictionary scan. The recovery list survives interruption in
   `dictionary-recovery/pending.json` under the selected workspace.
   Recovery checks only those entries that are still unlinked and unchanged
   in identity. It excludes discarded pages and pages claimed by another
   reading. The workflow allows up to six iterations including recovery. The short result reports `held` separately from `not_from_book`.
   A shared translation can be legitimate. A word without a verified page
   remains unlinked even when the textbook contains its aspect partner.

The detailed report is in `$DATA_ROOT/processing/audits/dictionary-review/latest.json`.
The adjacent `history/` directory keeps the reports of review rounds that
changed data. The terminal also prints the backup paths for earlier stages.
Use the read-only preview below to inspect offline proposals separately.

### Capture a release baseline

Run `./process.sh dictionary-baseline` after building the processing image.
The network-disabled rehearsal container reads one SQLite snapshot and checks
integrity and foreign keys. It has no live write mount, model calls or approval
step. The command prints a summary. Keep the detailed JSON on the server under
`$DATA_ROOT/processing/audits/dictionary-baseline/<UTC timestamp>.json`.
The printed path starts with `/work`, which maps to `$DATA_ROOT/processing`.
Reports can contain textbook excerpts. Each run creates a separate file.

| Report section | Interpretation |
| --- | --- |
| Dictionary | Proposed repairs and held evidence from the dictionary audit, plus counts of repeated active meanings, examples and patterns. Counts of findings can overlap. |
| Gaps | Entries still visible after excluding every book. The private report includes the IDs, original filter categories and lexical groupings. Missing provenance alone cannot prove manual creation. |
| Relationships | Counts by type and by issue, with one sample per issue. Inspect affected row IDs and both sense IDs before changing anything. A duplicate group of two reports two affected rows. |
| Reciprocal aspects | Compare partners with reciprocal OpenRussian declarations if available. Missing support calls for inspection. Opposite verb aspects alone cannot establish lexical equivalence. |
| Families | Count visible members, check singleton exclusion from the catalogue and flag unusual member types or prefix branches. Several prefixes can be legitimate. |
| Pronunciations | Count verification states, distinguish ё variants from other spelling differences and review disputed records. Stress placement still needs linguistic verification. |
| Queues | Report installed review queues separately from saved relationships. |

Record the revision and report path in the [release checklist](ROADMAP.md).
Repeat after a repair. Compare key sets in `gaps` and the private `fingerprints`
for visible IDs, citation keys, entry notes, provenance, origins and relationships.
Investigate unexpected changes before accepting the result. A clean integrity
check only establishes structural database health.

Manual edits, general relationship approvals and promotion check for circular
derivations and synonym/paronym conflicts at the same meaning scope. Symmetric
links retain their sense IDs when reversed. Use Paronyms for a reviewed synonym
replacement with Undo. New imports validate added links against the final graph.
Historical issues stay available for inspection. Dictionary finish reports
structural findings without scheduling extra model calls. The separate baseline
also checks the reference dump.

### Compare two baselines

Use the timestamped filename from the earlier run. For example, the first
M1 baseline can be compared on the same host with

```bash
./process.sh dictionary-baseline --compare-to 20261226T125033909474Z.json
```

The command makes a fresh offline scan, reads the earlier report and saves
a new one. The original and all processing checkpoints remain untouched.
The `comparison` section shows changed fingerprints, any missing comparisons,
and counts of entries entering or leaving the filter. `changed_gaps` counts
entries that stayed in the filter but changed category or other recorded
details. The private report lists the IDs. These checks cover the fields
listed above. They cannot establish that every translation is correct.

The terminal `focus` section shows up to 20 aspect pairs and 20 family flags,
50 repeated gloss groups per reason and 30 entry labels per held reason.
The private report keeps the complete findings.

- Aspect arrows point from the verb declaring its partner to that partner.
  The two fields separated by a slash give the corresponding sense IDs.
  An asterisk means the link applies to the entire entry. For pairs missing
  reciprocal declarations, `glossary pages` lists internal page IDs with
  an explicit bilingual verb pair. The private report includes the gloss.
  This extra evidence never approves, rejects or merges a relationship.
- Branch examples show the entry and prefix for each spelling. Trailing hyphens
  and case alone do not indicate conflicting prefixes. The ordered chains
  пре-по- and пре- + по- compare equal. The original spellings stay intact.
  С- and со- remain distinct. A new automatic proposal
  with a prefix but no branch, or a conflicting prefix in the same branch, goes
  to family review with the original suggestion. Editors can accept valid cases.
- Repeated gloss groups contain active senses of one entry. `identical_content`
  means all share the same gloss, description, tags, active patterns and paired
  examples. `partial_repeat` identifies matching subsets. Other groups differ
  in wording, tags or usage. The private `sense_comparison` lists every differing
  field, matching subsets and sense IDs used by relationships. Inspect any
  existing review history, pronunciations and relationships before merging.
- During new word and expression enrichment, identical teaching records in
  one proposal are inserted once. Tags, patterns and examples can be reordered.
  Relationship suggestions follow the retained sense. A shared translation alone
  leaves distinct records intact. `exact_sense_repeats_skipped` in the enrichment
  statistics counts the extra copies avoided. Existing live senses are unchanged.

### Check the whole dictionary after an upgrade

Run this on the server with the current web and processing images. It includes
the comparative repair described below. No model, OCR import or workspace
restart is required.

```bash
./process.sh dictionary-audit
./process.sh dictionary-audit --confirm
```

The first command previews. The second takes a verified SQLite backup when
there is work, applies the repairs in one transaction and scans again. It
rolls back if another writer changed the dictionary, an unrelated reference
changed, any automatic repair remains, or a database integrity check fails.
The report counts distinct entry, page and surface combinations. A book
link survives as long as it has another valid witness. Compare
`not_from_book_before` and `not_from_book_after` to see the filter effect.

The scan includes current entries across all books, even entries with
confirmed references. It checks word forms, expression components, active
senses, examples, patterns, and citations against the original page. It
can retire a reference to a different dictionary word, a fragment like
по in по-русски, or a clear grammatical conflict with a separately credited
reading on the same page. Component repairs require one existing matching
word and a literal match in the expression. Original imports and model
checkpoints remain intact. Stored forms that conflict with a headword
remain available for inspection and are excluded from inflection lookup.

Use `./process.sh dictionary-audit --compact` for a grouped list of open
findings. Add `--confirm` to apply verified repairs and see the remaining
findings after verification. In `open_by_lemma`, numbers before grammatical
labels are entry IDs and page numbers are database page IDs. Shared
translations alone never trigger a merge. A single spelling claimed by
multiple entries includes a short window from the original page.

The audit and post-import book screen can group a multiword expression
filed under OTHER with its sole classified twin. Both spellings and the
complete sets of active meanings must agree. Different descriptions require
separate review except for seven fixed readings in
`processing/expression_identity.py`. These require exactly one matching gloss
on each side and a specified grammatical label. The reciprocal pronouns
друг друга and друг с другом each have their own rule. The other five are
в свободное время, к сожалению, может быть, по телевизору and с удовольствием.
For an existing valid duplicate link, the target must
still cover every source meaning. Removed senses, a reviewed or annotated
source, a name label or a conflicting group prevent new automatic grouping. The report lists new links in
`expression_groups`. A link keeps both IDs, all senses and the original
page ownership. It can be undone through the existing lexical grouping
workflow. The audit rechecks the senses before treating a pair as a single
destination for another citation. A matching translation on two ordinary
words such as ещё never qualifies.

Enrichment processes classified expressions before generic proposals for
the same spelling. It reuses an unambiguous classified entry only when it
covers every incoming gloss. Older staged batches can be read unchanged.

Unstressed pronunciation groups like мой_друг and моя_комната are read
as separate words when the local dictionary confirms agreement. The
reader used for matching preserves original offsets. It leaves unrelated
identifiers like ток_макс intact. It also recognizes an agreeing group
followed by a place name (Вот_наша_столица_Москва) and historical съ before
an instrumental pronoun (съ тобой). Stored OCR and prior checks stay unchanged.

The audit recognizes direct participles and two-word verbal expressions
with an inverted noun or себя, such as идёт речь and себя чувствовала.
For принимать решение and принимать меры it recognizes finite passive
forms when the subject and verb agree, as in принимаются решения. Other
reflexive verbs cannot be substituted by dropping -ся. Pronoun and aspect
substitutions still count as different expressions.
When a single passage supports a unique existing destination, the audit
can retire the old reference and record an exact witness on that entry.
It skips protected sources and disputed destinations. The report includes
these transfers in both `retire_reference` and `reassigned_references`.
The `new_witnesses` count includes each new verified quotation.
A repeated expression needs one unambiguous verbatim passage. If a
different verb or pronoun points to an absent entry, the audit can retire
that citation only with independent literal evidence for the original
expression on another page of the same book. This includes earlier repairs
that still have published membership and a unique, literal occurrence.
`expression_changes` reports
the retained page or the destination entry. No new expression is invented.

When an expression loses its last citation to a different expression,
`replacement_search` checks all books for independent evidence. It also
covers losses from an earlier audit. The original disputed page is excluded.
The report lists page IDs for a `replacement`, marks plausible hits that
failed validation as `held`, and reports `no_match` otherwise. For instance,
писали диктант supports писать диктант. Напишите диктант belongs to
написать диктант.

For equivalent quantity senses, `quantity_citations` shows the saved proof,
reason and outcome when an adverb citation depends on the old meaning list.
The audit checks the specific occurrence in the original page. A clear use
gets independent evidence for the adverb or numeral. An inconclusive
machine decision stays in history and goes to membership review under
the revised meanings. This can leave an entry without a confirmed link.
Protected or conflicting proof holds the merge. Standalone adverb repair
continues to defer these cases to the full audit.

For word formation exercises like многоступенчатое (упаривание) =
много + ступеней, only the standalone много on the right can support
the numeral. The rule requires one standalone use and a noun whose
known readings all indicate genitive plural. The audit rechecks untouched
pending cards from earlier quantity consolidation against the original
machine proof, OCR and current review snapshot. `numeral_already_linked`
means the target already has that reference. `numeral` records a new
grammar witness. Conflicting decisions stay open. The same evidence
rule applies to future automatic association.

Ruslex puts price questions such as Сколько стоит билет? under сколько
(ADVB) and noun counts such as Сколько книг? or много людей under NUMR.
For repeated words the audit requires the saved passage to match the
original page at one location. It verifies the grammatical reading at
the original offset. Mixed uses, competing proofs and protected decisions
can prevent a transfer. A valid destination citation is reused. New book
association can use a single clear, undisputed occurrence when the
grammatical role has a unique owner. Short quotes are checked against
the full page when all uses agree.

A repeated instruction such as Прочитайте текст ещё раз supports the
adverb ещё. The audit can retire a competing automatic particle citation
when both entries claim the same single use. A passage with multiple uses
does not establish this reading. Number practice headed Сколько? may have
a line break before the table. It still requires two number and word pairs.

The first лучше in лучше поздно, чем никогда and лучше один раз увидеть,
чем сто раз услышать can refer to хорошо as an expression component.
`scanned.comparative_components` counts such cases when present. The
component gives no independent book credit to хорошо.

For сколько examples the translation must also support the destination
sense. A linked count example can move with its ID and provenance when
its automatic link hashes are current and the destination has exactly
one identical active pattern. Manual links and edited examples stay put.
The compact audit lists up to twelve planned transfers in
`grammar_changes` and shows unresolved cases in `grammar_sample`.

The audit can extend a saved excerpt to an adjacent missing word when
the text occurs verbatim once and the word has one matching analysis.
The action `extend_excerpt` leaves the entry, surface, page and count
unchanged. Protected examples, competing readings and separate sentences
stay on hold. A separate fallback for a verb table can quote the exact
printed paradigm, for example помог(-ла, -ли) Помоги(те)!. It requires a
unique past form immediately followed by the same imperative verified
in the stored sentence. The report lists changes under `excerpt_corrections`.
The compact report includes up to six `grammar_sample` rows.

### Separate dictionary meanings from the names in examples

Use the context to choose a sense. Keep the English equivalent useful in a
different sentence. For example, Ванделгос denotes Vandellòs. The expression
АЭС «Ванделгос» can be translated as Vandellòs nuclear power plant. A
reference to the plant alone cannot establish a confirmed use of the locality.

The offline dictionary audit flags possible industrial facility names in
single-word noun glosses (`facility_gloss`) and citations (`facility_reference`).
Inspect the exact text before deciding on a different place. The detector
covers a limited set of facility titles. A flagged name can be legitimate.

Only the specified Vandellòs correction can run automatically. It requires
a single, unchanged AI sense on an unlinked, unreviewed or follow-up entry
without notes or conflicting identity decisions. The audit updates its
meaning and description, marks the locality as geographical and preserves
the original IDs, examples, tags and model. It takes a backup before writing.
It updates the revision of previously current pending and deferred reference
cards in the same transaction. Reopen the queue after the update. Old
decisions and already stale cards stay unchanged. No citation is awarded.
Expect the origins fingerprint and geographical gap list to change if the
repair runs. The total number of gaps can remain unchanged.

New enrichment holds candidate facility glosses for review, preserving the
staged output. Promotion rechecks older prepared additions. The guard also
applies to automatic reference checks. A human can still decide a passage
from the [review inbox](REVIEW.md#skip-and-defer).

### Check citation boundaries

The audit flags a `clipped_surface` when a quotation cuts a word and
creates an apparent match, such as много from немного. New membership
checks and import promotion verify word boundaries against the source
even if the page also contains the standalone word elsewhere.

Citation matching reads superscript footnotes and pronunciation joins
without rewriting the original text or shifting offsets. The
`excluded_quantity_forms` count covers historical forms of мало and много
that remain stored but are excluded from search, citations and new stress
work. Use `--details` to see the spellings in `excluded_forms`.

Shared glosses, a single occurrence claimed by competing parts of speech,
missing evidence, and protected approvals can require judgment. The
`held` counts are findings, and one entry can have several. These findings
leave existing records in place. To see the individual records privately,
including IDs, page numbers, affected forms and reasons, run

```bash
(umask 077; ./process.sh dictionary-audit --details > "$HOME/ruslex-audit.json")
```

For new books the importer checks saved and fresh proposals before accepting
examples, components and senses. A single occurrence claimed for competing
grammatical readings is withheld during candidate review. Promotion rechecks
additions against the database, including older prepared workspaces, and stops
on a conflict. Every successful `book-finish` now runs the verified dictionary
cleanup after the final reference stage. Use `book-finish NAME --confirm --model PROVIDER/MODEL`
for additional ambiguity review. `RUSLEX_REFERENCE_MODEL` remains optional. A clean
automatic pass cannot establish every translation or resolve every homograph.

### Check comparative components and quantity senses

Ruslex distinguishes an adverb modifying a verb (мы мало общаемся)
from a quantifier governing a genitive noun (мало денег). The latter
uses the NUMR entry. In не менее the second word is менее. A comparative
relationship alone cannot give мало a book reference.

For an existing dictionary, preview one headword and apply the repair
with a verified backup. The command also accepts `--lemma много`.

```bash
./process.sh adverb-repair --lemma мало
./process.sh adverb-repair --lemma мало --confirm
```

This reconnects a mismatched comparative component to an existing
adverb and retires its incorrect references. It keeps raw provenance,
checkpoints and the independent references of the expression and its
actual component. A single unreviewed genitive quantity sense can move
to an empty NUMR entry with its original IDs, examples, patterns and
sense-specific relationships. When the numeral already has the equivalent
gloss and identical pattern, the repair can consolidate unreviewed content.
It keeps the source sense and pattern inactive, preserves example IDs and
updates matching pattern links. Conflicting dependencies or separate
sense-bound citations can block a move. Check `held` for unresolved conflicts.

The full audit also checks сколько. Ruslex uses ADVB for price questions
and NUMR for counts. Moving an example requires a supporting English cue,
a single established destination and no existing example-pattern link.
The operation requires no provider and repeats safely.

Future imports normalize the comparative components during enrichment,
including when replaying saved batches. Incompatible headwords cannot
prove membership. Conflicting quantity senses stay in their checkpoint
for review. On the entry's References page, **Matched** shows the form
even when there is no published example.

### Review the full exclusion list

Open **Review inbox → Book references → Not from a book** as an editor. This
uses the same list as `./process.sh book-gaps`, including entries without
a pending review. An unlinked entry may still come from a book. Search
by entry ID or lemma, choose a recorded passage and check the full page.
Use **Search all books** to include pages missing from the saved sources.
It checks the headword and saved inflections against OCR, including stress
variants. It never follows related words or sends text to AI.

- **Link to book** confirms the selected use even when the definition is
  missing. **Link as place** also marks a geographical noun. Confirm only a
  genuine place use, for example Владимир as a city. A personal name in a
  different passage gives no evidence for the city.
- A previous objection requires a separate override for that link. The
  earlier decision remains recorded. Linking does not publish an example.
- Use **Person only**, **Organization only** or **Title or brand only**
  after checking all uses. This sets the entire entry aside in the names
  filter without creating a book link. Keep mixed uses open. Entries with
  notes, labels, a cleared label, kept status or active lexical links cannot be
  set aside here.
- Planet names are outside this review. Without a matching recorded
  passage there is no approval action. A partial phrase, incorrect lemma
  or different grammatical reading needs a separate correction.

The **Passage queue** still handles individual book decisions and deferrals.
After the first confirmed link, an entry leaves the exclusion list. Any
open questions about other books remain in the passage queue.

### Reconcile book references by Russian inflection

Use this for the remaining gaps after association. The first pass is read-only and
works on core version 5 or later with the updated processing image.

```sh
./process.sh book-reconcile
./process.sh book-reconcile --entry-id 40 --entry-id 1582
./process.sh book-reconcile --list-missing-meanings
./process.sh book-reconcile --all-books
```

The default scope searches all saved books for ungrouped vocabulary with
recorded history and no confirmed source. The wider `--all-books` scope also
checks missing associations for partially referenced entries and visible
entries without prior provenance. Both skip hidden entries and names set
aside. Use `--compact` for counts and automatic proposals. Repeat entry IDs to
limit either scope and print the matching pages and excerpts. Preview output
may contain private textbook text.

The search indexes headwords, current saved inflections and known pymorphy3
paradigms, including irregular and plural forms. It also checks imported and
derived surfaces on their original pages. It preserves case and stress in the
displayed OCR while matching capitalized and accented words. A possible е/ё
variant, a shared spelling or a generated form alone never proves membership.
For expressions the search compares consecutive tokens against the possible
forms at each position. For example, a search for рабочий день can find
рабочего дня. Recognized geographical entries can also match inflected place
names. Missing OCR, bad OCR, unrecognized morphology and discontinuous phrases
can still leave gaps.

- `entries_with_other_forms_only` counts entries with matches but no exact
  headword hit. It includes spelling variants and recorded surfaces.
- `entries_without_hits` counts entries with no located spelling in the scan.
  It does not establish absence from the original printed books.
- `entry_book_pairs_for_review` counts unresolved entry and book combinations.
  A single combination may have many candidate pages and forms.
- `proposed_references` lists automatic approvals. A full bilingual glossary
  row must have a unique translation match. Paired infinitives require a
  saved aspect link and the exact stored translation for the proposed verb.
  A cited partner can support a row previously dismissed for lacking an
  example. A paraphrased gloss still requires review.
- An excerpt for another word cannot establish an expression's meaning.
  Core version 9 archives previous automatic expression inferences and
  keeps the original examples. Run the wider scan to stage missing pairs
  again. Identical competing expressions need an editor.
- In an unrestricted `--all-books` scan, `filter_before_apply` reproduces
  default vocabulary after excluding every book, including normal grouping.
  Its breakdown counts each displayed entry once. A pending card takes
  priority over source history and missing meanings. Run another preview
  after applying changes to check the new count.
  `scanned_without_any_confirmed_book` covers ungrouped scan targets.
  `already_sourced_without_additional_hits` counts entries already found
  in some books with no matches in their remaining books.
- `entries_by_outcome` counts each entry once. `match_counts` may count
  multiple forms on one page. Alphabet and syllable drills are filtered
  locally. A separate usable occurrence on the same page is still considered.
- `structured_matches` identifies grammar tables and paired verb rows.
  Table structure helps prioritize review. A conjugation or declension
  heading alone cannot confirm an entry.
- `unmatched_entries` lists entries without any confirmed book or match in
  the full corpus. Wider scans can also count entries with no hits in their
  remaining books. Those partially sourced entries stay out of this list.
- `lexical_enrichment` separates missing, inactive and empty senses from
  inadequate context. It groups these entries by current review status, source
  history and links to expressions or participles. A link describes the current
  dictionary and cannot establish when a word was created. For example, an
  expression can introduce a component after the vocabulary selection is
  frozen. Use `--list-missing-meanings` for the complete list. An entry blocked
  by a prior decision can also lack senses. Check `by_outcome` for this overlap.
- `entries_with_mixed_script_hits` counts entries located using normalized
  Russian spellings. See [Russian spelling cleanup](WORD_FORMS.md#mixed-latin-and-cyrillic-spellings)
  for the separate audit and repair of stored dictionary records.
- `sample` shows a few unresolved passages. Review the scope and proposals
  before confirming. The search does not call a model or read model credentials.

To publish just the supported glossary matches while postponing the manual
queue, use `--proofs-only`. Optionally repeat `--entry-id` to restrict the
scope. For example, after deploying core version 6 with no pending promotion,
check the witnesses before running the second command.

```sh
./process.sh book-reconcile --proofs-only --entry-id 2546 --entry-id 2550
./process.sh book-reconcile --proofs-only --entry-id 2546 --entry-id 2550 --confirm
```

This mode uses the same approval, prior-decision and backup checks as the
full scan. It skips morphology discovery and leaves candidate records and
no-hit labels unchanged. Existing cards for a newly confirmed book disappear
from the active inbox through its usual filtering.

Once core version 6 is deployed and there is no import awaiting promotion,
apply the chosen scope. The default and wider scopes are separate choices.

```sh
./process.sh book-reconcile --confirm
# Optional wider follow-up, after previewing --all-books
./process.sh book-reconcile --all-books --confirm
```

Confirmation backs up the lexicon before changes, applies the listed proofs
and stages unresolved passages. Rerunning an unchanged scope
preserves decisions and deferred work. A concurrent database change interrupts
staging. Preview again before retrying. No paid processing is repeated.

In **Review inbox → Book references**, editors see one question per entry
and book. Browse the candidate forms and pages, select the exact passage,
and approve only if it identifies the intended lexeme. Rejection covers
the displayed form on that page, including its other excerpts. Defer puts
the whole entry and book combination aside. Skip leaves it pending.
A confirmed passage removes the remaining alternatives for that book from
the inbox. Stale cards cannot be approved. Rescan the same scope after edits.
These decisions are independent of the contextual-example list.

**Dictionary → Filters → Books** includes pending or deferred matches and
entries with no hits at the last saved full scan. Adding pages invalidates
the no-hit label until the next full scan. With excluded books selected,
you can also exclude pending and deferred matches in those books. This option
only covers staged candidates, so it cannot certify that a word is absent.

### Audit the entries left after excluding all books

Run `./process.sh book-gaps` to reproduce the visible **Not from a book**
selection. It runs offline in the rehearsal container. For a comparison,
pass the filename from a recent processing backup in the backup directory.
Use the original context-meanings workspace to check saved decisions.

```sh
./process.sh book-gaps --meanings gaps_v1 --before before-stress-book-reference-review-YYYYMMDD-HHMMSS-ffffff.db
```

Both options are independent. The comparison counts changed entry/book pairs
across the dictionary separately from entries leaving or entering the filter.
A second book for an already linked entry cannot directly remove it from the
filter. The report includes category changes for entries still in the filter.
Changes since the backup can include other edits. Add `--details` for all
current entries, changed IDs and pairs. Only uncompressed processing backups
with the reference review schema are supported.

The staged counts compare eligible pairs across all books with the subset
whose entries are still in the filter. Eligibility does not guarantee
confirmation or imply a new AI call. The optional meaning review only checks
the missing-meaning group, using the existing checkpoint validation. An
out-of-scope entry may have editorial protections or an inactive sense.
A matching meaning proposal is still subject to identity review.
Historical checks in `other_unconfirmed_history` can overlap and may concern
older versions of a page. No entry is hidden or modified by this report.

### Optional model review of staged references

After confirming the offline scan, check only the remaining eligible pairs.
Use a dedicated audit name. A run writes checkpoints in the processing
workspace. Preview the proposed passages before applying.

```sh
./process.sh book-reference-review plan staged_refs_v1 --review-staged
./process.sh book-reference-review run staged_refs_v1 --review-staged \
  --model openai/gpt-6.2-sol --workers 2 --max-items 20
./process.sh book-reference-review plan staged_refs_v1 --review-staged
./process.sh book-reference-review apply staged_refs_v1 --review-staged --confirm
```

Repeat the run with the same name and scope to continue. Omit `--model` on
resume to use the last reviewer, or supply a different provider/model ID from
`./process.sh models` or `./process.sh antigravity models`. Existing results
keep their original model IDs. Only unfinished or changed evidence needs
new checks. The staged audit
can search beyond two pages for each unresolved entry and book, stopping
at the first positive witness. The item limit counts new checks. Add
`--compact` to omit the list of positive quotations. New positives require
an active sense ID. Old single-sense checkpoints remain reusable. Ambiguous
old decisions stay available for human review. Reuse requires an
unchanged entry, senses, page, review history and snapshot. The worker skips
deferred, previously checked or vetoed pages, and never calls a fallback.
Only high-confidence positive results with a validated quote add membership.
A definite rejection retires the corresponding candidate. Uncertainty
remains in **Review inbox → Book references**. For automatic review scoped
to future imports, see [Book automation](BOOK_AUTOMATION.md).

For staged positives the full plan shows the selected sense, part of speech,
and whether the entry already has a reviewed place label. New staged and
import reviews classify the quoted use separately. A person, title,
organization, unexplained component or conflict with a place label stays
in editor review. Older checkpoints keep their original fingerprints.
Explicit personal-name explanations trigger review even for older results.

To withhold an additional positive, repeat `--hold ENTRY_ID:PAGE_ID` using
the internal page ID from the plan. For example, if entry 42 on page ID 80
needs an editor, use the **same flags on both commands**.

```sh
./process.sh book-reference-review plan staged_refs_v1 --review-staged --hold 42:80
./process.sh book-reference-review apply staged_refs_v1 --review-staged --hold 42:80 --confirm
```

A plan saves no settings. A misspelled or stale hold stops the apply.
Holds count as uncertain. Applying preserves the original checkpoint and
keeps the passage in Book references while that entry and book remain
unconfirmed. Other books for the same entry can still be confirmed.
An alternative page that was skipped after the original positive can now
appear in `remaining_pairs`. Applying saved decisions needs no new AI call.
The staged apply report compares the visible count after excluding every
book before and after the transaction. Additional links for an entry already
in another book do not reduce that count.

## Review how names are used

After deploying core version 9, use the workspace containing your existing
identity audit. This pass has separate checkpoints and never edits senses,
notes, prior rejections or accepted examples. It reuses current identity
decisions before requesting additional name checks. Plan and apply work
offline. Run uses the requested model.

```sh
./process.sh identity-audit plan gaps_v1 --scope usage
./process.sh identity-audit run gaps_v1 --scope usage --model openai/gpt-6.2-sol --workers 2
./process.sh identity-audit plan gaps_v1 --scope usage --details
./process.sh identity-audit apply gaps_v1 --scope usage --confirm
./process.sh book-reconcile --all-books --compact
```

Use `--max-items 20` on run for a bounded trial. Repeat with the same
workspace to continue. Filter any step with repeated `--case entry-ID`
options. The short plan shows up to ten proposed names per category.
Details includes held decisions and the actual quotes. After applying,
confirm the wider scan to refresh the book review queue.

In **Dictionary → Filters → Names and vocabulary**, geography stays in
vocabulary. People, organizations, and titles or brands have separate
filters. Exclusive use requires full passage coverage, high confidence
and no protected editorial state. A new confirmed occurrence or changed
sense invalidates an exclusion. A geography tag can coexist with an
ordinary reading and cannot attach a book by itself. Planets are skipped.
To permanently exempt the current identity from this label pass, use
`./process.sh identity-audit clear gaps_v1 --scope usage --case entry-ID --confirm`
with its numeric ID. Rescan to refresh its pending references. Labels set
by earlier identity workflows retain their original undo commands.

## Recover senses from textbook context

Use this after promotion to investigate **unreviewed** or **followup** entries
with import or derived provenance, no confirmed book, and zero sense records.
Older vocabulary scans selected kept entries and IDs from the new-word
snapshot. Expression components and participles can be created later.
An empty entry can therefore be a component, a genuine gap, or a misidentified
word. The reference stage of a new book finish reports its missing-meaning
count. The optional recovery pass below searches the full corpus and requires
no repeat import, promotion, or quality audit.

~~~sh
./process.sh context-meanings plan gaps_v1
./process.sh context-meanings plan gaps_v1 --entry-id 1505 --details
./process.sh models
~~~

The offline plan includes proposals, quotes, page numbers, and separate
counts of senses and references. Use repeated `--entry-id` flags to limit
any command. `--details` on plan or status also shows private OCR windows
and excluded counts. Keep this output private.

The scanner looks for headwords and inflections in all saved pages. It
prefers different pages and structured material, retaining up to 12 passages
per entry. An explicit, uncontested bilingual infinitive row such as
`бежать – to run` can supply the translation directly. AI is optional.
If `remaining_ai_entries` is positive, use a full provider/model ID
from the list above for contextual disambiguation.

~~~sh
read -r -p 'Enter the full provider/model ID > ' REVIEW_MODEL
./process.sh context-meanings run gaps_v1 --model "$REVIEW_MODEL" --max-items 5
./process.sh context-meanings plan gaps_v1
./process.sh context-meanings run gaps_v1 --model "$REVIEW_MODEL" --workers 2
./process.sh context-meanings plan gaps_v1
~~~

Run uses the read-only worker and disables provider fallback. Each new
item is one entry, with one retry for an invalid answer. A limit applies to
new AI items only. Keep the name and scope to reuse unchanged checkpoints,
including abstentions, even if you choose another model.
The command also supports `background` and `status`. The audit stores
private results under `/work/NAME/context-meanings/`.

Check the proposed English glosses against the quoted Russian. Each accepted
sense requires high confidence and an exact source quotation containing the
matching form. Automated validation cannot guarantee semantic correctness.
An entry can have up to three supported senses. A separate positive membership
decision is required for publication. A historical AI objection about missing
definitions or examples may permit a meaning alone. The same restriction
applies to matches relying solely on imported or derived surfaces or е/ё
substitution. Conflicting or protected passages, prior human decisions,
and entries with existing or inactive senses are left alone. Unresolved
items retain their existing vocabulary review status.

With no promotion pending, apply the reviewed selection. Without entry IDs,
apply includes **all** currently eligible glossary and saved proposals in
this audit, even during a partial run.

~~~sh
# To accept selected entries only, append --entry-id for each chosen ID.
./process.sh context-meanings apply gaps_v1 --confirm
./process.sh context-meanings plan gaps_v1
./process.sh book-reconcile
~~~

Apply rechecks current inputs and ignores obsolete checkpoints, creates a
verified backup before changes, and inserts new senses with their origin in
one transaction. It can add one membership witness per supported entry and
book. It preserves review decisions, notes, existing examples and original
OCR. It creates no new usage examples or relations. No AI runs during apply.

### Inspect saved results and reconsider vocabulary lists

~~~sh
./process.sh context-meanings plan gaps_v1 --compact
./process.sh context-meanings plan gaps_v1 --compact --entry-id 1505 --entry-id 358
./process.sh context-meanings plan gaps_v1 --review-lists --details
~~~

These previews are offline. The compact report groups protected entries by
reason, lists abstentions and shows one line per proposed sense with its
quotation and publication status. Specifying IDs also shows reasons for
abstentions. The quotes are private. A list candidate takes precedence in
the breakdown if a different page was excluded for another reason.

The optional list pass considers only entries without a usable passage in
the ordinary pass. It requires an earlier machine rejection solely about
the format, a noun in a comma- or semicolon-separated list, matching known
noun analyses, and no competing headword for the surface. Names, competing
analyses, editor decisions and other objections stay excluded on that page.
The model must quote the item with neighbours and can abstain. Even a supported
meaning leaves the example rejection and book-membership block in place.

Use a full provider/model ID and the same scope flag throughout this
separate pass. Check the plan before applying. For example, to review one
entry while preserving the main audit, use the following commands.

~~~sh
./process.sh context-meanings run gaps_v1 --review-lists --entry-id 1341 --model "$REVIEW_MODEL"
./process.sh context-meanings plan gaps_v1 --review-lists --entry-id 1341
./process.sh context-meanings apply gaps_v1 --review-lists --entry-id 1341 --confirm
~~~

The list pass has separate checkpoints in `/work/NAME/context-meaning-lists/`.
Omitting `--review-lists` selects the ordinary audit, including for apply.

## Lexical identity and rejection audit

Deploy core version 7 before using this audit. Use the name of your earlier
context-meanings workspace in place of `gaps_v1`. Current saved decisions are
read as background. The new checks are separate and leave old results intact.
A different original name works too. With no context manifest the identity audit
runs without those proposals. Check the predicted workload before calling the model.

```bash
./process.sh identity-audit status gaps_v1 --scope rejects
./process.sh identity-audit status gaps_v1 --scope geography
./process.sh identity-audit status gaps_v1
REVIEW_MODEL=openai/gpt-6.2-sol
./process.sh identity-audit run gaps_v1 --scope rejects --model "$REVIEW_MODEL" --workers 2
./process.sh identity-audit plan gaps_v1 --scope rejects
./process.sh identity-audit run gaps_v1 --scope geography --model "$REVIEW_MODEL" --workers 2
./process.sh identity-audit plan gaps_v1 --scope geography
./process.sh identity-audit run gaps_v1 --model "$REVIEW_MODEL" --workers 2
./process.sh identity-audit plan gaps_v1
```

- `rejects` checks manual OCR exclusions from the web and CLI, recoverable
  vocabulary and sense deletions (including previously hidden entries), and
  rejected textbook references. The selected model sees relevant excerpts and comparable
  admissions where available. Private editor notes and reviewer IDs stay local.
  Look for `reconsider`. Use `--details` to include upheld items and source text.
  Unmatched cases stay at `no_context`. This scope cannot write any decisions.
  It excludes unrelated queues such as paronyms and relationship suggestions.
- `geography` checks likely place entries, including ones with existing meanings,
  and missing geographical nouns from prior automated exclusions. Explicit
  admission adds a new entry with an AI-labelled meaning and a checked occurrence.
  The original OCR exclusion stays in history. No previous human deletion is
  undone. A place can retain an earlier page veto even after classification.
- The default `entries` includes the same geographical checks, unresolved names,
  gaps, competing lemmas, questionable grammatical identities and selected
  earlier glosses. Unchanged place results are reused. For new OCR imports
  the first-pass classifier now separates people and pure organization labels,
  admits supported geographical nouns and distinguishes modern деньги from
  the coin деньга. Old saved batches keep their original decisions.
- An audit can inspect up to 16 raw excerpts per case, using stored and generated
  forms. Name-only separation requires full coverage. Cases with a human conflict,
  uncertain identity, or a competing POS can have no permitted actions. An
  alternative reference requires an existing target, an exact headword in
  context and an active meaning. Applying it preserves the original entry.
  The audit never merges entries or rewrites an existing definition or POS.
- `run` uses the specified model, without fallback. Add `--max-items 5`
  to sample, then repeat without the limit. Reports and original quotations
  are private. `status` gives counts. `plan` shows decisions and proposed actions.
  A changed case requires a fresh check. Use the same audit name and scope to
  resume. Stop other writers and finish import promotion before applying.

To inspect one case, substitute a case from your plan. Apply only after
checking its exact book, printed page, quote, meaning and actions. Several
`--case` arguments can share one transaction and backup.

```bash
./process.sh identity-audit plan gaps_v1 --case entry-4826 --details
./process.sh identity-audit apply gaps_v1 --case entry-4826 --confirm
```

For a batch of label changes alone, inspect the complete plan in the same
scope, then pass its nonempty `labels_token` to `apply`. This excludes every
case that would also add a word, definition or reference. A changed batch
invalidates the token. Clearing a label leaves any separately accepted content
in place. The following commands illustrate these independent operations.

```bash
./process.sh identity-audit apply gaps_v1 --labels-token "$REVIEWED_TOKEN" --confirm
./process.sh identity-audit clear gaps_v1 --case entry-1163 --confirm
```

Keep the separate `context-meanings` plan selective. Check `--compact` again
after corrections, then use repeated `--entry-id` for reviewed proposals.
Avoid applying disputed old meanings. Review the separate list-only plan for
vocabulary such as ботинок. Finally run `./process.sh book-reconcile` and
`./process.sh book-references` to inspect remaining coverage.

### Reuse saved identity and meaning reviews (core version 8)

Run this after deploying the core upgrade and finishing any unpromoted imports.
The cleanup is offline. It reads the existing audit directory and current
database. It never launches an AI worker, edits an audit file, changes an
existing definition or transfers a page by spelling. Keep the original audit
name. For example, if the saved identity and context reviews live in gaps_v1,
start with

```bash
./process.sh identity-cleanup plan gaps_v1
```

The plan lists supported readings that cannot safely be applied under
`context_holds`, with the reason for each hold. A supported reading cannot
fall back to dependent component grouping if its grammatical correction is
blocked. Grammar proposals list each target. `reuse` links an existing entry
with a matching active meaning and confirmed book association without adding
another page. `add_reference` proposes a witness for a matching sense.
`add_meaning` adds a sense, creating its target if necessary. An unresolved
reading holds the whole grammatical split for review.

The automatic token covers the exact proposed non-manual batch. Inspect the
grouped IDs and proposed changes. For the reasons and OCR excerpts for one
proposal, use its case key from this plan. For example, if entry-1505 is listed,
run

```bash
./process.sh identity-cleanup plan gaps_v1 --case entry-1505
```

The automatic plan can include the following changes.

- Reuse supported context meanings and independently validated witnesses.
  Keep meanings without references when a passage supports only the meaning.
  An exact quotation and a compatible grammatical reading are required for
  splitting a supported ambiguous entry. This never globally replaces its POS.
  For сколько, new OCR imports offer both ADVB (price) and NUMR (count).
  Cleanup can reuse an existing ADVB reading for “how much” in a price
  question. It holds missing or conflicting readings for review. An uncertain
  identity audit still blocks automatic changes.
- Set aside exclusively personal names. Put organization candidates into
  Review inbox → Vocabulary → Follow-up. An old automatic organization label
  from this audit may be reopened. Planets are skipped. For a mixed place
  name only the validated passage can qualify, with a matching existing sense.
- Group confirmed duplicates, corrected spellings and dependent components or
  participles. Both original URLs and records survive. Search filters are
  evaluated before grouping, so an entry-only book association stays with its
  actual owner. Use **Grouped entries and dependent forms** or **All entries**
  to see the originals. A newly supported dependent word reappears automatically.
  A conflicting spelling or POS edit invalidates an old group.

Apply either selected proposals with repeated `--case` or the reviewed
nonempty automatic token. The token changes when the automatic plan changes.

```bash
read -r -p 'Reviewed automatic_token: ' token
[ -n "$token" ] && ./process.sh identity-cleanup apply gaps_v1 --token "$token" --confirm
```

Manual rejections are excluded from the token. Inspect the `explicit_only`
list first. Only high-confidence reconsiderations of whole entries with a
matching recovery snapshot qualify. A selected case or a plan with `--details`
shows the saved quote and the `original` record with its ID, POS, entry type,
meanings, prior status, notes flag and current ID or lemma/POS conflicts.
A restoration brings back those original data. The AI reason can suggest a
different spelling or reading, but it cannot rewrite the snapshot. Skip
conflicts and check mixed uses separately. Apply still rechecks dependencies
and related records. The following illustrates one restoration,
only if that exact case is listed and the cited usage and original identity
are correct. Repeat `--case` for several approved restorations in one transaction.
If reviewing geographic rejections, do this before changing the comparison
entries. Re-plan after each write.

```bash
./process.sh identity-cleanup plan gaps_v1 --case undo-10
# Only after explicitly approving the restoration
./process.sh identity-cleanup apply gaps_v1 --case undo-10 --confirm
```

Restoration uses the original IDs, history and dependency checks. Old page
claims remain in the recovery snapshot and become private leads. Previously
rejected checks stay rejected. Reconciliation can then find eligible passages.
Manual exclusions of individual OCR forms, senses and page rejections cannot
be reversed by this command. A conflict rolls the entire write back.
Every write requires confirmation and creates a checked database backup.

```bash
./process.sh identity-cleanup plan gaps_v1
./process.sh book-reconcile
./process.sh book-references
```

To remove only a grouping, use the source case, for example
`./process.sh identity-cleanup clear gaps_v1 --case entry-6 --confirm`.
This leaves definitions, references, labels, restored words and IDs untouched.
Clearing a grouping does not blacklist it from later explicit cleanup plans.

### Reuse a saved place quotation after restoration

The contextual meaning prompt accepts geographic uses of lowercase dictionary
keys. Existing abstentions stay checkpointed. If a restored noun lacks a
meaning and a previous high-confidence reconsideration quoted its use as a
place, supply a reviewed English name with `--restored-place`. Use the
recovery event (10 for `undo-10`), original lemma and English gloss. Repeat
the option for a batch.

```bash
places=(--restored-place '10:омск:Omsk')
./process.sh identity-cleanup plan gaps_v1 "${places[@]}"
# Check every gloss and quote, including mixed names, before approval.
read -r -p 'Paste the approved review_token here ' token
[ -n "$token" ] && ./process.sh identity-cleanup apply gaps_v1 "${places[@]}" --token "$token" --confirm
```

The offline preview matches a saved quote against the current book, printed
page, form and original OCR. Blocked or ambiguous matches stay held. Check
that each quote demonstrates the intended place, especially for names that
also identify people, brands or titles. Remove any doubtful selection and
preview again. The token covers the proposed glosses and evidence. Apply
adds one meaning and one membership witness per approved entry. It leaves
other pages, name labels, examples, previous decisions and AI checkpoints
alone. Neither step calls a model. **Names and vocabulary → Geographical
names** includes reviewed place witnesses while their sources and senses
remain current. A geographical reading of Владимир does not confirm any
other page where the name refers to a person.

### Future book imports

Continue using the existing book-run and book-finish commands. There is no
mandatory second identity audit. The form classifier compares contrasting OCR
contexts and receives competing grammatical readings. Personal names can be
excluded. Organization-only cases go to OCR review. Manual removals remain
protected. New enrichment snapshots can use pending OCR contexts before page
verification. A held new identity keeps its source and checkpoint for review
without publishing an invented sense. The existing page check examines each
form in context, including repeated uses on one page, and can retain a single
disambiguating excerpt. It does not claim a token-by-token frequency count.

The final reference stage checks dependent entries scoped to the imported
book and reports `lexical_groups`. It runs under the same backup, transaction
and completion receipt. Older finished imports do not reopen. An unresolved
homograph, missing witness or conflicted correction still requires judgment.
