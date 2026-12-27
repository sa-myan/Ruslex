# Reviewing and editing Ruslex

Sign in and open **Review inbox**. The available queues follow your account
permissions. Turning Edit mode on or off keeps the current review open.

| Task | Reviewer | Editor with editing off | Editor with editing on |
| --- | --- | --- | --- |
| Review vocabulary and constructions, proofread individual items | Yes | Yes | Yes |
| Open specialized queues and inspect AI reports | No | Yes | Yes |
| Decide on a book reference or accept an unchanged family proposal | No | Yes | Yes |
| Add an entry or edit its spelling, notes, meanings, examples or relations | No | No | Yes |
| Admit OCR forms, including through AI second pass | No | No | Yes |
| Type a pronunciation or change a family proposal before approval | No | No | Yes |

Processing runs in the server terminal. Open **Review inbox → AI second pass**
to inspect and confirm the latest prepared batch. After saving, choose a
remaining queue to continue manual review. Its count reflects the current
inbox. **Batch details** contains the receipt and backup name. Expand
**Advanced review tools** for named audits, combined audits and source
corrections. See [saved batches](INTELLIGENT_REVIEW.md#finish-a-saved-batch-on-the-site).

**Edit mode** is an editor-only interface switch. It starts off for a new
session and ignores the former combined switch. It survives a refresh in
the same tab for the same editor. Sign-out, changing accounts or losing edit
permission clears the choice. Opening `/new` with editing off offers an
editor the switch before showing the form. Django checks account permissions
independently on each API request. The switch does not grant permissions.

Review decisions still change shared data. Approving a reference links it.
Fast review's **Delete** removes the entry after confirmation. **Undo changes**
can restore a deletion if the current data allows it. Reviewers see their
own recovery history. Editors can also see others' changes. Editing off
still allows skipping, deferring and deciding on authorized proposals.
OCR admission requires editing because it can create an entry.

## Find and undo a decision

In **Relationships** or **Paronyms**, choose **Previously decided** from
the queue menu. For **Word families**, choose **Saved decisions and automatic
assignments**. The list starts with the newest decisions. Search for either
word, paste a pair, or filter by decision status. Search covers the entire
list, including rows beyond **Show more**, and ignores Russian stress marks.

Tap a row to open only that proposal. Check its meanings and evidence,
especially when several rows use the same pair. Tap the row again to close it.
**Undo decision** reopens the proposal for review. Use **Defer** to keep it
for later. If someone changed the decision, refresh and check the new
details before undoing it.

## Skip and Defer

**Skip** (S) advances to the next available item. Its status and the queue
counts stay the same. It can reappear when the queue wraps, immediately
if it is the only item. The browser can remember the position in this tab.

**Defer** (D) records a shared decision to revisit the item. Look under
**Deferred**, or **followup** in Fast review. It stays unresolved until a
reviewer acts. Neither action approves or rejects the suggestion.

In **Book references**, the unit of review is an entry in one book.
**Defer book** moves all its pending passages for that book into Deferred.
It leaves other entries and other books alone. Use the passage controls
to inspect alternatives before making a decision. Rejecting the form on a
page covers all its occurrences on that page. An inbox candidate is not a
confirmed citation and does not count toward default book membership.

## Review when convenient

This optional proofreading stream is separate from the inbox totals.
A word can be kept in vocabulary review and still have unreviewed examples.
The stream shows one active record at a time from a visible entry.

| Item | What is checked |
| --- | --- |
| Meaning | English meaning and description |
| Example | Russian text and English translation |
| Usage pattern | Pattern text |

The server selects records without a review mark for their current text.
Examples and patterns also need an active parent meaning. Records are
ordered by entry ID, record type and record ID. This covers all origins.
When available, the page displays a saved AI concern for the exact version
of an example or pattern. Browsing and marking items make no new AI calls.

- **Reviewed** records the account, time and a fingerprint of that text.
  The item leaves the shared queue. This does not approve the whole entry,
  change a meaning, confirm a book link or resolve another inbox decision.
  A change to the text invalidates that mark. The editor can also record
  newly saved content as reviewed.
- **Skip** advances the position without a shared decision. The position
  belongs to this account in this browser tab. It wraps around, and changes
  by others can shift which item appears there.
- **Open entry** opens the full entry in another tab. Editors can enable
  editing there. Return to the original tab to continue proofreading.
- **Undo last review** restores the previous review mark for the last item
  marked in this open page. It refuses to overwrite another person's review
  or a changed version. Leaving the page clears this shortcut.

There is no daily target, deadline or score. A reviewer can leave the stream
at any time without blocking imports or adding an inbox task.
