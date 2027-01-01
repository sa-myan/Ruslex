<script lang="ts">
  import { onMount } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';

  type Queue = { id: string; label: string; pending: number; deferred: number };
  let {
    queues = [],
    open,
    refresh,
  }: {
    queues?: Queue[];
    open?: (id: string) => void;
    refresh?: () => Promise<void>;
  } = $props();
  const manual = $derived(
    queues.filter(
      (q) => ['relationships', 'paronyms', 'families'].includes(q.id) && q.pending + q.deferred > 0,
    ),
  );
  const remaining = $derived(manual.reduce((n, q) => n + q.pending + q.deferred, 0));

  type Change = {
    key: string;
    category: string;
    kind: string;
    label: string;
    count: number;
    words: { id: number; lemma: string }[];
    parent: string | null;
    prefix: string | null;
    branch: string | null;
    meanings: (string | null)[];
    explanation: string | null;
    family: string | null;
    reason: string;
    effect: string;
  };
  type Batch =
    | { id: string; status: 'running' | 'failed' }
    | ({
        id: string;
        model: string;
        updated: number;
        total: number;
        count: number;
      } & (
        | { status: 'review'; changes: Change[]; ticket: string }
        | { status: 'complete'; applied: number; backup: string }
      ));
  type Result = { batch: Batch | null };

  const endpoint = '/api/review/backlog';
  let batch = $state<Batch | null>(null);
  let busy = $state('');
  let error = $state('');
  let confirming = $state(false);
  let query = $state('');
  let filter = $state('');
  let expanded = $state(false);

  const rows = $derived(batch?.status === 'review' ? batch.changes : []);
  const groups = $derived.by(() => {
    const result = new Map<string, number>();
    for (const row of rows) {
      const name = groupName(row);
      result.set(name, (result.get(name) ?? 0) + row.count);
    }
    return Array.from(result).sort((a, b) => b[1] - a[1]);
  });
  const matches = $derived(
    rows.filter(
      (row) =>
        (!filter || groupName(row) === filter) &&
        [row.label, row.family, row.parent, row.key]
          .join(' ')
          .toLowerCase()
          .includes(query.trim().toLowerCase()),
    ),
  );

  function groupName(row: Change) {
    return row.category[0].toUpperCase() + row.category.slice(1) + ' · ' + row.kind;
  }

  onMount(() => {
    void run('load');
  });

  async function run(action: 'load' | 'reload' | 'apply') {
    if (busy) return;
    const current = batch;
    if (action === 'apply' && (!confirming || current?.status !== 'review' || !current.count))
      return;
    confirming = false;
    error = '';
    busy = {
      load: 'Loading saved review',
      reload: 'Loading saved review',
      apply: 'Backing up and saving decisions',
    }[action];
    try {
      const result =
        action === 'apply' && current?.status === 'review'
          ? await mutate<Result>(endpoint, 'POST', {
              action,
              ticket: current.ticket,
              count: current.count,
            })
          : await request<Result>(endpoint);
      if (action !== 'load') void refresh?.();
      batch = result.batch;
      query = filter = '';
      expanded = false;
    } catch (e) {
      batch = null;
      error = errorMessage(e);
    } finally {
      busy = '';
    }
  }
</script>

<section aria-label="Saved review" aria-busy={!!busy}>
  {#if busy}
    <p class="text-sm flex items-center gap-2 py-3" role="status">
      <span class="loading loading-spinner loading-sm"></span>{busy}…
    </p>
  {:else if error}
    <p class="alert alert-error mb-3" role="alert">{error}</p>
    <p class="text-sm">Reload to check the latest batch before continuing.</p>
  {:else if batch?.status === 'running'}
    <p role="status">A batch is in progress. Reload when the terminal finishes.</p>
  {:else if batch?.status === 'failed'}
    <p role="alert">This batch stopped. Check the run in the server terminal before retrying.</p>
    <code class="text-xs break-all">{batch.id}</code>
  {:else}
    {#if batch?.status === 'review' && batch.count}
      <p class="font-semibold text-lg">{batch.count} of {batch.total} decisions ready</p>
      <p class="text-sm opacity-75 mt-1">
        {batch.total - batch.count} would stay in manual review.
      </p>
      {#if confirming}
        <div
          class="border border-primary rounded-xl p-3 mt-4"
          role="group"
          aria-label="Confirm batch"
        >
          <p class="font-semibold">Save all {batch.count} decisions?</p>
          <p class="text-sm my-2">
            RusLex will recheck every decision and create a backup. This includes items hidden by
            filters.
          </p>
          <div class="flex gap-2 flex-wrap">
            <button class="btn btn-primary" onclick={() => run('apply')}
              >Confirm and save {batch.count}</button
            >
            <button class="btn btn-outline" onclick={() => (confirming = false)}>Cancel</button>
          </div>
        </div>
      {:else}
        <div class="flex flex-wrap gap-2 mt-4">
          <button class="btn btn-primary" onclick={() => (confirming = true)}
            >Apply {batch.count} decisions</button
          >
          <button
            class="btn btn-outline"
            aria-expanded={expanded}
            onclick={() => {
              expanded = !expanded;
              query = filter = '';
            }}>{expanded ? 'Hide decisions' : 'Inspect decisions'}</button
          >
        </div>
      {/if}
      {#if expanded}
        <p class="mt-3 text-sm">
          Filters change the view only. Confirmation saves the whole batch.
        </p>
        <div class="flex flex-wrap gap-2 my-3">
          <input
            class="input input-sm w-full min-w-0"
            type="search"
            aria-label="Search decisions"
            placeholder="Find a word or family"
            bind:value={query}
          />
          <select
            class="select select-sm w-full min-w-0"
            aria-label="Filter decisions"
            bind:value={filter}
          >
            <option value="">All changes</option>
            {#each groups as [name] (name)}<option value={name}>{name}</option>{/each}
          </select>
        </div>
        <div
          class="max-h-96 overflow-y-auto border border-base-300 rounded-lg divide-y divide-base-300"
        >
          {#each matches as row (row.key)}
            <article class="p-3 text-sm">
              <p class="text-xs opacity-70">
                {groupName(row)}{row.count > 1 ? ' · ' + row.count + ' decisions' : ''}
              </p>
              <p class="font-semibold text-base russian">
                {row.parent ? row.parent + ' → ' : ''}{row.label}{row.family
                  ? ' (' + row.family + ')'
                  : ''}
              </p>
              {#if row.prefix || row.branch}
                <p class="text-xs my-1">
                  Proposed branch · {row.prefix || 'No prefix'} · {row.branch || 'None'}
                </p>
              {/if}
              {#each row.meanings ?? [] as meaning, i}
                {#if meaning}<p class="text-sm">{row.words[i]?.lemma} · {meaning}</p>{/if}
              {/each}
              {#if row.explanation}<p class="my-1">{row.explanation}</p>{/if}
              {#if row.effect}<p class="my-1">{row.effect}</p>{/if}
              <p class="opacity-80 break-words">{row.reason}</p>
              <div class="flex gap-3 mt-2 flex-wrap">
                {#each row.words as word}
                  <a
                    class="link link-primary russian"
                    href={'/word/' + word.id}
                    target="_blank"
                    rel="noopener">{word.lemma} ↗</a
                  >
                {/each}
              </div>
            </article>
          {:else}
            <p class="p-4 text-sm">No decisions match this filter.</p>
          {/each}
        </div>
      {/if}
    {:else}
      {#if batch?.status === 'complete'}
        <p class="text-lg font-semibold text-success" role="status">
          {batch.applied} decisions saved
        </p>
      {:else if batch?.status === 'review'}
        <p role="status">No decisions ready to apply in this batch.</p>
      {:else}
        <p>No batch prepared. You can continue manual review.</p>
      {/if}
      {#if queues.length}
        <p class="mt-2 text-sm">
          {remaining} pending or deferred across families and relationships (including paronyms).
        </p>
        {#if open}
          <div class="mt-3 divide-y divide-base-300">
            {#each manual as q (q.id)}
              <button
                class="flex w-full gap-2 items-center justify-between text-left text-sm py-3 hover:text-primary"
                onclick={() => open?.(q.id)}
              >
                <span>{q.label}</span><span class="shrink-0 tabular-nums"
                  >{q.pending}{q.deferred ? ' + ' + q.deferred + ' deferred' : ''} →</span
                >
              </button>
            {/each}
          </div>
        {/if}
      {/if}
    {/if}
    {#if batch?.status === 'review' || batch?.status === 'complete'}
      <details class="mt-3 text-xs opacity-80">
        <summary class="py-2 cursor-pointer"
          >Batch details · {new Date(batch.updated * 1000).toLocaleDateString()}</summary
        >
        <p class="break-all">{batch.model} · {new Date(batch.updated * 1000).toLocaleString()}</p>
        <p class="break-all">Run <code>{batch.id}</code></p>
        {#if batch.status === 'complete'}<p class="break-all">
            Backup <code>{batch.backup}</code>
          </p>{/if}
        {#each groups as [name, n] (name)}
          <div class="flex justify-between gap-3 mt-2">
            <span>{name}</span><strong class="tabular-nums">{n}</strong>
          </div>
        {/each}
      </details>
    {/if}
  {/if}
  {#if !confirming && !busy}
    <button class="btn btn-ghost btn-sm mt-2" onclick={() => run('reload')}>Reload</button>
  {/if}
</section>
