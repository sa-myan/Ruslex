# Ruslex release plan and acceptance checklist

**Last updated 26 December 2026 · Current phase: stabilization · M1 · Release decision: pending**

The next release should make the existing dictionary dependable enough to build
study tools on top of it. The repository maintainer owns implementation and test
evidence. The dictionary owner accepts editorial exceptions and the release.
One person can perform both roles.

| Milestone | Status | Exit criterion |
| --- | --- | --- |
| M0 · Review access | Accepted | Authorized users can review with editing off. Entry creation and manual edits require an explicit switch. |
| M1 · Dictionary and relationships | In progress | Every actionable finding has a verified repair or an explicit disposition. |
| M2 · Book filtering | In progress | The website and independent evidence checks agree on entry IDs for each test set. |
| M3 · Book import | Awaiting a fresh import | A new book completes the documented workflow, including a restart, without ad hoc repair. |
| M4 · Application and release readiness | Planned | Application audit, readability review, documentation review and release checks pass. |
| M5 · Study tools | Backlog | Start after the current release is accepted. |

## How to use this checklist

- Check an item only when its result can be reproduced. Record the commit,
  environment, date, command or test, outcome and evidence in the release record.
  Keep private data, full quotations, logs and snapshots on the VPS.
- During stabilization, limit
  changes to defects, data repair, tests, maintainability and documentation.
  Recheck affected items after every fix. Track new feature ideas under M5.
- Block release for data loss, authorization failures, incorrect confirmed
  citations, unexplained filter discrepancies or broken import recovery.
  Track other exceptions with an owner, rationale and next review point.
- Keep uncertain evidence visible for review. Never manufacture a source,
  hide a word or delete a record to reach a target count.

## M0 · Separate review and editing

- [x] Separate review permissions from the Edit mode switch in navigation,
  direct routes, search, entry pages and the inbox.
- [x] Test visitors, reviewers and editors, including legacy switch state,
  permission loss, OCR admission, keyboard shortcuts and toggling mid-review.
  See [frontend tests](../frontend/tests/reviewAccess.test.ts).
- [x] Record owner acceptance. The owner reported that the split works on
  26 December 2026. Feature freeze starts at `2034b1bb5e30e3b5cbeafce128b1841582951d5c`.
  Full device coverage remains part of the M4 release check.

**Open product decision.** Keep [optional proofreading](REVIEW.md#review-when-convenient)
in the sidebar, move it into the inbox as an optional activity, or retire its
navigation link. Preserve existing review history in every case.

## M1 · Dictionary and relationships

- [x] Add a [read-only baseline](BOOK_PROCESSING.md#capture-a-release-baseline)
  and fixture tests for meaning scope, conflicting links and circular derivations.
- [x] Capture the VPS baseline. On 26 December 2026 the owner ran
  `./process.sh dictionary-baseline` at `714ccfb9087900d2951ddcceb8dc87aa4f78db20`.
  Private report `20261226T125033909474Z.json` passed database integrity checks.
  It covered 5,580 visible entries, 6,727 active senses and 57,500 references
  on 717 pages, with zero automatic repairs outstanding.
- [x] Run structural checks on 1,838 relationships and verify the family
  catalogue count. No structural issues were flagged. It listed 724 families
  and omitted 1,027 singletons. Of 331 aspect pairs, 325 had reciprocal
  OpenRussian evidence.
- [x] Compare the second VPS snapshot `20261226T125748900607Z.json`
  at `376bcee` with `20261226T125033909474Z.json`. Integrity passed.
  All tracked fingerprints matched. The same 90 entries remained unlinked
  with no changes to their recorded details.
- [x] Classify the 50 repeated gloss groups. All differed in wording.
  Retain them for editorial review. No identical teaching records were
  detected in those groups. No repeated pattern or example groups appeared.
- [ ] Reconcile entry IDs, senses, forms, examples, patterns, expression
  components and references against the source pages. Triage the initial
  34 held findings, six aspect records without reciprocal evidence
  and seven family flags using the [comparison report](BOOK_PROCESSING.md#compare-two-baselines).
  Findings may overlap. Record accepted exceptions and reasons.
- [ ] Review the queue backlog separately from existing links. The baseline
  recorded 48 pending relationships, 361 pending paronyms and 810 pending
  family proposals. Track the 53 family abstentions separately.
- [ ] Check competing grammatical readings, aspect pairs, duplicate expressions,
  stress and ё. Verify that comparative forms and fragments cannot establish
  unsupported membership. Include мало / менее, много and сколько as regression cases.
- [ ] Distinguish genuine place uses from people, organizations, brands and
  titles. Tag supported places, set person-only uses aside, send organization
  names to review and exclude title-only evidence from ordinary senses.
  Preserve independent ordinary uses. Astronomical names need no special tag.
- [ ] Check relationship direction, reciprocal aspects, synonym and paronym
  conflicts, derivation, family membership, prefix branches and singleton
  visibility. Record unresolved proposals separately from accepted facts.
- [ ] Compare before and after IDs, citations and provenance. Validate integrity,
  keep notes and completed reviews, and repeat the audit to demonstrate that
  no automatic repairs remain. Assign each held issue a disposition.

### M1 verification record

- On 26 December 2026 snapshot `20261226T131337342648Z.json` at `29913b9`
  passed integrity checks. The audit retired three competing ещё citations.
  All three pages retained their other reading. No entry lost its last link.
  The count was already 89 before this audit, down one from the previous
  baseline. Only the citations fingerprint changed between snapshots.
- The audit recognized two comparative components and reported 29 holds.
  It did not change the помочь excerpt or group any expressions. Six family
  flags remained. No automatic repair remained under that version's rules.
- Rows 521 and 522 use distinct pairs of sense IDs (5528/5530 and 5529/5531).
  Glossary page ID 435 supports the verb pair. Page ID 345 supports row 496.
  Keep both sense links. These pages alone do not prove every sense pairing.
- [ ] Verify the Vandellòs correction, any other facility flags, the remaining
  29 findings and the two geographic gaps against the next comparison.

### M1 decisions awaiting server verification

- Keep the six aspect rows across five verb pairs. Compare textbook glossary evidence separately from
  reciprocal declarations. No structural conflict was reported.
- Compare the two notations for пре-по- as a single prefix chain. Leave the
  four missing branches and the с-/со- and о-/о- + по- differences for review.
- Run the [offline dictionary audit](BOOK_PROCESSING.md#check-the-whole-dictionary-after-an-upgrade)
  and compare the result with `20261226T131337342648Z.json`. Inspect any
  newly unlinked IDs, especially entries affected by reassigned grammatical
  readings. Keep the two missing conjunction glosses (только, ли) open
  until supported. A clean structural result alone does not close M1.

## M2 · Book membership and set operations

- [ ] For each book, compare the exact result IDs with independently inspected
  source evidence. Check union, intersection, exactly one, subtraction, empty
  results and page ranges. Repeat under each supported evidence basis.
- [ ] With the same visibility settings and default basis, verify that excluding
  every real book yields exactly the IDs in **Not from a book**. Check that
  including and excluding that virtual group work with other filters.
- [ ] Classify every residual ID. The owner's accepted remainder consists of
  manual entries and harmless legacy admissions. Investigate every other ID.
  A pending review stays open until resolved or explicitly accepted.
- [ ] Test rejected, deferred and missing references, verified places, hidden
  entries, name filters, saved URLs, back navigation and paginated totals.

**Starting evidence.** The M1 baseline on 26 December 2026
returned 90 entries after excluding all books. Of those, 48 were pending or
deferred, 37 lacked meanings and 5 were otherwise unconfirmed. Two were marked
as geographical (оксфорд and подмосковье). Those two overlap the counts above.
Refresh this baseline before acceptance. A matching total alone cannot prove
that the same entries appeared.

## M3 · Repeatable import

- [ ] Import a previously unseen book using [Book automation](BOOK_AUTOMATION.md).
  Record the workspace, input version, page offset, selected models, worker
  count, elapsed time and manual steps. Inspect the plan before promotion.
- [ ] Verify OCR, admission, senses, expressions, constructions, forms, stress,
  participles, relationships, families, paronyms, references and saved reviews.
  Check both existing words in the new book and new entries in earlier books.
- [ ] Interrupt and resume the same workspace. Change the reference reviewer
  and verify that unchanged completed work retains its author and incurs no
  repeat calls. Test the offline option separately. Check backup and stale
  baseline protections before a write.
- [ ] Save the [completion flags](BOOK_AUTOMATION.md#what-a-complete-run-means),
  stage receipts, remaining exception counts and final audit. Confirm that
  a repeated finish adds no duplicates. Repeat M1 and M2 for the new corpus.
- [ ] Record every intervention. Fix recurring manual repairs in the import
  path and add regression tests. Leave genuine uncertainty for reviewers.

## M4 · Release readiness

### Application audit

- [ ] Walk search, entries, books, review queues, undo, statistics, processing
  status and permissions on desktop and mobile. Exercise API denials directly.
- [ ] Verify failure handling for interrupted workers, provider limits, low
  disk space and competing writers. Rehearse restore and rollback on copies.
  Prove that maintenance leaves unrelated applications and saved work intact.

- [ ] Repeat M0 on a phone and a desktop. Check login return links, saved
  queue position, review actions, undo, adding an entry, editing and switching
  editing off again. Use disposable data for writes.

### Human readability and cleanup

- [ ] Review frontend, Django, shared lexicon logic, processing and launchers
  for unclear names, duplicated rules, long functions and stale workarounds.
  Record findings by component and add characterization tests before refactoring.
- [ ] Remove obsolete paths only after checking retained data, old receipts
  and recovery compatibility. Have a maintainer trace one import, one citation
  and one review decision end to end using the code.

### Documentation and release

- [ ] Walk installation, roles, everyday review, filters, import, model switching,
  restart, deployment, backup, restore and troubleshooting using the guides.
  Correct stale commands, broken links and mismatched UI labels.
- [ ] Run [tests](TESTS.md), CI and VPS smoke tests against the candidate.
  Record skipped checks and their impact. Confirm deployment health and an
  available rollback revision using [Deployment](DEPLOYMENT.md).
- [ ] Record acceptance, remaining risks and rollback evidence. Tag the accepted
  commit and publish release notes before starting M5.

## M5 · Study tools

Plan grammar notes, phonetics notes and flashcard generation as separate
features. Each needs its own user workflow, examples, data ownership rules
and acceptance tests. Preserve stable links to entries, senses and sources.

## Release record

Copy this table into the release issue or pull request for each candidate.
Link defects and sanitized evidence. Reopen any failed or superseded check.

| Field | Record |
| --- | --- |
| Candidate and freeze revision | Commit IDs, date, environment and corpus snapshot identifier |
| M0–M4 results | One row per milestone with pass, fail or pending, owner and evidence |
| Exceptions | Issue, affected scope, impact, owner and next review point |
| Recovery | Last known good revision, protected backup identifier and restore test |
| Decision | Release or hold, decision maker, date and rationale |
