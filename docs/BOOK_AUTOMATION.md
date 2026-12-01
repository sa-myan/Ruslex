# Low-friction complete book workflow (experimental branch)

This feature builds on **PR #11** and is not part of the existing production release. Do not merge or deploy until the user has finished the current manual review and approved the changes. The existing database is never replaced by the AI.

## New book

```sh
./process.sh book-start book3 --input /ocr/book3.zip --book 'Book Three' --offset 0
./process.sh book-run book3 --model 'provider/model' --verify-model 'provider/independent-model' --max-batches 1
./process.sh book-run book3
./process.sh book-status book3 --book 'Book Three'
./process.sh plan book3
./process.sh book-promote book3 --confirm
```

- `book-run` always includes source-form classification, missing word meanings, expressions, whole-book relationship proposals, productive construction mining, and conservative automatic fast-review triage. `--expressions` is now a compatibility flag; the actual scan is required.
- A second verifier is encouraged, especially for relationships. A model claiming high confidence cannot create a relationship without external corroboration.
- Automatic relationship insertion is limited to validated, reciprocal OpenRussian aspect-partner pairs with compatible verb aspects and independent model agreement. Other suggestions are recorded in `book_relationships_review.json` and *not* inserted.
- New simple entries may be marked kept **in the candidate only** if they are present on a book page, have an English meaning and translated example, and there is a unique clean matching OpenRussian headword pronunciation of compatible POS. Other entries remain unreviewed.
- Construction proposals are staged privately after the book itself is promoted (a separate backup-protected stage) and are not automatically published. Their existing human decisions are preserved.
- Stress/ё safe readings and inflection tables are populated by the existing promoter when available. Other pronunciation exceptions still follow the existing stress AI and human review paths. The queue no longer demands a second human approval for an already source-backed OpenRussian reading.
- The **book-status** stages identify whether all core extraction scans completed and expose outstanding exceptions. Pronunciation, inflected form stress and participle backfills are still separately reported as post-promotion processes; they must not be misrepresented as completed.

## Existing book — no OCR reimport

```sh
./process.sh book-retro book2_completion --book technical_book2
./process.sh book-run book2_completion --model 'provider/model' --verify-model 'provider/independent-model' --max-batches 1
./process.sh book-run book2_completion
./process.sh book-status book2_completion --book technical_book2
./process.sh plan book2_completion
./process.sh book-promote book2_completion --confirm
```

Retrospective workspaces copy the current live lexicon through the supported SQLite backup API. They reuse the previously imported book pages and do not rerun OCR, change existing notes, or overwrite established entries. If live content changes after workspace creation, the guarded promotion refuses; create a fresh workspace instead of bypassing the baseline check.

## Known remaining work before full no-friction production release

The end-to-end orchestration above is a **first implementation**, not a claim that all review types are unified. The following are not yet integrated into one review inbox and must be completed before this feature is called fully implemented:

- Meaning-specific relationship proposal review/approval within the website; currently exported as a JSON report.
- Automatic independent AI triage for unsupported stress/ё readings; the existing `stress ai-run` remains separate.
- Complete automatic participle, form-stress, and historical POS repair passes with conservative abstention rules.
- Unified exceptions UI for fast review, OCR forms, relationship review, construction review, and stress/ё review; including provenance and reversible decisions.
- A complete stage ledger that gates **all** optional schema features, not only the extraction stages.

Keep the original `docs/BOOK_PROCESSING.md` for the existing commands and safety requirements. These experimental commands must be tested with synthetic fixtures and disposable VPS copies before any merge or deployment.

## Post-promotion pronunciation automation

Post-promotion processing is deliberately split by security boundary. The networked worker only writes AI results to the private workspace; the offline promoter performs validated, backup-protected live writes. After `book-promote` finishes the normal source-backed aftercare, run:

```sh
./process.sh book-stress-run book3 --max-batches 1    # optional small first batch
./process.sh book-stress-run book3                   # resume, no repeated finished batches
./process.sh book-stress-plan book3                  # read-only preview
./process.sh book-stress-apply book3 --confirm       # source-backed unanimous results only
```

The models and book title are loaded from the original workspace settings. Use `--verify-model` in the initial `book-run` to enable consensus-based automatic stress selection. Without an independent verifier, all AI-selected ambiguous readings remain human exceptions. Suggestions without matching OpenRussian references are never automatically published. The final apply step also reruns safe inflected-form stress enrichment, since newly verified headword identities can unlock reference forms. The completion record makes this step safely resumable.

The public pronunciation review queue intentionally retains unresolved words until they have a verified or source-backed reading. The OCR review inbox now handles any imported `needs_review` records without requiring terminal approval IDs, but forms whose correct canonical lemma is missing from all proposed morphological options still need the existing manual repair workflow.
