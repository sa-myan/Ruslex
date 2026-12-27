# Word families and prefix branches

The app connects dictionary words through explicit modern word families (словообразовательные гнёзда). Open **Word families** in navigation or follow the family link on a word page. A family page switches between prefix branches and parts of speech, with meanings and editable usage notes. Verbs, nouns, adjectives and adverbs can share a family. Homonymous roots can have different family keys, using a Russian qualifier after a colon.

Family membership, direct derivation, aspect partnership and paronymy remain separate. Sharing a family never creates links between every pair. Actual direct derivations use the existing directional `derivation` relation; edit these on word pages. Saved aspect and paronym links are shown alongside them. Prefix branches are pedagogical groups, not a claim that every word is formed by simple prefix addition. Word forms/participles remain in their existing sections; discovery cannot create dictionary entries.

## Install and populate existing words

Pause active processing, update the existing checkout and build both images before the normal coordinated deployment:

```bash
git pull --ff-only
./manage.sh build
./manage.sh test
./process.sh build
./manage.sh deploy
```

Deployment backs up the database and applies core version 3. Version 1/2 review snapshots, provenance, paid audit files and recovery history are preserved; earlier cleanup is not repeated. SQL-console permission remains separate and private.

Resume your existing `maintain AUDIT_NAME --model MODEL` command if appropriate: it now includes family discovery. Alternatively run only families, optionally detached:

```bash
./process.sh background families_all_v1 families run families_all_v1 --model openai/gpt-6.2-sol
./process.sh families status families_all_v1
./process.sh logs families_all_v1 --follow
```

Before application, `status` reports current matching checkpoints and remaining work.
After application it reports the historical applied audit (including pending,
abstained and subsequent human decisions) instead of counting its own
dictionary changes as stale. New applications persist a receipt after the
backup-guarded transaction; older fully applied audits are recognized
read-only by exact saved proposal keys plus eligible-word coverage or a completed
historical progress snapshot. A confirmed repeat apply (or repeat run) of a
recognized legacy audit only records its receipt, with no AI or live writes.
Re-running or applying an already-recognized audit is a no-op; to deliberately
audit newly eligible or changed words, choose a new audit name. A legacy audit
whose coverage cannot be proved is not silently declared applied. No saved
files or decisions are removed. The status also includes whether its latest
logged run is active. `./process.sh jobs` and the permission-gated Processing page also identify the job. Logs and checkpoints survive container removal. To run in a terminal instead, omit `background families_all_v1`.

When the audit's remaining count is zero, apply its checked results offline:

```bash
./process.sh families apply families_all_v1 --confirm
```

Applying requires completion, takes a backup and checks source snapshots in one transaction. High-confidence suggestions accepted with high confidence by a second AI pass are added with an AI label. Doubtful proposals appear under **Review inbox → Word families**. Unreliable/unassignable analyses may abstain. Saved assignments are visible in the queue's history. Repeating the same audit never overwrites a human membership or explanation. A new model/scope needs a new name. `--include-assigned` explicitly includes already assigned words; default discovery examines only unassigned words.

The first and checking passes run in batches of 8, with `--batch-size 1..16` available for corpus audits. Malformed/oversized batches split; completed units and valid first-pass drafts are kept. Provider quota waits use the shared cooldown/retry system. Interrupted processing resumes with the same command and name, without repeating unchanged paid output. `--max-items N` allows a limited trial; finish the remaining work before applying that audit.

## Future books

Keep the established workflow: import a book into a workspace, resume `book-run`, inspect `plan`, then:

```bash
./process.sh book-finish BOOK_WORKSPACE --confirm
```

This now performs promotion/aftercare, stress, family discovery and offline family application. It uses the book's saved model and reuses existing dictionary peers/families. No per-book application changes or separate family setup are needed for a supported OCR import. The worker has read-only live data; only the offline promoter writes it. Family discovery happens after promotion so it can connect new words to existing families without modifying old candidate rows. Each stage remains resumable.

On new book runs, an unchanged word with a pending, deferred or rejected
family proposal is skipped before model calls. A changed identity or set of
active meanings permits fresh consideration when the word still lacks a
membership. Resuming an earlier manifest keeps its original selection rules.

Before any automatic family insert, the promoter checks the whole proposed
derivation graph together with stored links. All edges completing a cycle
stay in review, independent of insertion order. Prefixes must occur on the
headword. Existing branch assignments and usage notes are protected. Use
**Review inbox → AI second pass → Advanced review tools → Combine audits** to inspect duplicate
proposals and cycle paths in saved second-pass reports.

`book-status` includes `word_families`; it cannot claim all automatic stages complete until family application succeeds. To resume just that stage:

```bash
./process.sh book-families-run BOOK_WORKSPACE
./process.sh book-families-apply BOOK_WORKSPACE --confirm
```

An unpromoted older workspace can use the existing `workspace-upgrade` rehearsal/confirmation when its live baseline still matches. Existing validated evidence and paid results are preserved. The upgrade refuses to overwrite later live edits.

## Editing and checking

Only Editors can create/edit families, memberships or family decisions. Public visitors can browse saved family content. On a family page, use **Edit family**, **Add word**, or **Edit membership**. The word-page **Add to a family** shortcut selects that word in the family catalogue. Direct links retain native new-tab behavior.

Uncertain review uses sticky Approve/Reject/Defer/Skip controls and A/R/D/S shortcuts outside input fields. The proposal can be edited before approval. Textbook evidence is highlighted and its full-page link preserves the highlight. Approvals check current words, meanings, family definitions and parent words. Invalid parent IDs and derivation cycles are rejected. Review history keeps the original AI proposal. Undo refuses to discard later edits. Removing a membership is recoverable through **Undo changes**; deleting a word removes its memberships from browsing and recovery restores them with the word.

Check these after deployment and the first audit:

1. Open **Word families**, search by a member word, and switch a family between **Prefix branches** and **Parts of speech**. Nouns/adjectives should stay connected to their relevant verb branch; saved direct derivations and aspect/paronym links remain separately labelled.
2. Follow a word's family link, edit its branch or usage note in Edit mode, and check the same membership from both pages. AI suggestions have an AI label; editing a family/member records the current content as manual. The checking pass is not represented as human verification.
3. Try an uncertain proposal, including a correction, Defer and history Undo. Check highlighted evidence and full-page highlighting. An edited saved membership must block review Undo rather than lose its later note.
4. Remove a temporary membership and restore it through **Undo changes**. Check that another account without Editor permission cannot mutate families or access the family review API.
5. Interrupt a test audit between its passes, resume it and check that saved drafts/checkpoints are reused. On the next book, check `book-status` before and after the automatic family stage.

AI grouping is not an exhaustive morphological dictionary or an independent linguistic certification. Candidate retrieval is bounded and uses spelling resemblance plus existing relations to find possible peers; resemblance itself never assigns membership. Root alternations, homonymous roots and inconsistent canonical family names can still need correction. A few missed or doubtful groups should be data-review work, not application changes. Poor OCR, unsupported export formats or a live baseline changed during an unfinished import may still need operator attention; no zero-intervention guarantee is made.

The family catalogue shows groups with at least two visible members by
default. Enable **Show one-member families** to find groups that are still
being built. Editors coming from an entry's **Add to family** link see them
by default. Family detail pages, entry links, and existing review records
remain accessible.
