# Ruslex frontend developer guide

The Svelte frontend is deliberately a small client-rendered application. It does not need
SvelteKit, a frontend API server, or a custom state-management framework. **All Svelte
components use Svelte 5 runes mode** (`$props`, `$state`, `$derived`, and `$effect` where
necessary) and event-handler attributes (`onclick`, `onsubmit`, etc.). These are supported
by the application's existing Svelte 5 dependency; no framework upgrade is required.

## Modern Svelte conventions

- Declare component inputs in a typed `Props` interface and destructure them with `$props()`.
  Optional props with defaults must remain optional in the interface.
- Use `$state` for **mutable UI state** (input values, open panels, fetched results).
  Keep request versions, abort controllers, and timers as ordinary local variables.
- Use `$derived` for **pure computed values** (visible senses, filtered relations,
  available tags). Avoid copying computed data into separate mutable state.
- Use `$effect` only for synchronization with external state such as `document.body`,
  or a narrowly scoped mode transition. Effects are **not** a substitute for `$derived`.
- Keep existing Svelte stores in `lib/session.ts`, `lib/theme.ts`, and `lib/navigation.ts`.
  The `$store` subscription syntax is supported in runes-mode components. There is no
  need to rewrite stable cross-component state while migrating component syntax.
- Use `onclick`, `oninput`, `onchange`, and `onsubmit`. For forms, call
  `event.preventDefault()` explicitly before invoking the async save function.
- `onMount` and `onDestroy` remain supported and useful for one-time initialization,
  browser listeners and cleanup. Do not add effects just to replace them stylistically.
- Keep network request cancellation, confirmation, and error reporting unchanged.
  Runes are a reactivity change, **not** a reason to restructure business logic.

**Regression check:** `npm run check && npm test && npm run build`.
The `svelte5-components.test.ts` test compiles each `.svelte` file with Svelte's own
compiler and fails if legacy component syntax returns.

## Source layout

| Location | Responsibility |
| --- | --- |
| `src/lib/http.ts` | HTTP requests, CSRF token, typed errors |
| `src/lib/session.ts` | Current user, review permissions and Edit mode |
| `src/lib/navigation.ts` | Browser history and route store |
| `src/lib/errors.ts` | Safe error messages and abort detection |
| `src/lib/searchFilters.ts` | Restrict status filters to reviewers and exclude hidden entries |
| `src/lib/types.ts` | Django API response/request types |
| `src/lib/externalLinks.ts` | Built-in external dictionary URLs |
| `src/components/layout/Sidebar.svelte` | Desktop/portrait navigation, account controls |
| `src/pages/Entry.svelte` | Entry loading, save confirmation, page composition |
| `src/components/entry/*` | Identity, external links, expression components |
| `src/components/SenseCard.svelte` | Sense editing and composition |
| `src/components/TagPicker.svelte` | Existing/new tag selection |
| `src/components/RecordList.svelte` | Patterns and examples |
| `src/components/RelationList.svelte` | Whole-entry/sense-level relationships |

Import directly from
`http`, `session` or `navigation` directly, not add new responsibilities to `api.ts`.

## Editing rules

- Follow the [review and editing matrix](REVIEW.md). Use `canReview` for
  vocabulary and construction decisions, `canEdit` for specialist queues
  and `editMode` for direct editing and creation. Check any new shortcut or
  bulk decision that could create an entry. Keep API authorization independent.
- Exercise the real routes and sidebar in [reviewAccess.test.ts](../frontend/tests/reviewAccess.test.ts).

- Writes go through Django; the browser never writes SQLite directly.
- `Entry.saveChange()` clears stale notifications before submitting a mutation.
- A save is only acknowledged after both the API request **and** a fresh entry fetch succeed.
- A failed mutation must leave its editor open and show the error.
- Child editors get a refresh/save callback rather than duplicating global notification state.
- Hidden entries stay excluded from normal search, regardless of the last review status filter.
- Sense-specific relationships must stay attached to their individual senses.
- Avoid fake `Summary` values cast with `as Summary`; use the `EntryReference` type.

## Async requests

- Search/entry pickers use `AbortController` and a request version number to avoid stale results.
- Errors can be arbitrary JavaScript values. Use `errorMessage()` rather than `as Error`.
- A canceled search is not displayed as a server error.
- Disable submission buttons for longer operations where duplicate submission would be harmful.

## Development

Inside `frontend/`:

```bash
npm install           # initial setup, or npm ci once package-lock.json is committed
npm run check         # Svelte and TypeScript diagnostics
npm test              # Vitest unit tests
npm run build         # production frontend build
npm run format        # consistently format Svelte/TS/CSS files with Prettier
npm run format:check  # report files that need formatting
```

This change includes package.json updates but **not a generated package-lock.json**,
because npm dependencies are unavailable in the authoring environment. Generate and
commit the lockfile from a machine with npm access (`npm install --package-lock-only`),
then prefer `npm ci` for deterministic builds. A lockfile created with one npm version
should be verified against your Docker Node version.

A full browser regression check is still needed: portrait drawer/keyboard navigation,
search/review status, sense and relation editing, tag selection, successful/failed saves,
external links, and all-reference pagination. Backend routes and database schema were not
changed in this refactor.

## Design decisions

- Keep the DOM and visible workflow stable, and make internal responsibilities clearer.
- Prefer explicit functions over one-line callbacks and unchecked type assertions.
- Avoid introducing extra libraries without a demonstrated need.
- Keep API transport separate from writable UI stores.
- Refactor one behavior at a time; ensure a test covers regressions before changing it again.
