# Consolidated repair plan

Status: implemented in the core repair branch; automated validation and release instructions are recorded in [CORE_REPAIR_RELEASE.md](CORE_REPAIR_RELEASE.md). Production migration and corpus AI audits run on the VPS after deployment. Updated 11 December 2026.

This plan supersedes the audit's recommendation for token/occurrence identities. The application will keep lexeme-level textbook evidence and suitable excerpts. It will not become a corpus annotation system.

## Delivery

**Release 1: one coordinated core repair.** Include the application fixes, a versioned cleanup migration, evidence cleanup, AI provenance, example-pattern coverage, permissions, and processing visibility. Implement in dependency order and test each part, then deliver one integrated release and one checklist. Long-running AI audits run after the schema/application upgrade and resume independently; their duration does not require additional app releases or prevent normal use.

**Source-media reader improvements are included in the same release.** Available ZIP/directory companion images and an original PDF can be attached through protected endpoints. Missing originals or ambiguous page matches remain unavailable.

Use the current Django/Svelte/SQLite architecture and existing on-demand workers. Keep deployment simple: a temporary maintenance window is acceptable for the core migration. No parallel preview deployment or new permanent queue/inference infrastructure is required.

## Release 1: agreed behavior

### 1. Keep useful lexeme-level evidence and remove false links

- Audit existing lexeme-page links against the actual saved page text and the entry's meanings. Use deterministic checks first and AI for contextual ambiguity.
- Keep links supported by a suitable contextual excerpt. Remove demonstrably wrong links such as the common noun **том** citing a person called **Том**, or possessive **её** citing the personal pronoun.
- When a page contains several readings, keep a matching excerpt for the relevant lexeme. There is no requirement to classify every token or assign every source use to a sense.
- Ambiguous links are excluded from displayed evidence/coverage until resolved. Their repair decision and previous state remain recoverable; uncertainty does not become a compulsory queue for the owner.
- Retain good entries, examples, manual notes, meanings, and IDs. Removing bad evidence does not delete the lexeme or rewrite its examples.
- Change new imports and manual form admission so a book-wide spelling decision no longer automatically proves every matching page. A new link needs contextual support.
- Record source hashes and rejection decisions so rerunning an unchanged audit cannot recreate a rejected link. Changed OCR or entry identity invalidates the relevant check.
- Count supported pages and evidence excerpts. Retire misleading token-frequency claims derived from ambiguous spelling aggregates. Raw source counts can remain diagnostic data with their unit stated explicitly.

This produces a useful vocabulary reference. It will not claim exact sense coverage or an exact count of resolved tokens.

### 2. Replace Hidden with deletion and guarded Undo

- Remove deleted entries from the active dictionary, direct entry routes, searches, selectors, relationships, constituents, review queues, exports, and vocabulary statistics, including privileged normal searches.
- Replace Hide/Hidden controls and filters with Delete and Undo. Apply the same rule to deleted constructions. Archived child records are also excluded from normal API responses and ordinary entry editing, with recovery through the relevant Undo history.
- Migrate existing hidden entries into recovery records, then remove their active dictionary rows and dependent links in a checked transaction. Preserve valid neighboring entries; deleting a constituent does not delete an otherwise valid expression automatically.
- Keep a recovery snapshot containing the removed record/dependent data and an attributed change record. Access is restricted to permitted Undo actions, not a second searchable dictionary of deleted entries.
- Keep recovery payloads and deleted-identity suppression metadata outside the SQL console's allowed tables/schema. Test direct queries and indirect reads through views. Keep the recovery write and deletion atomic in the lexicon database; no second live dictionary service is needed.
- Check suppression at import, enrichment, staging, and final promotion. Old batches must not resurrect an intentionally deleted identity. Explicit restoration can lift suppression.
- Reserve deleted IDs; new records must not reuse an old entry URL. Undo restores stable identities and refuses collisions or conflicting later edits instead of overwriting them.
- Original textbook text remains intact. Deletion removes the dictionary entity and its structured links; it does not erase that spelling from the original book.

### 3. Fix scoped relationships and unify review safeguards

- A meaning-specific paronym proposal can replace synonyms only in the matching meaning scope. Other meaning scopes remain intact.
- Preview exact affected meanings and links. Entry-wide or partly specified scope needs an explicit scope decision; it does not imply every sense is covered.
- Add tests for reversed directions, null scopes, independent meanings, repeated approval, stale text, and Undo conflicts.
- Consolidate snapshot validation, attributed decisions, and guarded Undo across paronym, generic relationship, meaning, evidence, and example reviews. Reuse sound existing code rather than introducing a second review engine.
- Show each aspect partner once, with its meaning mappings underneath. Preserve distinct mappings and prevent identical symmetric edges from being inserted twice.
- Add a normal relationship catalogue/filter, including paronyms. Browsing dictionary relationships does not require SQL permission.

### 4. Label AI content and make review leisurely

- Store origin independently from review state: AI, human, source-backed, or unknown legacy origin; separately track whether somebody reviewed it.
- Backfill known AI origin from saved batch/run records when a reliable match is available. Older material without trustworthy origin stays Unverified; never label it human-verified by assumption. Preserve manual notes as human material.
- Display compact labels, for example **AI** and **AI · reviewed**. A human check does not erase AI origin. A manual edit affects only the edited record.
- Provide an optional **Review when convenient** stream with Continue, Accept, Edit, Skip, and Undo, plus persistent position. No daily target, streak, overdue language, or mandatory growing backlog badge.
- Keep immediate conflicts/uncertain automatic changes distinct from optional proofreading. Labelled AI content can remain useful without requiring the owner to approve every sentence before using the app.
- Preserve model/run/source metadata when available without putting processing details into the normal learning flow.

### 5. Ensure examples cover saved usage patterns

The target is every active saved usage pattern having at least one suitable example in its own meaning. This concerns patterns such as **читать что?** and **читать кому?**, not every cell of an inflection table.

- Add a many-to-many example-pattern association, validated to the same active sense. One sentence can cover several patterns; several examples can cover one pattern.
- First audit existing examples for grammaticality, naturalness, translation, correct meaning, and which patterns they actually demonstrate. Preserve suitable examples and avoid unnecessary generation.
- Treat meaningful alternatives in a pattern explicitly. Do not mark an entire collection of alternatives covered because one example demonstrates only one alternative. Do not expand every possible vocabulary slot into an endless generation task.
- Generate a small number of examples only for genuine gaps. Prefer natural, concise sentences, with English translations and the target usage visible. Keep technical examples where the sense is technical.
- Use morphological checks where helpful and an AI review pass for semantic/naturalness checks. An AI critic is still AI, so generated content remains labelled accordingly.
- Additions may be saved after validation with their AI label; uncertain cases remain optional suggestions. Existing human examples and notes are not overwritten. Corrections/removals of existing examples are attributed and reversible.
- Let users see which pattern an example demonstrates and jump from a pattern to its examples. Distinguish automatically assessed coverage from human-reviewed coverage.
- Editing/archiving a pattern, meaning, or linked example invalidates the affected coverage check. Checkpoint by IDs plus content fingerprints; resumption does not duplicate examples or repeat completed unchanged work.
- Include this capability in both the current-dictionary audit and future book processing, rather than creating a one-off cleanup tool.

### 6. Highlight evidence through to the book page

- Highlight the attested surface form in excerpts, respecting word boundaries, capitalization, stress marks, and verified spelling variants. Inflected forms should work; do not highlight arbitrary stem substrings.
- Carry entry/page/surface/context information into the full-page link. After Markdown rendering, locate the supported excerpt, highlight the relevant text, and scroll it into view. Preserve the link back to the entry/review position.
- Match rendered text safely across Markdown emphasis/table nodes. Do not perform HTML string substitution or execute supplied regex/HTML. Do not globally equate **е** and **ё** where that changes identity.
- With repeated ambiguous spellings, use the supporting excerpt to locate the intended match. Highlighting is navigation, not a claim to have classified every token on the page.
- If source text changed or a match cannot be found, open the correct page and explain that the highlight could not be located. Do not silently jump to an unrelated match.

### 7. Protect drafts and preserve navigation

- Separate editable drafts from server snapshots. Saving a meaning, tag, relation, pronunciation, or identity cannot erase an unsaved note or another open draft.
- Preserve drafts across failed saves and page/review navigation, scoped to account and record. Make Save/Discard behavior clear, and clear private local drafts appropriately on logout. Do not put notes in URLs.
- Retain search query, book, range, type, POS, tags, pagination, reference selection, review category/queue/item, and return/scroll position through navigation and reloads.
- Use genuine links and intercept only unmodified primary-button clicks. Restore Ctrl/Cmd/Shift/middle-click behavior throughout the app.
- Keep fixed review actions and shortcuts. Shortcuts must not fire while typing in inputs, notes, or editable content.

### 8. Simplify lexical classification and retire legacy branches

- Establish one supported current schema and a versioned, idempotent upgrade path. Fresh installs use the current schema; historical snapshots exist as migration tests rather than permanent runtime modes.
- Consolidate duplicate triage implementations, obsolete compatibility exports/constants, scattered schema installers, and stale documentation after checking references and behavior. Initial candidates include the unused triage variant and old frontend API reexports.
- Normalize legacy lexical aliases such as INFN/VERB and PRON/NPRO where the identity is established, resolving collisions without losing notes, senses, source evidence, or relationship scope.
- Separate learner-facing lexical category from raw morphology. Infinitives, short forms, participles, gerunds, and substantivized adjectives need appropriate lexical/form handling; do not blindly relabel every adjective-like pronoun or delete valid short-only entries.
- Remove provably invalid duplicate/form headwords using merge/delete with recovery. Uncertain legacy content can be excluded from normal display without inventing a replacement identity.
- Update old URLs through redirects where useful, and remove dead UI modes/filters. Keep migration/restore tests and saved useful AI output.

### 9. Make processing state visible without exposing the worker

- Add a read-only Operations page for permitted users: task/audit, stage, run ID, completed/remaining, running/stopped/waiting/failed/completed state, last update, next retry, last error, and resumable next action.
- Distinguish scanned findings, staged proposals, approved decisions, saved relationships, and completed book aftercare. A scan finishing does not mean its proposals were saved in the dictionary.
- Workers publish a small sanitized status/log summary to a dedicated shared path mounted read-only by the web app. Do not mount the Docker socket, AI credentials, or the entire work directory into the web container.
- Reuse existing persistent logs, provider cooldowns, checkpoints, and CLI commands. Verify every AI path, including new evidence/example audits, uses the same limit recovery behavior.
- Handle quota waits, malformed/truncated output, context limits, cancellation, crashes, and stale input. Retry transient cases with bounds; reduce/split batches where appropriate. Preserve successful items and surface terminal failures rather than looping forever.
- Heartbeats are observations, not proof of liveness forever: stale/crashed jobs must become stopped/unknown accurately. A missing process must not display as running indefinitely.
- Make resumable jobs idempotent and prevent concurrent runs from applying the same work twice.

### 10. Finish presentation, abbreviations, permissions, and counts

- Show stable readable evidence excerpts, with raw OCR available deliberately. Remove duplicate source links and retain source hashes. Label supported pages/excerpts rather than ambiguous token totals.
- Give constructions stable URLs and reciprocal expression discovery; preserve the distinction between fixed phrases and productive schemas. Avoid showing identical constituent lemma and surface twice. Retain surrounding source context and consolidate near-duplicate AI examples conservatively.
- Fix initialism casing when accents are present. Add structured abbreviation expansion/reading information where applicable; keep abbreviation type independent of noun POS and retain lexicalized/dotted exceptions.
- Fix login return destinations, explicit permission-denied/sign-in messages, and authorized deep links when work mode is off. Work mode controls presentation; it is not the authorization boundary.
- Keep SQL access behind its independent explicit permission, on both page and API. Ordinary accounts, staff status, Reviewer, and Editor membership must not grant SQL access implicitly. Query-only permission does not grant editing. Recovery payloads are inaccessible even to the normal query console.
- Full textbooks keep their current permission restriction. Operations and private logs require a separate explicit viewing capability; do not turn an old pipeline-running permission into permission to execute work through the website.
- Reviewers can undo permitted review decisions; editors can recover permitted edits/deletions. Recovery checks current permissions and conflicting changes. Accounts losing permission lose API access immediately.
- Statistics exclude deleted entities and retired records from active totals. Label units/populations clearly and separate active vocabulary, supported source evidence, AI-labelled content, optional human review, and processing progress.

## Safe upgrade and cleanup

Internal execution order is schema/recovery foundation, shared mutation/query contracts, UI integration, then AI-backed cleanup. These are dependencies within Release 1, not four separate handoffs.

1. Inventory the deployed schema, unfinished workspaces, and active jobs. Build a dry-run migration/cleanup report with before/after counts and retained IDs. Determine provenance and pattern coverage from available records rather than guessing.
2. Rehearse migration and restore on disposable copies. Include a legacy snapshot, a current snapshot, deleted/hidden dependencies, duplicate POS identities, and partially completed audits. Check foreign keys, integrity, idempotence, stable IDs, and preservation of human notes.
3. Quiesce writers and promotions for the short maintenance window, take consistent backups, apply the checked migration once, deploy the matching app/worker versions, and run smoke checks before resuming writes. Preserve enough information for coordinated code/data rollback; an image rollback alone does not undo a data migration.
4. Keep completed unchanged AI batches. Rebase/rebuild candidates from the new baseline when necessary, translating known IDs and revalidating fingerprints. Explicitly report reusable versus stale results. Never bypass the existing stale-baseline protection to force an old candidate into live data.
5. Run current-dictionary evidence/example/provenance audits as resumable jobs. Automatic decisions follow the non-destructive policies above; uncertain findings can be reviewed leisurely. Supply concrete, tested start/status/resume/log commands with the implementation, rather than asking the owner to reconstruct commands.
6. Future book imports use these same validators, deletion suppression, provenance, and pattern-coverage checks. End with a clearly defined complete/awaiting optional review/blocked state.

No production cleanup or paid AI processing has occurred during implementation. Arbitrary historical workspace rebasing remains deliberately unsupported: the supplied upgrade only reuses a workspace whose live baseline and lexical identities still match. See the release guide for limits and commands.

## Included lower-priority source media

- Inventory which original PDFs and companion images actually exist. Import only available source material; report missing originals honestly.
- Serve images and original pages through permission-checked endpoints, with safe path handling and stable source IDs.
- Provide readable Markdown plus an original-page comparison view. Preserve original OCR separately from editorial corrections.
- Verify navigation, highlighting, and return position survive switching source views. Test image/PDF permission denial directly, not only through hidden controls.

## What the owner should check after Release 1

Use a temporary test entry for deletion and editing checks. The delivery will identify exact fixtures/pages and provide the tested update commands.

| Check | Expected result |
|---|---|
| Search **read**, apply a book/range/tag filter, open an entry, return, then reload | Filters, page, and useful position are retained |
| Ctrl/Cmd-click, middle-click, and normal-click entry/aspect/source links | Native new tabs work; ordinary navigation remains smooth |
| Type an unsaved note, save a meaning/tag/relation, then navigate and return | Draft survives; Save/Discard is clear; no silent loss |
| Open **читать** | Each aspect partner appears once, with distinct meaning mappings preserved; forms remain compact and participles expandable |
| Inspect **том** and possessive **её** evidence | Wrong-name/pronoun/alphabet links are removed; good excerpts remain |
| Follow an evidence link to the full textbook page | The intended form is highlighted and scrolled into view; returning preserves context |
| Inspect an entry with several usage patterns | Every assessed-covered pattern links to a suitable same-meaning example; uncovered/uncertain cases are honest |
| Run/interrupt/resume the example audit | Completed work is retained; no duplicate examples; model limits wait/resume gracefully |
| Browse AI content and optional review; skip, edit, and undo | AI labels stay accurate; review is resumable and does not demand completion |
| Delete the temporary entry | It disappears from search, direct URL, selectors, relations, review, and active counts |
| Undo deletion, then retry after creating a conflicting edit | Safe restoration works; conflicting restoration is blocked without overwriting data |
| Resume/import previously saved work containing the deleted identity | It stays deleted until explicitly restored |
| Approve a scoped paronym test with synonyms in two meanings | Only the chosen conflicting scope changes; Undo is correct |
| Change a proposed meaning before approving its old AI proposal | Stale approval is refused; the next action is clear |
| Visit Query/Operations/editor/book routes as anonymous and ordinary users | Restricted pages and APIs deny access; navigation exposes only available features |
| Visit Query as an Editor without query permission, then as a query-only user | Editor is denied; query-only user can read allowed data but cannot edit or read recovery payloads |
| Reload an authorized review/bookmark URL with work mode initially off | Correct page/access guidance appears rather than a false missing-page screen |
| Inspect Operations during a running task, a quota wait, and a stopped task | State, progress, last update, logs, and next action are accurate |
| Browse constructions and abbreviations | Stable construction links, useful examples, no redundant constituents, correct accent/casing and expansion |
| Compare dictionary/category/evidence counts before and after a temporary deletion | Active totals reconcile; deleted records are absent; units are stated clearly |
| Rehearse one small new-book import | Existing notes stay intact; evidence, forms, stress, expressions, constructions, relationships, examples, and aftercare use the unified workflow |

Automated checks cover the same invariants, plus permission revocation, indirect SQL recovery reads, malicious highlight input, Markdown boundaries, nullable/reversed relationship scope, repeated migrations, job failures, and restore conflicts. Run the existing Python, Django, Svelte, frontend-test, and build checks, adding focused regression cases for behavior that changes. Perform desktop and portrait browser checks before declaring the release complete.

After Release 2, additionally check one local illustration, an original page/PDF, a highlighted link, and direct unauthorized media access. Every implementation delivery will state what changed, what was automatically verified, the exact manual checks, and any remaining limitations.
