# RusLex agent instructions

RusLex is a personal Russian lexicon for collecting study notes and reusable
linguistic data. Start with [README.md](README.md). Prefer small changes that
follow existing code and preserve the working import and review workflows.

## Where to work

- `backend/` contains Django and its dictionary API. `frontend/` contains the
  Svelte app. See [Architecture](docs/ARCHITECTURE.md) for their boundaries.
- `processing/` and `process.sh` handle OCR imports and AI jobs. `lexicon_core/`
  owns shared lexicon logic and schema repairs. Django migrations target the
  separate admin database.
- Update the relevant guide when you change a command, workflow, or operational
  requirement. Use the existing guides for detailed procedures.

## Data and operations

- Keep live SQLite files, backups, OCR input, processing workspaces, and
  credentials outside Git. Use fixtures or disposable database copies for tests.
- Preserve stable entry IDs, curated meanings, notes, provenance, and review
  decisions. Keep import promotion append-only and retain its baseline check
  and backup. Use the versioned migration path for lexicon schema changes.
- Keep AI calls in the on-demand worker. It reads the live lexicon and writes
  to its workspace. The offline promoter applies validated import results.
- Resume AI jobs with the saved workspace or audit name and model settings.
  Preserve completed checkpoints. See [Book automation](docs/BOOK_AUTOMATION.md)
  and [Operations](docs/OPERATIONS.md).
- Follow the [deployment guide](docs/DEPLOYMENT.md) and
  [core upgrade procedure](docs/CORE_REPAIR_RELEASE.md) for VPS work, including
  backups and handling active workers before a schema upgrade.

## Checks

- Run `python3 scripts/offline_checks.py` for Python and processing changes.
- For frontend changes, run `npm ci`, `npm run check`, `npm test`, and
  `npm run build` from `frontend/`.
- For Django API changes, run `PYTHONPATH=.:backend python3 scripts/ci_smoke_fixture.py`
  with the backend dependencies installed. On the configured VPS,
  `./manage.sh test` runs the smoke test against a disposable lexicon copy.
  See [Tests](docs/TESTS.md).
