# Paronym review

Paronyms are available in the relationship editor and in the review inbox.
A whole-dictionary audit checks each stored `word` entry, including words with
no textbook occurrence and hidden entries. Similar spellings and every existing
synonym connection are supplied as candidate hints. The model can also nominate
other headwords, which are resolved against the saved dictionary snapshot.

The model provides a semantic distinction for each proposal. Every proposal
requires a reviewer decision. Approval adds the paronym relationship and replaces
the synonym links shown between those two entries. Their original IDs, directions,
meaning assignments and private notes are retained for undo. Rejection and deferral
preserve the current relationships. Proposals with hidden endpoints remain in the
audit report, with a count in staging results.

## Run an audit

Use the OpenCode model and authentication already configured for book processing.
The processing image needs rebuilding after this update.

```sh
cd /srv/apps/ruslex
./process.sh build
./process.sh paronyms init --confirm
./process.sh paronyms start paronyms_all_v1 --model provider/model
./process.sh paronyms status paronyms_all_v1
```

Replace `provider/model` with the model you use for the other AI jobs. `start`
launches a detached container, so the job continues when the SSH session closes.
Use `./process.sh paronyms logs paronyms_all_v1` for the latest run's saved output,
including after failure or container removal. Add `--follow` to watch it live.
The container is removed on completion; audit results and private logs stay under
the processing directory. The status summary includes the last recorded exit code.

`status` prints only the current state, whether the scanner is running, the model,
completed/total words, percentage, remaining words, last checkpoint and any shared
provider cooldown. It reads the scanner's OS lock, so a leftover lock file cannot
be mistaken for a running audit. It works with foreground and detached jobs,
including audits started before this command was added. An incomplete audit with
no active scanner is reported as stopped; use `logs` to investigate a failure.
It does not start jobs, change checkpoints or load the full proposal report.

For automatic refresh, or machine-readable output, use

```sh
watch -n 10 './process.sh paronyms status paronyms_all_v1'
./process.sh paronyms status paronyms_all_v1 --json
./process.sh paronyms logs paronyms_all_v1 --follow
./process.sh paronyms logs paronyms_all_v1 --runs
./process.sh paronyms logs paronyms_all_v1 --run RUN_ID --tail 200
```

`plan` reports the number of reviewed words, remaining words, completion state,
new words added since the snapshot, and proposed pairs. Once results are ready,
stage them for the website.

For a compact result summary without printing every proposed pair, use

```sh
./process.sh paronyms stats paronyms_all_v1
```

This is read-only and works before staging. It reports coverage, unique word
pairs, sense-scoped proposals, confidence counts, original synonym conflicts,
matching live review decisions, saved paronym links and synonym links replaced
by approved decisions. Decisions are matched to the audit's original evidence,
so proposals from other audits are excluded. `not_staged` counts this audit's
proposals with no matching live review record. It can include proposals skipped
because of changed or hidden entries. This command needs the updated processing
image; rebuilding it does not restart an existing job.

The scan first saves findings under its processing workspace. Staging copies
eligible findings to `paronym_review_items`. Approval writes `lexeme_relations`.
Consequently, a scan may find many paronyms while the saved-relationship query
returns zero. The query console's **Paronym audit statistics** and **Paronym
proposals** presets show the staged database records; database totals can cover
several audit runs.

```sh
./process.sh paronyms stage paronyms_all_v1 --confirm
```

Open **Review inbox → Relationships** with Editor permission and choose
**Paronyms** in the type filter. The A/R/D/S shortcuts approve, reject, defer
and skip. If evidence changed, select both current meanings again. Review
the exact synonym links shown for replacement. Other scopes stay intact.
In **Previously decided**, expand a row to inspect it or use guarded Undo.
See [Review checks](INTELLIGENT_REVIEW.md#check-existing-decisions) for
missing meanings and possible mistakes.

Staging can be repeated and can also run while a longer audit is still in progress.
Existing decisions and notes are preserved. Changes to the live dictionary after a
snapshot are reported or rejected during staging and approval. Use a new audit name
for a later snapshot covering newly added words. An interrupted audit resumes with
its original name and model, reusing every completed word result. Its batch size
can be reduced while resuming if an input is too large for the model.

For a small foreground trial or a scheduled slice of the audit, use

```sh
./process.sh paronyms run paronyms_trial --model provider/model --max-batches 2
```

## Provider limits across all AI stages

Incomplete or malformed JSON is retried twice by the shared provider caller.
The paronym audit also repairs schema errors and splits persistently failing
batches into smaller groups, down to a single word. Successful parts are saved
immediately. A still-invalid single-word response stops with its ID and leaves
that word pending for investigation. Authentication and configuration failures
stop promptly. Existing audit snapshots and completed-word checkpoints remain valid.

The common OpenCode request runner handles reported rate limits, quota exhaustion
and retry delays for all AI commands, including book processing, OCR, constructions,
pronunciation and semantic review. It waits for the provider's Retry-After/reset
hint and retries the same pending request. Without a reset hint, the wait increases
from one minute to a maximum of fifteen minutes between probes. Completed batches
remain checkpointed. Cooldowns are saved under the private processing state and
are shared across models from the same provider.

Waiting continues while the job is running. A stopped job resumes from its saved
checkpoints when the same command is started again. Authentication errors, invalid
configuration and context-size failures retain checkpoints and report the problem
for correction. Ctrl+C stops a foreground job. Parallel workers cancel quota waits
when the coordinator stops or another batch fails.

Any supported AI analysis command can also run detached through the common wrapper.

```sh
./process.sh background book2_ai book-run book2_workspace --model provider/model
# Follow the running job
# ./process.sh logs book2_workspace --task book-run --follow
```

## Schema and existing imports

`paronyms init` creates a backup, extends the relationship type checks, and creates
the review storage. Existing relationship rows, indexes, triggers and foreign keys
are preserved. Import comparison accepts this specific additive type extension
while continuing to check every existing row against its baseline. Web requests
use the existing editor permissions for paronym decisions. AI analysis runs in the
processing worker with a read-only live dictionary mount.
