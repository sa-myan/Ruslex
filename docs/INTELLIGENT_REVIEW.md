# Review and import from Processing

Use **Processing → Intelligent review** or the shortcut in **Review inbox**.
A Django superuser can run it. For other accounts grant both Editor and
Processing observer in Django administration. Each account sees its own runs.
The dashboard uses the same shared lexicon and saved evidence as the CLI.

## Install once

Use the existing non-root deployment account with Docker Compose access,
matching `PUID` in `.env`. Let any active writes or processing finish first.
After checking out the release in the existing installation, follow the
[deployment procedure](DEPLOYMENT.md) and run these commands.

```sh
cd /srv/apps/ruslex
./manage.sh deploy
./process.sh build
./manage.sh automation enable
./manage.sh automation status
```

The small user service polls the queue and starts containers on demand. The
web app has no Docker socket or provider credentials. For unattended operation
after logout or reboot, enable lingering once for the deployment account if
needed with `sudo loginctl enable-linger "$(id -un)"`. On subsequent upgrades,
let jobs finish, disable the runner, deploy both images and enable it again.

## Review current work

1. Leave **Ask a model** off and choose **Run intelligent review**. No model
   credentials are needed for this step. The default covers relationships,
   paronyms and families. Choose the additional queues to inspect vocabulary,
   meanings, stress, OCR and constructions too.
2. The runner compares pending and deferred items with saved AI reports and
   checks conflicts, sense scopes, family placements and derivation paths.
   It tests selected actions on a temporary SQLite copy. Leaving the page is
   safe. Reopen the run under **Saved runs**.
3. Inspect **Ready**, **Uncertain**, **Human review** and **Grouped**. Expand
   evidence for word and textbook links, prior reasons, and any new opinion.
   Inspect grouped rows under the proposal that closes them. One selection
   can close multiple queue items. The application count includes those items.
4. Use **Get another opinion** if useful. It starts a separate run, leaves the
   current review intact and rechecks the chosen queues. Only the review
   model field chooses the provider for this step. Calls can cost money and
   include dictionary data, relevant excerpts, prior AI reasons and available
   OpenRussian readings. The estimate can change as the data or model changes.
   Each successful answer is checkpointed. Invalid responses go to human review.
5. Rejects, corrected explanations, narrower scopes, existing link reversals,
   parent additions and group closures require individual selection. For an
   eligible abstention choose approve or reject, or leave it pending. Rehearse
   the revised selection. Protected actions such as replacing a synonym or
   choosing stress still use their dedicated editor. **Source corrections**
   have independent evidence and confirmations.
6. Inspect **Selected** across all filters, type the exact `APPLY N` shown and
   choose **Back up and apply**. A signed approval expires after one hour.
   The runner rechecks access, the full plan and the exact selected group with
   the database locked. A verified backup precedes the transactional write.
   Changed evidence blocks application. **Recheck evidence** resets selections
   and editor choices and rebuilds offline.

Saved reports in `processing/status/ai-reviews` are read-only inputs. A saved
vote can survive new family peers only when a previously matched snapshot
proves the older peers are unchanged and only appended peers differ. Changes
to the underlying proposal, membership, meaning or other material evidence
require reassessment. No target percentage of automatic decisions is enforced.

## Import a book

Select **Import book**. Upload a Mistral OCR ZIP, JSON or Markdown file up to
256 MiB, enter title and model, and optionally supply a distinct verifier.
OCR shift adjusts PDF numbering. Printed offset maps PDF pages to printed
pages. Check the samples before approval. **Prepare book import** starts paid
processing immediately, even with optional inbox review disabled. Configure
provider access first as in [Book automation](BOOK_AUTOMATION.md).

The worker resumes an isolated workspace and the offline rehearsal tests
append-only promotion on a database copy. Inspect the page samples, additions
and exceptions. Confirm `IMPORT title` to promote and authorize the book
aftercare, including model work and validated automatic additions for stress,
families, paronyms and references. Reference model steps depend on the existing
`RUSLEX_REFERENCE_MODEL` configuration. The reviewed source, candidate and
live baseline must still match. Promotion and aftercare are separate resumable
stages. If aftercare stops, the book may already be present. Resume that same
run. A new inbox review follows aftercare. It covers the selected queues
across the dictionary, including older pending work. Applying it requires
separate review and confirmation.

## Recovery and storage

- Check `journalctl --user -u ruslex-review.service -n 100` and
  `./manage.sh automation status`. After downtime the runner consumes queued
  requests. Interrupted jobs require an explicit resume or fresh review.
  Check the backup and current dictionary first if interrupted during a write.
- Use `./manage.sh automation restart` when idle, or
  `./manage.sh automation disable` to stop and disable. For foreground
  diagnostics with the service stopped, use `./manage.sh automation serve`.
- Keep private state and uploads under `$DATA_ROOT/admin/intelligent`,
  worker outputs under `$DATA_ROOT/processing/status/intelligent` and model
  checkpoints under `$DATA_ROOT/processing/intelligent-cache`. Prior rehearsals
  are archived in each run's history. Workspaces use `web_<run-id>`.
  Monitor disk space for uploads, snapshots and backups. See
  [Operations](OPERATIONS.md) before removing any run data.

