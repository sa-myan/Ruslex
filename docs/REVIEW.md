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
