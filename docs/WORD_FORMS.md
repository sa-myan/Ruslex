# Russian word forms: deterministic paradigms, not fabricated stress

Ruslex now distinguishes three different layers:

1. **Headword** — one canonical lexeme `lemma + POS`, optionally with
   independently verified stressed spelling in `lexeme_pronunciations`.
2. **Morphological paradigm** — normalized inflected spellings and grammatical
   tags from `pymorphy3`, stored in `lexeme_forms`, indexed for reverse lookup.
3. **Attestations** — actual surface spellings and their contexts/pages from
   imported books (`lexeme_pages` and `surface_pages`). Generated forms are
   **not** presented as evidence that a textbook contains them.

Abbreviations are distinct from words. A small known set of lexicalized,
inflecting abbreviations (such as `вуз`) can have generated paradigms;
ordinary initialisms such as `МГУ` have no automatically invented inflection.

This is intentionally not a full stress dictionary of every conjugated form.
We never invent inflection stress. `ё` is retained as emitted by the
morphological analyzer, and the original headword stress remains separate.
Verified irregular forms or inflected stress could be a later sourced layer.

## Safe first installation

In an isolated feature-branch worktree on the VPS, run:

~~~sh
sh scripts/verify_book_pipeline.sh
~~~

This performs offline regressions, builds separately tagged web and processing
images, creates a consistent **disposable** copy of the live database, migrates
that copy, generates forms with the actual installed `pymorphy3`, repeats the
backfill to check idempotence, then executes Django smoke tests against the
migrated copy. It does **not** change production data or restart the website.

Only after tests, PR review and a normal production web deployment:

~~~sh
./process.sh build
./process.sh forms plan
./process.sh forms rehearse
./manage.sh backup
./process.sh forms init --confirm
./process.sh forms backfill --confirm
./process.sh forms plan
./manage.sh health
~~~

The network-disabled promoter creates **additional** verified SQLite backups
before migration and backfill. The worker/rehearsal container receives read-only
access to the live lexicon. The migration is independent of Django's admin
database migrations.

Backfill deliberately abstains from:
- hidden (logically deleted) entries,
- uninflected categories and tokens,
- lexemes without a matching dictionary analysis,
- competing morphological paradigms that cannot safely be merged.

The plan lists expected headwords/forms and the skipped-reason counts. The
database schema uses source attribution (`pymorphy3` by default), a version
record, unique constraints, foreign keys and an index on folded form keys
(e/ё and stress folded for searching). Existing form records are never
automatically overwritten.

New lexemes promoted from a book receive their paradigms automatically,
**in the same guarded transaction**, once the form schema has been installed.

## Website behavior

Entry detail returns `word_forms`, and the entry page displays the
inflections with tags. Search accepts exact inflected spellings and finds
their corresponding lemmas, without suppressing direct lemma matches.
Older databases without the new table continue to work; the API returns
an empty forms array until migration.

Example: a search for `читаю` can find the lexeme `читать`, while page
references still distinguish where `читаю` was *actually encountered*.

## Search without a saved paradigm

The web app checks the saved form index and also analyzes a single Russian
word locally with pymorphy3. This covers words with missing or ambiguous
generated paradigms. It considers dictionary analyses with a compatible part
of speech. Exact headwords rank first, then inflection matches, then prefix,
substring and sense matches. All normal visibility and book filters apply.
Stress and case are optional, and й stays distinct from и even with old indexes.

- `давай` finds `давать`. Search never follows the aspect link to `дать`.
- `дай` finds `дать`.
- `кошек` finds `кошка`.

A form can have several valid analyses. A lookup never writes to the lexicon,
regenerates paradigms or supplies book evidence. Rebuild and deploy the web
image to install the analyzer. No data backfill is needed for search.

## Proofread pages against private PDFs

For an existing collection put the source ZIP outside the checkout, normally
at `~/ruslex-originals.zip`. Keep it private. Rebuild the processor and deploy
the matching reader. Run in tmux on the server.

```sh
./process.sh proofread --sample  # optional, cached preview only
./process.sh proofread           # full preview and one confirmation
```

The ZIP contains the originals and a UTF-8 `manifest.json`. For example,
one book in a version 1 manifest looks like this. Supply the actual SHA-256
of the PDF bytes. Each title must identify exactly one edition. First and
last are inclusive database PDF labels. The physical PDF index is one-based
and equals that label plus shift. Count is the physical length.

```json
{"version":1,"books":[{"title":"technical_book2","file":"book-2.pdf",
"first":3,"last":121,"shift":-2,"count":119,"sha256":"REPLACE_WITH_DIGEST"}]}
```

Each page sends OCR text and an image to the selected OpenCode model twice
by default, first for edits and then for a check including the proposed spans.
These are billable requests or consume subscription quota. The default is
`openai/gpt-6.3-astra` with one worker. An image-only challenge checks the
attachment on each pass. Run the same command to resume. Successful answers
are cached per source, page, prompt and model. A changed model needs new
checks. Use `--model provider/model` or `--workers 2` to override defaults.
Run `./process.sh proofread --preview --details` for all edits and findings
without a save prompt. It makes requests for any uncached work.

On resume the page counter starts at the beginning while the worker checks
its cache. The passes reused counter counts individual cached answers.
A failed verification leaves the first pass available. After bounded retries
an isolated malformed response marks the page `unverified` and processing
continues. That page contributes no edits. A later preview retries the missing
pass. Offline replay uses the failure record only to reproduce a skipped
page. Three consecutive unverified pages pause the run to limit wasted
requests. Image challenge failures after retries and infrastructure errors
still stop the run. A new book with unverified pages waits for a successful
retry before extraction.

Press Enter to stop. Type `SAVE READINGS` to replay the plan offline and
switch the reading index atomically. Changed pages, a different plan or a
competing activation invalidate the confirmation. Only convergent, exact,
non-overlapping edits passing the local filters are eligible. Misaligned,
uncertain and missing pages are skipped. Other findings can remain on pages
with accepted edits. Check the report before relying on the reading.
The image check cannot guarantee a perfect transcription.

The reader offers original OCR and corrected text where edits were saved.
Raw pages, quotes, dictionary records and previous decisions are unchanged.
The sense trial uses readings as hints while retaining literal evidence.
The report includes a limited check for previously present surface forms
that disappear. Recheck affected links and look for newly recovered words
before replacing any dictionary. This command does not rebuild the word list.

Under the host's DATA_ROOT, retain `processing/audits/proofread/` for cached
answers and plans, and back up `processing/status/proofread/` for activated
pages, prior indexes and the current `active.json`. A database-only backup
does not include these. To revert while no jobs are running, copy a known
prior index from `history/` to a temporary file next to `active.json` and
rename the copy over it. Retain all page records.

### New book imports

Opt in by placing `book.proof.pdf` beside `book.zip`, `book.json` or
`book.md` before `book-start` or `book-import`. Use a new title and edition
and ensure shifted OCR page numbers match physical PDF positions. This name
authorizes two Astra image requests per page plus possible retries, even when
a different vocabulary model is selected. The worker checks the PDF before
tokenization and activates eligible readings for the new edition without an
extra prompt. Uncertain alignment, mismatch or missing page text stops the
import. Promotion still requires its normal review. Ordinary PDFs and
directory imports do not trigger this processing.

## Clean existing OCR-derived entries

After rebuilding the processing image and deploying the matching web version,
run the following command in an interactive server terminal.

~~~sh
./process.sh ocr-cleanup
~~~

The network-disabled rehearsal takes a disposable SQLite snapshot of the
current dictionary, scans every stored page and checks dictionary fields
independently. It tries the proposed changes on the copy, checks integrity
and foreign keys, and repeats the scan to ensure the plan converges.

The worker then asks `openai/gpt-6.3-astra` about unresolved spellings in
short contexts. It groups repeated spellings, skips routine headings and
uses cached replies for unchanged inputs, prompts and models. Only the
worker has network access. Advice stays separate from the proposed writes.
If interrupted, repeat the same command to resume completed batches.
A failed advice call leaves the deterministic preview available.

Type `SAVE OCR` once to accept the rehearsed changes. Enter cancels and an
unrecognized answer prompts again. Noninteractive runs stop at preview.
The offline promoter reconstructs the selection, refuses a changed plan,
backs up the live database, checks for intervening writes and uses one
transaction. A failed integrity or repeat check rolls back the transaction.
The terminal prints the backup path. No changes means no backup or prompt.

- `--preview` always stops before saving.
- `--offline` skips model calls. Combine with `--preview --details` for a
  complete local preview, including held rows and exact witness spans.
- `--model PROVIDER/MODEL` selects a different model for advice.
- Reports live in `/work/audits/ocr-cleanup/` inside the processing
  containers, under `processing/audits/ocr-cleanup/` in DATA_ROOT on the host.
  `latest.json` contains the rehearsal, `advice.json` the last completed
  advice run, and revision-named files the plan and save receipt.
  Treat reports as private because they include excerpts.

An unreviewed spelling without independent content can link to a unique
modern noun when there is a whole-word witness on an associated page.
Examples include `домъ` → `дом` and `учёбник` → `учебник`. Original IDs,
historical spellings, decisions, quotations and generated paradigms remain
available. Standard entries show word-level relations and family memberships
through a link to the spelling that owns them. Edit those records there.
A new page association requires a literal span and respects prior objections.
An old spelling alone never creates a missing dictionary headword.

Only reviewed spelling rules may change eligible generated text. Paradigm
corrections also require a matching morphological analysis. Manual, reviewed
and ambiguous content, pronunciation sources and competing identities stay
in place. The report includes possible token overlaps for investigation.
A flagged page may contain a valid name, technical term or teaching exercise.
Inspect empty pages against the original before supplying replacement text.

New imports use the same reviewed readings during tokenization, canonical
word analysis and generation of learning material. The book association
stage checks imported variant evidence against the raw page. No extra
command is needed for these safeguards. Run the cleanup again for a legacy
database or for fresh advisory opinions after a model change.

## Check OCR quality across books

After rebuilding the processing image, run this from the server terminal.

~~~sh
./process.sh ocr-audit
~~~

This offline audit reads every stored page and checks for malformed stress,
damaged characters, broken words, unknown forms, older spellings, selected
agreement errors, repeated pages and gaps between physical page numbers.
Unfamiliar names and compounds have separate categories. The same text
checks run on selected pages during import. The Russian reader and vocabulary
intake use reviewed suggestions such as `Привёт` → `Приве́т` and supported
line joins. These suggestions never overwrite page text, repair stored
entries or substitute for a verbatim citation. Old page indexes and review
history stay intact. `lexical_matches` lists possible overlap with selected
Russian dictionary fields and excludes names and compounds flagged solely
because the analyzer did not recognize them.

For each attached original PDF whose checksum matches, the audit renders the
stored physical page number and runs Russian Tesseract locally, one page at
a time. It ignores stress and punctuation when comparing word sequences.
`same_words` is agreement between readings, not proof that the text is
perfect. `repeated_pdf_differences` summarizes recurring one-word conflicts
with two matching tokens on either side. Look at the printed page before
deciding which reading is right. Tables, reordered text, intentionally omitted
pages and pronunciation drills can all generate flags.

`original_unavailable` means the stored original is absent or cannot be
verified. Companion illustrations are insufficient for this check.
`check_page_alignment` means low word overlap or an unusually large passage.
`comparison_failed` records a failed page separately. Rerun the same command
to reuse completed pages and retry failures. `--text-only` skips rendering.

The latest full report and private PDF recognition cache are under
`/work/audits/ocr-quality/` inside the processing container. The report is
`latest.json` or `latest-text.json` for text-only runs. Each page has its
database ID, PDF and printed numbers, suggestions, flags and comparison.
The command makes no network requests or AI calls. Do not share the private
files publicly.

## Mixed Latin and Cyrillic spellings

The importer normalizes Russian tokens before extracting forms. The reader
displays Cyrillic vowels with combining stress marks while the original OCR
and verbatim evidence remain available for verification. For example, the last
character of `водá` is Latin U+00E1. Its corrected form is `вода́` with Cyrillic
U+0430 and combining U+0301. The stored headword is `вода`. The same rules
apply to pasted Russian text. English translations and independent Latin
terms in a Russian sentence are preserved.

After rebuilding the processing image, preview the dictionary repair.

~~~sh
./process.sh russian-cleanup --details
~~~

The scan checks text values in every user table in the live lexicon, including
escaped JSON strings. `database_before.by_column` separates page text from
copied evidence, current dictionary fields, other lexical text and history.
These are occurrence counts. The same printed word can be copied into many
saved excerpts. `lexical_origins` uses matching provenance hashes where
available. A spelling also found on a page is a clue, not proof of how it
entered a separate record. The scan never sends content to an AI service.

To trace a suspect quotation, use the database page ID from review-check.
This still scans the entire database.

~~~sh
./process.sh russian-cleanup --page 669 --quote 'клубни́ку со взбíтыми слíвками'
~~~

The `page_trace` section lists book, PDF and printed page numbers, the
exact match result, Unicode characters and the reader spelling. If the
original export is still under `/ocr`, the scanner also compares the complete
stored page with the exported Markdown, allowing for page-number offsets.
`identical_page` means the same text already appears in that export. A
missing file or different edition cannot establish which upstream step
introduced a character. In review-check, `source` identifies the model or
glossary supporting a meaning. `quote` preserves the exact evidence and
`reading` shows a suggested spelling when it differs.

Latin í (U+00ED), plain i (U+0069) and Cyrillic і (U+0456) are distinct.
For example, `взбíтыми слíвками` reads as `взби́тыми сли́вками`. A single
unaccented i or і inside a Russian word needs a unique known form before a
stored correction to и. Latin ý may represent either у or ы. The reader
can resolve `рýба` to `ры́ба`, but `слýшать` alone allows two real verbs.
`links_to_check` flags possible prior conversions where a saved reference
needs inspection. The command does not move links between meanings.

The default preview shows a sample. Use `--details` for all rows needing
attention. Only the designated Russian fields are eligible for a stored
repair. Earlier answers, citations, page text, private notes and translations
stay intact. OCR-only guesses such as ú remain outside the dictionary repair.
The reader uses the same supported readings for source pages, word cards
and reference excerpts. Neither an OCR guess nor a model citation establishes
a new membership on its own.

A separate set of reviewed phrases resolves spellings that need context.
For example, `Олимпíйские úгры` supports `Олимпийские игры` without supplying
a season. The readings for `ключú от кóмнаты` and `поздравлúтельные открýтки`
also require the whole phrase. The same token elsewhere remains independent.
The report counts all affected tokens under `normalized_with_context`,
including the second word of the postcard phrase. A zero remaining count
only measures mixed scripts. OCR can still contain Cyrillic spelling errors.

Context can cross wrapped lines and table cells. For example, `приéхали в Москвý`
gives `прие́хали в Москву́`, while `музéе Москвý` gives `музе́е Москвы́`. An
isolated `Москвý` remains ambiguous. Page traces list phrase readings under
`contextual_readings` separately from isolated token suggestions. Corrections
that would add letters, such as `искýстве` → `иску́сстве`, do not extend a
citation or shift subsequent offsets.

The audit separates recognized exercise fragments and historical spellings
from unknown tokens. The total equals `automatically_normalized_for_reading`
plus `preserved_verbatim` plus `remaining_mixed_tokens`. See
`preserved_by_reason` for the breakdown and `--details` for the excerpts.
The importer skips both halves of recognized syllable drills and blanks such
as `вýста...ка`. It never fills in the missing letter for the learner.
Historical cues such as ѣ and a final ъ help identify older uses of і.
These cues do not establish whether the printed book used that spelling.

Open **Suggested OCR readings** on the textbook page or expand the original
OCR below a corrected passage in reference review. The private
`russian-cleanup --details` output includes page numbers, exact surrounding
text and candidate spellings for the remaining ambiguous or unknown forms.
Use the printed source before making any correction to those forms.
The details may contain private text. The unresolved list is diagnostic only.
Check it for homographs, protected identities and ambiguous spellings.
The command never merges entries or reassigns references.

When the preview is satisfactory and no processing or unpromoted book workspace
depends on the current database, apply and verify.

~~~sh
./process.sh russian-cleanup --confirm
./process.sh russian-cleanup
~~~

Confirmation repeats the checks, creates a verified backup before changes and
uses a single transaction. The command checks database integrity and repeats
the automatic repair plan before committing. Only matching origin, review and example coverage
hashes are carried forward. Historical model checkpoints and source pages
remain unchanged, so original OCR counts persist even after a successful
repair. No model calls are made.
