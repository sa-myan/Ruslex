# Ruslex — Russian lexicon

A personal Russian dictionary with Django 5.2, Svelte 5, SQLite and Docker
Compose. The app reuses the shared Caddy proxy. Use `./process.sh intelligent-review`
for a command-line rehearsal, `./process.sh intelligent-review batch` to clear
a manual backlog from saved votes, or [`./process.sh book-import … --guided`](docs/INTELLIGENT_REVIEW.md#import-a-book) to prepare a book and review the refreshed cards in one terminal session.
These commands run independently of the website.

## Start here

| You want to… | Read |
| --- | --- |
| Build book-based learner cards and extend them with each import | [C pilot](docs/INTELLIGENT_REVIEW.md#book-based-dictionary-with-independent-c-meanings) |
| Compare current, revised and independently generated meanings | [Three-way pilot](docs/INTELLIGENT_REVIEW.md#compare-the-current-dictionary-revisions-and-independent-drafts) |
| Run CLI reviews, optional model checks and book imports | [Intelligent review](docs/INTELLIGENT_REVIEW.md) |
| Track milestones, release criteria and the stabilization checklist | [Release plan](docs/ROADMAP.md) |
| Understand review queues, optional proofreading and Edit mode | [Review and editing](docs/REVIEW.md) |
| Upgrade the repaired app/database, audit evidence/examples, and verify behavior | [Core repair release](docs/CORE_REPAIR_RELEASE.md) |
| Browse and edit root families, prefix branches, and run their AI audit | [Word families](docs/WORD_FAMILIES.md) |
| Understand the VPS, Docker, Caddy and where files live | [VPS foundations](docs/VPS_FOUNDATIONS.md) |
| Finish the v2 pronunciation, abbreviation and forms release | [V2 release checklist](docs/RELEASE_V2.md) |
| Install, build, deploy or roll back the website | [Deployment](docs/DEPLOYMENT.md) |
| Import a new textbook in one isolated workspace | [Book automation (draft)](docs/BOOK_AUTOMATION.md) |
| Diagnose OCR, inspect forms, or run individual processing commands | [Book processing reference](docs/BOOK_PROCESSING.md) |
| Audit historical expressions and extract productive constructions | [Constructions](docs/CONSTRUCTIONS.md) |
| Generate and search Russian inflected forms | [Word forms](docs/WORD_FORMS.md) |
| Recognize abbreviations and review initialisms | [Abbreviations](docs/ABBREVIATIONS.md) |
| Allow or restrict public reading of all books | [Public book reading](docs/OPERATIONS.md#public-book-reading) |
| Back up, restore, disable, troubleshoot | [Operations](docs/OPERATIONS.md) |
| Understand code and data ownership | [Architecture](docs/ARCHITECTURE.md) |
| Audit existing words for paronyms and resume AI jobs after quotas | [Paronym review](docs/PARONYMS.md) |
| Run private read-only SQL queries and browse dictionary data | [Query console](docs/QUERY_CONSOLE.md) |
| Review stress and ё migration | [Pronunciation](docs/PRONUNCIATION.md) |
| Run verification and tests | [Tests](docs/TESTS.md) |
| Understand general Ubuntu/Docker hosting beyond Ruslex | [Reusable VPS guide](docs/VPS_WORKFLOW.md) |

## Everyday VPS commands

```bash
cd /srv/apps/ruslex
./manage.sh status
./manage.sh logs
./manage.sh backup
./manage.sh deploy      # controlled website release; Caddy untouched
./process.sh help       # OCR/AI staging and promotion, no always-on worker
./process.sh doctor     # check processing state directory permissions
./process.sh jobs       # active processing containers and latest progress
./process.sh logs       # recent processing runs, including failed/removed containers
```

Public route: `https://ruslex.2-29-159-213.sslip.io` (when published and DNS
resolves). Local-only diagnosis: `http://127.0.0.1:8790` from the VPS.

## Ownership model

- `/srv/apps/ruslex`: source code and deployment definitions, tracked in Git.
- `/srv/data/ruslex/lexicon/lexicon.db`: live dictionary, **never in Git**.
- `/srv/data/ruslex/admin/admin.sqlite3`: Django authentication, **never in Git**.
- `/srv/data/ruslex/ocr`: original OCR sources, **never in Git**.
- `/srv/data/ruslex/processing`: private workspaces and AI credentials.
- `/srv/proxy`: **shared** Caddy and certificates, independent of Ruslex.

The website has one always-on container. Svelte assets are compiled during
image build; Node is not a live web service. The AI processing image is built
separately, runs only on demand, has no public port, and its promotion service
has no network. Live dictionary promotion is append-only and refuses to
replace existing manual edits.

**Verification:** Python safety checks run without Docker. A complete Svelte
build, Django integration run, Docker processing image build and a real model
batch must still be verified on the VPS before treating a release or new-book
import as operationally validated.

### OpenRussian reference lookup

With your own old OpenRussian SQLite dump mounted at
`/srv/data/ruslex/reference/openrussian.db`, use
`./process.sh reference lookup читать` or `./process.sh reference audit`.
See `docs/OPENRUSSIAN.md`; this never modifies the live lexicon.
The separate `./process.sh stress` commands handle reviewed schema migration
and source-backed headword backfill. See `docs/PRONUNCIATION.md`.
