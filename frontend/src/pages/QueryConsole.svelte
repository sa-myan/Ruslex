<script lang="ts">
  import { onMount, onDestroy } from 'svelte';
  import { request } from '../lib/http';
  import { errorMessage, isAbortError } from '../lib/errors';
  import { displayCell, resultRows, resultCsv, type QueryResult } from '../lib/queryResults';

  type Schema = {
    tables: { name: string; columns: { name: string; type: string }[] }[];
    limits: { max_rows: number; default_rows: number; seconds: number; result_bytes: number };
    examples: { name: string; sql: string }[];
  };
  let schema = $state<Schema | null>(null);
  let sql = $state('');
  let limit = $state(200);
  let result = $state<QueryResult | null>(null);
  let filter = $state('');
  let sortColumn = $state<number | null>(null);
  let ascending = $state(true);
  let busy = $state(false);
  let error = $state('');
  let schemaError = $state('');
  const schemaController = new AbortController();
  let controller: AbortController | undefined;
  let rows = $derived(resultRows(result?.rows ?? [], filter, sortColumn, ascending));

  onMount(() => {
    void request<Schema>('/api/query-console', { signal: schemaController.signal })
      .then((value) => {
        schema = value;
        if (!sql.trim()) sql = value.examples[0]?.sql ?? '';
      })
      .catch((err) => {
        if (!isAbortError(err)) schemaError = errorMessage(err);
      });
  });
  onDestroy(() => {
    schemaController.abort();
    controller?.abort();
  });

  async function run(): Promise<void> {
    if (busy || !sql.trim()) return;
    busy = true;
    error = '';
    result = null;
    controller = new AbortController();
    try {
      result = await request<QueryResult>('/api/query-console', {
        method: 'POST',
        signal: controller.signal,
        body: JSON.stringify({ sql, limit }),
      });
      filter = '';
      sortColumn = null;
      ascending = true;
    } catch (err) {
      if (!isAbortError(err)) error = errorMessage(err);
    } finally {
      busy = false;
    }
  }
  function sort(index: number): void {
    ascending = sortColumn === index ? !ascending : true;
    sortColumn = index;
  }
  function download(): void {
    if (!result) return;
    const url = URL.createObjectURL(
      new Blob([resultCsv(result.columns, rows)], { type: 'text/csv;charset=utf-8' }),
    );
    const link = document.createElement('a');
    link.href = url;
    link.download = 'ruslex-query.csv';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
</script>

<svelte:head><title>Query console | Ruslex</title></svelte:head>

<div class="mb-6">
  <p class="kicker">Dictionary data</p>
  <h2 class="text-2xl font-bold">Query console</h2>
  <p class="text-sm opacity-70 mt-2">
    Run a read-only SQL query against the lexicon. SELECT, joins and WITH queries are supported.
  </p>
</div>

<section class="surface p-4 sm:p-5 space-y-4" aria-label="SQL editor">
  {#if schema?.examples.length}
    <div class="flex flex-wrap items-center gap-2">
      <span class="text-sm opacity-70">Presets</span>
      {#each schema.examples as example}
        <button
          class="btn btn-sm btn-outline"
          disabled={busy}
          onclick={() => {
            sql = example.sql;
          }}>{example.name}</button
        >
      {/each}
    </div>
  {/if}
  <label class="field block">
    <span class="text-sm font-semibold">SQL query</span>
    <textarea
      class="textarea textarea-bordered w-full font-mono text-sm mt-2"
      rows="14"
      bind:value={sql}
      spellcheck="false"
      autocapitalize="off"
      autocomplete="off"
      aria-describedby="query-help"
      onkeydown={(event) => {
        if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
          event.preventDefault();
          void run();
        }
      }}
    ></textarea>
  </label>
  <div class="flex items-center gap-3 flex-wrap">
    <button class="btn btn-primary" disabled={busy || !sql.trim()} onclick={() => void run()}>
      {#if busy}<span class="loading loading-spinner loading-xs" aria-hidden="true"></span>{/if}
      {busy ? 'Running…' : 'Run query'}
    </button>
    <label class="flex items-center gap-2 text-sm"
      >Row limit
      <select class="select select-bordered select-sm" bind:value={limit} disabled={busy}>
        {#each [100, 200, 500, 1000] as value}<option {value}>{value}</option>{/each}
      </select>
    </label>
    <span class="text-xs opacity-60">Ctrl / ⌘ + Enter</span>
  </div>
  <p id="query-help" class="text-xs opacity-65">
    One query per run. Results are capped at {schema?.limits.max_rows ?? 1000} rows, {schema?.limits
      .seconds ?? 2} seconds and 1 MB. Database changes are disabled.
  </p>
  {#if error}<p class="text-error text-sm whitespace-pre-wrap" role="alert">{error}</p>{/if}
</section>

{#if result}
  <section class="surface p-4 sm:p-5 mt-5" aria-label="Query results" aria-live="polite">
    <div class="flex flex-wrap items-center justify-between gap-3 mb-4">
      <div>
        <h3 class="font-semibold">Results</h3>
        <p class="text-sm opacity-65">
          {rows.length} of {result.row_count} returned rows · {result.elapsed_ms} ms
        </p>
      </div>
      <div class="flex flex-wrap gap-2 items-center">
        <label class="input input-bordered input-sm"
          ><span class="sr-only">Filter results</span><input
            type="search"
            placeholder="Filter results…"
            bind:value={filter}
          /></label
        >
        <button class="btn btn-outline btn-sm" onclick={download} disabled={!rows.length}
          >Download CSV</button
        >
      </div>
    </div>
    {#if result.truncated}
      <p class="text-warning text-sm mb-3" role="status">
        Results were truncated at the {result.truncation_reason === 'size_limit'
          ? '1 MB size limit'
          : `${result.row_limit}-row limit`}. Add a filter or LIMIT/OFFSET to retrieve another
        slice.
      </p>
    {/if}
    <div
      class="query-table-wrap overflow-auto rounded-lg border border-base-300"
      role="region"
      aria-label="Scrollable query table"
    >
      <table class="table table-zebra table-sm query-table">
        <thead class="sticky top-0 bg-base-200 z-10">
          <tr
            ><th scope="col" class="opacity-60">#</th>
            {#each result.columns as name, index}
              <th
                scope="col"
                aria-sort={sortColumn === index ? (ascending ? 'ascending' : 'descending') : 'none'}
              >
                <button class="text-left font-semibold" onclick={() => sort(index)}
                  >{name || '(unnamed)'}
                  {sortColumn === index ? (ascending ? '↑' : '↓') : ''}</button
                >
              </th>
            {/each}
          </tr>
        </thead>
        <tbody>
          {#each rows as row, rowIndex}
            <tr
              ><th scope="row" class="opacity-50 tabular-nums">{rowIndex + 1}</th>
              {#each row as cell}<td
                  class="align-top whitespace-pre-wrap break-words"
                  class:font-mono={typeof cell === 'number'}
                >
                  {#if cell === null}<span class="opacity-45 italic">NULL</span>
                  {:else if cell === ''}<span class="opacity-45 italic">(empty)</span>
                  {:else}{displayCell(cell)}{/if}
                </td>{/each}
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
    {#if !result.rows.length}<p class="py-5 text-sm opacity-70">The query returned no rows.</p>
    {:else if !rows.length}<p class="py-5 text-sm opacity-70">
        No returned rows match this filter.
      </p>{/if}
  </section>
{/if}

<section class="surface p-4 sm:p-5 mt-5" aria-label="Schema reference">
  <details>
    <summary class="font-semibold cursor-pointer"
      >Database schema {schema ? `(${schema.tables.length} tables/views)` : ''}</summary
    >
    {#if schemaError}<p class="text-error text-sm mt-3" role="alert">{schemaError}</p>{/if}
    {#if schema}<div class="grid gap-4 mt-4 sm:grid-cols-2 xl:grid-cols-3">
        {#each schema.tables as table}
          <div class="bg-base-200 rounded-lg p-3 min-w-0">
            <h4 class="font-mono text-sm font-semibold break-all">{table.name}</h4>
            <ul class="text-xs font-mono opacity-70 mt-2 space-y-1">
              {#each table.columns as column}<li class="break-words">
                  {column.name} <span class="opacity-60">{column.type}</span>
                </li>{/each}
            </ul>
          </div>
        {/each}
      </div>{/if}
  </details>
</section>

<style>
  .query-table-wrap {
    max-height: 65vh;
  }
  .query-table {
    min-width: 100%;
    width: max-content;
  }
  .query-table td {
    min-width: 7rem;
    max-width: 30rem;
    overflow-wrap: anywhere;
  }
  .query-table th {
    max-width: 30rem;
    overflow-wrap: anywhere;
  }
</style>
