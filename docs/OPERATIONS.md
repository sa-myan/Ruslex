# Ruslex day-to-day VPS operations, backup and recovery

All commands run from `/srv/apps/ruslex` over SSH unless otherwise stated.
Use [VPS_FOUNDATIONS.md](VPS_FOUNDATIONS.md) for the underlying server layout.

## Command-line processing

Run `./process.sh intelligent-review` for an offline rehearsal, or
`./process.sh intelligent-review list` to find an earlier run.
See [Intelligent review](INTELLIGENT_REVIEW.md) for imports, optional AI,
recovery and explicit approvals. Let active work finish before a deployment.

## Public book reading

Sign in as a superuser and open **Django Admin → Accounts → Site options**.
The same form controls registration and public reading. Check **Allow public
book reading** to let anyone read all current and future books, or clear it to
limit full pages to reviewers and editors. Select **Save**. The change applies
to the next request. Only superusers can change public reading, even if other
staff have permission to manage registration.

Public reading starts off. Upgrading preserves the current setting.

The switch covers the page index, full OCR pages and page illustrations,
including direct links. Original PDFs and review tools keep their existing
permissions. Dictionary entries, book filters, reference labels and published
excerpts stay available in both modes. Turning access off cannot recall pages
that someone has already loaded or saved.

Deploy the change once with the normal `./manage.sh deploy` procedure.
The setting lives in the Django admin database and survives restarts and
deployments. No import or processing run is needed. To verify a change,
reload the site in a signed-out browser window and try a direct page link.

## Operations cheat sheet

```bash
./manage.sh status                # container status
./manage.sh health                # local web health endpoint
./manage.sh logs                  # web logs; Ctrl-C stops following logs
./manage.sh check                 # Django + legacy SQLite schema checks
./manage.sh backup                # consistent backups of BOTH databases
./manage.sh admin                 # create admin
./manage.sh stop                  # stop only Ruslex web container
./manage.sh start                 # restart only Ruslex web
./manage.sh disable               # stop web AND remove only its Caddy route
./manage.sh publish               # register its Caddy route again
./manage.sh remove-containers     # remove Ruslex containers; PRESERVE data
```

`./manage.sh deploy` is a deliberate release, **not** the normal restart
command. `./manage.sh update` remains as an alias for the old workflow but
should not be used in scripts with ambiguous meaning.

## Processing and live progress

On the website, open **Processing** with the processing status permission.
It refreshes every ten seconds while visible. Start and confirm work in the
server terminal. The dashboard only reads sanitized snapshots. A completed
preview does not publish a release. Open **Review inbox → Sense comparison**
after a rebuild to inspect the saved plan.

Build the processing image once with `./process.sh build` after updating.
The existing website already accepts these snapshots. Worker, rehearsal and
promoter jobs run through the image entry point, including commands invoked
during imports. The import or review controller and its current worker stage
may appear together. A stage without item counts still reports its heartbeat
and outcome. Sense runs count learner entries, expression checks, expression
cards and final verification separately. Progress can reset at a stage change.

For counted stages, the message below the progress bar shows an estimate
and recent throughput after at least 30 seconds of measured progress.
The rate uses the change in completed items between checkpoints, usually
over the last hour, with up to 360 observations. Counts already present at
the start are excluded. The estimate updates when work finishes, resets on
a stage change, and disappears during provider waits or long stalls. Future
stages such as expression completion are excluded. A few unusually complex
entries can move the estimate considerably.

For learner rebuilds, the live card also shows the configured worker count
and, when Linux provides the counters, host CPU usage between samples,
available RAM and swap in use. These are server totals. Expand **Recent
activity** to compare timestamped completed entries, AI calls and reused
results. The speed estimate skips the initial replay of cached entries.

For a full rebuild started with the old image, update the checkout and run
this in a **second** terminal. Leave the original job alone.

```sh
cd /srv/apps/ruslex
./process.sh jobs
tmux new-session -s ruslex-watch './process.sh jobs --watch-rebuild'
```

Detach with Ctrl+B then D. The watcher exits with the worker. When a
legacy rebuild restarts with a different worker count, start the watcher
again for the new container. It selects the current full rebuild automatically. It reads the
container metadata, latest log counts and exit code. Only the dashboard
snapshot is written. Older workers print every 20 entries, so updates can
lag. Restart only the watcher to pick up updated monitoring code. It reads
recent timestamped checkpoints from Docker to reconstruct the rate.
The watcher cannot recover removed containers or create missing private
logs. Ctrl+C in the watcher stops observation only. On a small VPS defer
the image build until the worker finishes to avoid competing for RAM and
disk. No website deployment, schema migration or model rerun is needed.

For new processing code, use `python -m processing.NAME` or a
`processing.cli` subcommand in the processing image. The shared launcher
tracks both automatically. Label maps are optional. For exact counts use
`monitor.stage("Stage name", total)` and `monitor.publish(completed=count)`
after saving work. Never publish raw arguments, input text or provider
output. Host-only orchestrators can use `monitor.controller`. Setup, login,
help and status queries do not produce processing jobs.

## Active AI jobs

`./process.sh jobs` lists active Ruslex processing containers, including jobs
launched with `background`, paronym `start`, and ordinary foreground commands
that are still running. Each summary identifies the task, workspace, book/model
when available, container state, current stage and latest batch counts from logs.
Provider cooldowns are shown with the retry time. Jobs from before this command
was introduced are discovered automatically.

```sh
./process.sh jobs
watch -n 10 './process.sh jobs'
./process.sh jobs --json
docker logs -f CONTAINER_NAME
```

This command runs on the host using Python 3 and read-only Docker queries.
Updating the checkout is sufficient; no image rebuild or job restart is needed.
It never launches workers or changes their state. A Docker access failure is
reported as an error, rather than as an empty job list. With no active jobs, it
prints `No active Ruslex processing jobs.`

This is an inventory of the processing module containers, not a history of
completed jobs or an inventory of unrelated AI programs on the host. Auto-removed
containers disappear on completion. Progress is the latest logged stage count;
stages without batch logging show only the task/state. A shared provider cooldown
can affect the next request while an existing request is still finishing. If host
permissions prevent reading saved settings or cooldowns, available container/log
information is still shown. Use `--project NAME` for a custom Compose project name.

## Persistent AI logs

Processing module runs started with the updated image write private logs and exit
metadata to `${DATA_ROOT}/processing/logs`. This applies to foreground commands,
`background`, and paronym `start`. Reading logs runs on the host and does not
require a container or image rebuild. Recording new runs requires rebuilding the
processing image once. Removed old containers' unsaved output cannot be recovered.

```sh
./process.sh logs                                  # recent runs/outcomes
./process.sh logs book2_workspace --task book-run
./process.sh logs book2_workspace --task book-run --follow
./process.sh paronyms logs paronyms_all_v1
./process.sh paronyms logs paronyms_all_v1 --runs
./process.sh paronyms logs paronyms_all_v1 --run RUN_ID --tail 200
```

`logs` shows the most recent matching run; `--runs` lists IDs for earlier runs.
`--follow` stops when that run ends. Ctrl+C stops following and leaves processing
running. The log contains stdout/stderr; structured command stdout remains valid
JSON. Run metadata records start/end times and the exit status. A forcibly killed
process can leave its status unwritten; an OS lock distinguishes a live run from
`terminated_without_exit_status` without claiming an exit code.

Logs are owner-only, with three rotating segments of about 1 MiB per run and the
ten most recent runs per task/workspace. Active runs are never pruned. Large
outputs may discard earlier lines within a run, retaining the latest diagnostics.
Logs can contain private dictionary results; they are outside Git and are not
served by the public website. Permission/configuration commands do not write AI
logs. Keep your existing manual `tee` log for runs predating this update.

## Storage and retention

These commands run on the host as the deployment user. They work before a
Docker rebuild. Start with a preview. The first two commands are read-only.

```bash
./manage.sh storage
./manage.sh storage plan
./manage.sh storage refresh    # update the Processing page without deleting anything
```

The plan lists every candidate and its size. **Choose one** printed command
after inspecting that list. `cleanup --confirm TOKEN` runs once.
`enable --confirm TOKEN` performs the same cleanup and opts into future
rotation after successful deployments, manual backups and promoter commands.
The token covers the inventory and retention decisions. If either changes,
preview again. `./manage.sh storage disable` turns future rotation off.
Activation is stored outside Git under `DATA_ROOT/backups`. No cron job is
required. Maintenance errors go to stderr and leave completed jobs successful.

To protect a snapshot or deployment directory, create an empty sibling with
`.keep` appended to its full name before previewing. For example, replace
the example name with the actual filename on the host.

```bash
cd /srv/data/ruslex/backups
touch -- before-stress-book-reference-review-20261224-141642-790762.db.keep
cd /srv/apps/ruslex
./manage.sh storage plan
```

- Retain at least the newest **five** eligible processing snapshots and
  **three** eligible coordinated deployment pairs. For each group also keep
  everything under one hour old, the newest per UTC day within seven days
  and the newest per ISO week within 28 days. Ages use modification times.
- Only specifically recognized routine processing names and newly marked
  deployment directories are eligible. A deploy gets its marker only after
  health checks when core and admin migrations are unchanged. Manual backups,
  older unmarked pairs, pre-restore, pre-promotion, schema and unknown copies
  stay protected. Manual backups accumulate, including any scheduled via
  `./manage.sh backup`. Archive those off-server and manage them separately.
- Cleanup checks file types, SQLite headers, sidecars, pins and the inventory
  again. Before deleting anything, it checks the two newest retained copies
  in every affected group with SQLite quick_check and checks expected tables.
  Restore and retention take the same exclusive lock. The command has no
  deletion paths into the live databases, repair-backups, OCR, workspaces,
  logs, provider state, media or Docker. Backups with extra files or links
  may stay protected. The estimated bytes use apparent file size.
- The Processing page shows live dictionary filesystem space, warns below
  2 GiB or 1,000 free inodes and shows dated totals for the backups directory.
  It receives only counts, sizes, free bytes, timestamps and rotation state
  through the existing read-only status mount. Refresh after external changes.

Storage checks budget space by filesystem, allowing for SQLite files and WAL,
temporary copies, backup destinations, Docker and temporary metadata. Each
affected filesystem needs a 512 MiB reserve and at least 1,000 free inodes
where reported. Builds budget an additional 1.5 GiB on Docker storage.
Workers budget at least 256 MiB for work and recheck the reserve before AI
requests. Deploy checks run before building, before stopping web and after
backup. Run `./manage.sh doctor` to check the deploy budget ahead of time.
Set the host environment variable `DOCKER_DATA_ROOT` for an additional
nonstandard Docker storage location.

Budgets are estimates. Simultaneous jobs, large downloads, protected backups
and shared Docker caches can still fill a disk. If space is low, run
`df -h / /tmp /srv/data/ruslex`, `df -i / /tmp`, `docker system df` and the
storage preview. Review any shared Docker cleanup separately with the host
operator. Never remove containerd files or prune volumes to recover space.
Resume a paused job using the same workspace and model after freeing space.

### Older backups and obsolete local images

Extended maintenance requires a separate opt-in, even when routine rotation is
already on. Start with a read-only preview on the local Docker host. The
optional `--retired` list takes local image ID prefixes of at least 12 hex
digits, separated by spaces, for one-time retirement of old check builds.
Inspect their names and IDs first.

```bash
docker image ls
./manage.sh storage reclaim plan
# For known obsolete checks, append --retired followed by their image IDs.
```

Read the proposed paths and image IDs. Run the printed `enable` command
to process that exact inventory and enable automatic maintenance. To run
once, replace `enable` with `apply`. Preview again if the inventory changed.
Do not retag or rebuild images during a cleanup. Operations take the backup
lock, recheck candidates and stop on errors. If interrupted, completed archives
and removals persist. Preview again to resume. Check the actual free space
afterwards with `./manage.sh storage`. Docker image sizes share layers.

- **Historical pairs.** Manual and deployment backups originally used the
  same dated directory names. Only an explicit preview and confirmation can
  compress these older unmarked copies. Keep at least three recent pairs
  unpacked. Only the dictionary becomes `lexicon.db.zip`. The matching
  `admin.sqlite3` remains in place. New manual snapshots include a
  `.ruslex-manual-v1` marker and are excluded.
- **Repair copies.** In `lexicon/repair-backups`, keep at least two recent
  `before-core-*.db` snapshots unpacked and compress older ones. To recover
  one, unpack the ZIP into an empty private directory separate from live data
  and follow the [core recovery guide](CORE_REPAIR_RELEASE.md).
- Both groups skip files younger than one hour, links, pins, unexpected
  layouts and unrecognized schemas. Add a sibling `.keep` as described
  above to leave an original untouched. Each archive is checked byte for
  byte and synced to disk before removing the redundant uncompressed copy.
  No unique recovery point expires through this policy. If interrupted with
  both formats present, the raw copy takes precedence. Keep using the updated
  restore script or unpack the archive before using older code.
- **Old images.** Only specifically selected IDs with an exact retired
  Ruslex check or rebuild tag from `scripts/retired_images.py` qualify.
  Ambiguous IDs abort the pass. Other tags, extra tags, running and stopped
  containers, current images, rollback and the configured worker are protected.
- **Automatic maintenance.** Successful web builds, deployments and worker
  builds check repair copies and older untagged images. Only local builds
  recorded under `releases/managed-images` with a matching Ruslex role label
  and a tagged replacement qualify. Keep builds younger than 24 hours and
  one additional untagged build per role. Removal uses full IDs without
  force or parent pruning. No Docker system, volume, container or builder
  cleanup is performed. The retired ID list is never scheduled for reuse.

Run `./manage.sh storage reclaim disable` to stop only extended maintenance.
`./manage.sh storage disable` stops both policies. Keep off-server copies.

## Backups

`./manage.sh backup` uses SQLite's online backup API so an active WAL database
is captured consistently. It creates a new timestamped directory under
`/srv/data/ruslex/backups/` with:

- `lexicon.db`: lexemes, senses, tags, books, pages, reviews, occurrences.
- `admin.sqlite3`: Django users, groups, sessions, permissions and settings.

The two files are backed up separately, not as a single cross-database
transaction. This is acceptable for the current app, but record the backup
time, especially before changing admin permissions or restoring both DBs.

**Backups on the same VPS do not protect against VPS loss.** Also copy backups,
OCR originals, and the private `.env`/AI provider credentials to a secure,
encrypted off-server destination. A scheduled backup can invoke
`cd /srv/apps/ruslex && ./manage.sh backup` as the deployment user; use your
existing VPS guide for systemd timers and off-site synchronization.

Test recovery periodically using disposable database copies, not the live
files. Do not `cp` a live SQLite database while the site is running.

## Safe restore (destructive; only if explicitly required)

The restore command also accepts a dated directory with `lexicon.db.zip`
and `admin.sqlite3`. It checks and unpacks the dictionary into private
temporary storage before restoring. Allow space for one extra database copy.

First decide whether you need a code rollback (Git/image) or a data restore.
A code rollback **must not** overwrite the dictionary. To restore **both**
SQLite databases from one dated backup:

```bash
cd /srv/apps/ruslex
./manage.sh stop
./manage.sh restore \
  --from /srv/data/ruslex/backups/YYYYMMDD-HHMMSS-ffffff \
  --confirm
./manage.sh start
./manage.sh check
```

The restore script refuses to run while web is running, refuses incomplete
backup directories, checks SQLite integrity, and creates an additional
`before-manual-restore-*` backup before replacing DB files. It also stops if
SQLite `-wal` or `-shm` sidecars remain; inspect those instead of deleting
them blindly. Restoring the admin and lexicon DBs is done while web is
stopped, not atomically across two files.

For a **single** dictionary promotion rollback, do not automatically restore
the whole lexicon if users edited it since promotion. Review the changes and
restore only after confirming acceptable data loss.

## Oversized AI prompts

The processing CLI sends large prompts through standard input instead of a
command-line argument. If the OS rejects even a smaller prompt argument,
the worker retries that same request over stdin. This happens before the
model is called, preserves the complete prompt, and does not change audit
settings or checkpoint filenames. Real model context limits still trigger
batch reduction in the audits that support it (including word families).
A single item that exceeds the model's context cannot be resolved by splitting
a batch; review the error and preserve the saved output.

After rebuilding the processing image (when no AI job is running), resume
with the existing audit name and model. For a maintenance run already at the
family stage, resume only that stage with
`./process.sh families run AUDIT_NAME-families --model MODEL`, then
`./process.sh families apply AUDIT_NAME-families --confirm`. No previous
maintenance stage or completed unchanged family item needs to be repeated.

## Book/AI processing commands

```bash
./process.sh build        # also prepares persistent OpenCode state permissions
./process.sh doctor       # verifies OpenCode can write its log/config folders
./process.sh version
./process.sh inventory
./process.sh audit        # Markdown + CSV review queues (read only)
./process.sh help
```

Run processing on demand and schedule large image builds around AI jobs on a
small VPS. Follow [Book automation](BOOK_AUTOMATION.md) for new imports and the
[book processing reference](BOOK_PROCESSING.md) for individual commands. For
the existing dictionary, see the [maintenance workflow](CORE_REPAIR_RELEASE.md#audit-existing-evidence-and-example-coverage).
Its `maintain` command finishes evidence, examples, and provenance before it
runs word-family discovery.

### Compare AI runners on the VPS

From the deployment account, use a separate tmux window. The installed
processing image already contains OpenCode. This command uses read-only
source mounts and needs no deploy or worker rebuild.

```bash
./process.sh benchmark --wait --workers 2 --samples 4
```

The command refuses to start during a running ruslex-processing Compose job
unless queued with `--wait`. The queue checks every 30 seconds. Ctrl+C while
waiting cancels only the queue. Let the active job finish and avoid starting
another job during the test. The guard checks at startup and does not reserve
the VPS against later launches. A separate lock excludes concurrent benchmarks.

The default benchmark uses a synthetic local endpoint with external networking
disabled. It mounts no books, dictionary, saved results or credentials. Each mode
runs one cold request followed by the specified number of measured requests.
The CLI must return the expected JSON and use fresh session IDs. Compare warm
requests per minute, median elapsed time and child CPU seconds (including cold
start and shutdown). On cgroup v2, peak MiB samples include cache and tmpfs.
These are runner costs. Real throughput also depends on model latency, the
number of stages per entry and quota waits. Processing shows each stage and
its summary once tests begin. Raw timings go to a new file per run in
`$DATA_ROOT/processing/benchmarks/*.jsonl`.

- `standalone` starts OpenCode separately for each prompt, as before.
- `titled` supplies a fixed session title to avoid automatic title generation.
- `server` also reuses a private loopback server for the life of one job.
  Each prompt starts a fresh session with tools denied. Images always use
  standalone. A timeout stops the private server to avoid orphaned requests.
- Add `--codex` for a fourth offline test. This builds a separate image with
  Codex CLI 0.180.0 via npm, requiring network and disk space at build time.
  Codex runs ephemeral, read-only sessions with plugins, apps and analytics
  disabled. This checks the local Responses protocol and runner cost only.
  Codex cannot process or publish entries through this experiment.

Optional live OpenCode test, only when idle and with spare quota:

```bash
./process.sh benchmark --login
./process.sh benchmark --live --workers 2 --samples 2
```

Select the OpenAI account for Astra. Protect the separate credentials under
`$DATA_ROOT/processing/benchmarks/isolated-login`. The second command submits
nine tiny synthetic prompts to `openai/gpt-6.3-astra` across three modes.
Provider retries and automatic titles may add requests. This test shares
account quota with other sessions. It stops on the first failed mode.

**Choose a worker count using live Astra.** For a rebuild already in
progress, interrupt the actual rebuild once with Ctrl+C, then wait for its
worker to exit. A running watcher is separate. Do not leave an earlier
benchmark queued in another terminal. Use the same deployment account.

```bash
./process.sh benchmark --login  # once per benchmark account
./process.sh benchmark --tune
```

Use the same OpenAI account as the rebuild. This test replaces the optional
runner comparisons if the goal is choosing concurrency for persistent
OpenCode. One warmup and 36 measured requests use real Astra quota.
OpenCode may retry requests internally. The benchmark has no dictionary or
checkpoint mounts. It uses the corpus draft and verification prompts on
synthetic passages for надо, реактор and идти. Each count receives the same
six tasks twice, in opposite order. Worker counts run in order 1, 2, 3,
3, 2, 1, with fresh sessions on one warm server.

For a wider comparison, run the following **instead of** the short test.
Reuse the benchmark login if already configured.

```bash
./process.sh benchmark --tune-wide
```

This uses 145 live Astra prompts including warmup, plus any internal
provider retries. In each round, each worker count runs the same six
drafting and six verification tasks. The extra headwords are слушать,
мощность and объект. The first round tests one through six workers, then
the second reverses both the worker order and task order. The three-worker
baseline is remeasured on the same workload. The previous results remain
in separate files. Timing includes waiting for the last requests in each
batch. The benchmark measures small batches and cannot establish sustained
throughput for all books or server loads.

The terminal and Processing show both the highest measured throughput and
the recommended setting. Each score divides all validated responses by the
combined wall time of both rounds. Validation checks response structure and
evidence. A well-formed rejection counts as a completed verification.
The recommendation excludes a count under any of these conditions.

- Fewer than 11 of 12 valid responses in the short test or 22 of 24 in the wide test.
- At least 95% average CPU utilization on the single allotted core in **both** rounds.
- A sampled container peak of at least 1024 MiB or at least 16 MiB of additional swap in either round.

Unavailable resource counters are flagged. Among counts within 10% of
the best eligible throughput, the lowest wins. A provider limit, failed
run or no eligible result means there is no recommendation. The wide test
can run with the existing processing image. Rebuild that image with
`./process.sh build` before using more than three workers for real work.
Only explicit higher concurrency on server-mode learner sense jobs
uses the extra slots. The default worker count stays the same.

**Test only 7 through 12 workers.** After the wide sweep, keep the same
benchmark login and stop any active processing. For an interrupted Astra
corpus rebuild, use the original approved pilot revision. In tmux, run

```bash
./process.sh build &&
./process.sh benchmark --tune-high --resume-rebuild PILOT_REVISION
```

Omit `--resume-rebuild PILOT_REVISION` to measure only. The host checks
the most recent usable completed wide report in the benchmark folder,
recalculates its six-worker score and supplies just that rate to the worker.
This comparison uses historical data from a shorter workload, so account
or provider load changes can affect the comparison. There are no new
trials at one through six workers. A missing baseline stops the test.

One warmup and 432 measured requests use real Astra quota. Each worker
count runs 36 tasks in each of two rounds. The second reverses both
orders. The same 12 tasks from the wide run are repeated three times
per round. The report includes median, 95th percentile and maximum
request times. Require at least 66 of 72 valid responses and all CPU,
memory and swap counters. The wide pressure checks still apply. In
addition, allow 256 MiB for dictionary data against the 1024 MiB threshold,
so measured peaks of 768 MiB or higher are excluded. This allowance is a
planning estimate. Real memory use and input lengths vary by collection.

If at least one new count qualifies, compare the eligible scores and the
saved six-worker result using the same 10% rule. The fastest measured
count is listed separately. A failed or incomplete run, reported rate
limit, missing checkpoints or mismatched pilot prevents automatic resume.
When requested, the host verifies the pilot and presence of learner
checkpoints before the benchmark and again before launching the full
rebuild. The worker repeats the usual evidence checks. The benchmark
container has no checkpoint or dictionary mounts.

To resume manually, use the recommended `--workers N` on the original
command, for example

```bash
RUSLEX_OPENCODE_MODE=server ./process.sh senses full --strategy corpus --model openai/gpt-6.3-astra --approve PILOT_REVISION --workers N
```

The counter restarts as the job reconstructs its plan from validated
checkpoints. Watch reuse and the first few uncached batches in Processing.
Neither path publishes entries or changes the default runner.

**Use the faster runner for subsequent jobs.** Once the existing job and
benchmark have finished, run `./process.sh build` in the updated checkout.
Set `RUSLEX_OPENCODE_MODE=server` in `.env` or prefix a new command with it.
Remove the setting or use `standalone` to revert. A running container keeps
its original code and settings. Do not restart a completed rebuild. If a job
was interrupted, resume its original command with the same model, workspace,
strategy and approval revision. Runner choice does not change cache keys,
the learner policy or publication rules.

### Optional Google Antigravity provider

OpenCode remains the default and continues to use the existing login and
model IDs. To use a signed-in Google account through the official headless
Antigravity CLI instead, first finish or stop active jobs at a saved
checkpoint. On the VPS, with this branch checked out:

```bash
./process.sh build
./process.sh antigravity install
./process.sh antigravity auth
./process.sh antigravity status
./process.sh antigravity models
```

Only `install` downloads Google's CLI (from its
[official installer](https://antigravity.google/docs/getting-started/));
`auth` uses Google's [SSH login flow](https://antigravity.google/docs/install/).
Open the sign-in URL locally and paste the authorization code into your own
SSH terminal. Do not share the code or credentials. There is no Gemini API
key required for account login. The CLI and its dedicated profile persist in
`$DATA_ROOT/processing/state/antigravity`, separate from OpenCode. Protect
that directory like the other credentials. An image rebuild does not require
reinstallation; rerun `install` explicitly to upgrade the CLI when no
processing jobs are running.

Select the provider with the model ID, for example:

```bash
./process.sh quality run google_evidence_trial --kind evidence --max-items 10 \
  --model antigravity/gemini-4-hydrogen-medium
./process.sh quality run openai_evidence_trial --kind evidence --max-items 10 \
  --model openai/gpt-6.2-sol
```

Use a Gemini slug actually listed by `antigravity models` for your account.
These sample audits only save review proposals; do not apply the sample
audits. Compare their logged times, the actual proposals, and the amount of
manual review needed. Start with one worker before testing concurrency.

### Bounded processing concurrency

All book AI analysis stages and the individual quality, families, paronyms,
stress, OCR, enrichment and construction analysis commands accept
`--workers 1|2|3`. The default is unchanged (one worker). E.g.:

```sh
./process.sh book-run book3 --workers 3
./process.sh book-finish book3 --confirm --workers 3
./process.sh quality run audit_name --kind evidence --model openai/gpt-6.2-sol --workers 3
```

Worker containers share three request slots by default. An explicit
worker count from 4 to 12 on a persistent OpenCode learner job allows that
job to use additional slots up to the requested count. The slots use OS
locks in private provider state across providers and concurrent commands.
Waiting for quota does not occupy a slot. Promotion stays serial, and the
workspace lock rejects overlapping changes to the same book. Finish or
interrupt older workers before rebuilding the image. When changing the
worker count on resume, keep the audit names, model, verifier and original
evidence unchanged.

### Optional quota-only dual-provider processing

Single-provider processing remains the default. Once the short Gemini trial
above produces acceptable results, optionally set **both** variables in the
VPS project's `.env` (replace the placeholder with a model actually listed
by Antigravity):

```dotenv
RUSLEX_AI_PRIMARY_MODEL=openai/gpt-6.2-sol
RUSLEX_AI_FALLBACK_MODEL=antigravity/<tested-model-slug>
```

Rebuild the processing image once after installing this release. Continue
using the original audit name, command and **original requested model**.
Do not change a saved manifest or delete checkpoints. The worker prefers the
primary, switches to the other provider only for a recognized provider
rate/quota/overload cooldown, and returns to the primary when it recovers.
If both are limited, it automatically waits for the earliest reset. It does
not switch on invalid JSON, linguistic validation, authentication errors or
context limits; the existing validation/repair and batch reduction paths
remain responsible for those failures. An explicit independent
`--verify-model` disables fallback for the stages with that verifier,
including saved book settings, so a generator cannot substitute its verifier.

Only new or unfinished requests can use the fallback; no already-completed
audit is replayed. Saved manifests still identify the **requested** model.
New batch files record the actual model (and verifier/critic where applicable).
Private per-request receipts, with run/stage, model IDs, response identifiers
when present and prompt/response hashes, are appended to
`$DATA_ROOT/processing/provider-receipts/`. They do not contain source texts
or raw responses and are not exposed by the public site or removed by log
rotation. A receipt records a returned response, not an assertion that the
linguistic validator accepted it. Keep this directory with processing
checkpoints. Existing legacy batches are unchanged. Clear both variables to
return to single-provider processing on the next worker invocation.

The Processing page shows active and waiting jobs first, latest runs per
audit, and collapsible older runs. Progress counts describe the current
stage, not the whole book or the number of proposals applied. The latest
request model is not a claim that all parallel in-flight requests use that
model. When a run times out or stops, saved work remains resumable. The page
only reads sanitized snapshots; apply/confirm and all existing permissions
remain unchanged.

The offline tests simulate rate limits, resumption and model switching.
They do not verify real account eligibility, actual Gemini response quality
or quotas. Do not enable fallback before comparing real trial proposals.
Do not run competing writers on a single workspace.

## Diagnosing common failures

| Symptom | Check | Typical resolution |
| --- | --- | --- |
| Public 502 | `./manage.sh status`, `docker network inspect proxy` | Web container unhealthy or wrong Caddy upstream |
| Website works on 8790 but not HTTPS | Caddy snippet, `docker logs proxy-caddy-1` | DNS/TLS/Caddy route |
| Web fails at boot | `./manage.sh logs`, `./manage.sh check` | Missing data mount or permissions |
| Frontend build fails | `./manage.sh build`, npm lockfile, free memory | Fix Svelte errors, missing dependency, low RAM |
| Database locked | Active writer, pending SQLite transaction | Retry later, avoid simultaneous bulk promotion |
| OCR import detects changed page | Source differs from imported text | Correct source/edition; never overwrite silently |
| Promotion says live changed | A web user edited dictionary since workspace began | New workspace from fresh live snapshot |
| OpenCode `EACCES` under `/state` | `./process.sh doctor` | `./process.sh repair-state`, then retry `version` |
| OpenCode login/model fails | `./process.sh version`, `./process.sh auth`, model ID | Provider/CLI compatibility; test one small batch |
| Antigravity login/model fails | `./process.sh antigravity version`, `status`, `models` (same prefix) | Authenticate again with `./process.sh antigravity auth`; use a listed slug; retry a small audit |
| Restore refuses `-wal` or `-shm` | SQLite sidecar left after stop | Diagnose journal state before manual intervention |

## Maintenance schedule

- After every app release: `health`, browser smoke check, backup reference.
- Before every bulk import or promotion: review `plan`, verify backup and disk.
- Weekly: check disk, Docker logs, backup timestamps, and processor workspace
  size. Example: `du -sh /srv/data/ruslex/processing/*`.
- Monthly: apply supported OS and container security updates using your server
  guide, rebuild at a tested revision, verify off-site backup restorability.
- When retiring an app: unpublish/stop, preserve data and code backups, then
  remove containers separately. Never run `docker network rm proxy` to remove
  Ruslex; the network belongs to multiple projects.

## Ownership boundaries

Only the deployment operator should run `manage.sh` and `process.sh`.
Django permissions grant users editor/reviewer access **inside the website**.
That is a different layer from Linux filesystem permissions, Docker CLI
privileges, and the model-provider account.

### Combined AI review backups

[Combined review](BOOK_AUTOMATION.md#combine-saved-relationship-paronym-and-family-audits)
uses temporary disk space in the web container for each rehearsal. A confirmed
save creates a private lexicon-only SQLite backup under
`DATA_ROOT/lexicon/review-backups/before-ai-*.db` before writing decisions.
The application report identifies the file. A failed transaction can also
leave a verified pre-write backup. These files sit outside routine deployment
backup rotation. Include them in your storage reviews and keep the ordinary
two-database backups for full recovery.
