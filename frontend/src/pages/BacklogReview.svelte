<script lang="ts">
  import { onMount } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';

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
  type Batch = {
    id: string;
    model: string;
    updated: number;
    total: number;
    count: number;
  } & (
    | { status: 'review'; changes: Change[]; ticket: string }
    | { status: 'complete'; applied: number; backup: string }
  );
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

  async function run(action: 'load' | 'preview' | 'apply') {
    if (busy) return;
    const current = batch;
    if (action === 'apply' && (!confirming || current?.status !== 'review' || !current.count))
      return;
    confirming = false;
    error = '';
    busy = {
      load: 'Loading saved review',
      preview: 'Checking saved results against the dictionary',
      apply: 'Backing up and saving decisions',
    }[action];
    try {
      const result =
        action === 'load'
          ? await request<Result>(endpoint)
          : await mutate<Result>(
              endpoint,
              'POST',
              action === 'apply' && current?.status === 'review'
                ? { action, ticket: current.ticket, count: current.count }
                : { action },
            );
      batch = result.batch;
      query = filter = '';
      expanded = false;
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = '';
    }
  }
</script>

<section aria-label="Saved review" aria-busy={!!busy} class="mb-6 pb-5 border-b border-base-300">
  <div class="flex items-center justify-between flex-wrap gap-2 mb-3">
    <h4 class="font-semibold">Manual review queue</h4>
    <button class="btn btn-ghost btn-sm" disabled={!!busy} onclick={() => run('load')}
      >Reload</button
    >
  </div>
  {#if busy}
    <p class="text-sm flex items-center gap-2 py-3" role="status">
      <span class="loading loading-spinner loading-sm"></span>{busy}…
    </p>
  {/if}
  {#if error}
    <p class="alert alert-error mb-3" role="alert">{error}</p>
  {/if}
  {#if batch}
    <div class="rounded-xl border border-base-300 p-4 bg-base-200/40">
      <div class="flex gap-3 items-start justify-between flex-wrap">
        <div>
          <p class="kicker">
            {batch.status === 'complete'
              ? 'Saved'
              : batch.count
                ? 'Ready to apply'
                : 'No decisions ready'}
          </p>
          <p class="font-bold text-2xl mt-1">{batch.count} of {batch.total} decisions</p>
          <p class="text-sm opacity-75">
            {batch.total - batch.count}
            {batch.status === 'complete' ? 'left' : 'will stay'} in manual review
          </p>
        </div>
        {#if batch.status === 'review' && batch.count && !confirming}
          <button
            class="btn btn-primary"
            disabled={!!busy || !!error}
            onclick={() => (confirming = true)}>Apply {batch.count} decisions</button
          >
        {/if}
      </div>
      {#if batch.status === 'complete'}
        <p class="text-sm mt-3 break-words" role="status">
          {batch.applied} decisions saved. Backup <code>{batch.backup}</code>
        </p>
      {:else if confirming}
        <div
          class="bg-base-100 border border-primary/40 rounded-lg mt-3 p-3"
          role="group"
          aria-label="Confirm batch"
        >
          <p class="font-semibold">Save all {batch.count} decisions to the dictionary?</p>
          <p class="text-sm my-2">
            RusLex will recheck the full batch and create a backup first. Search and filters only
            change the view.
          </p>
          <div class="flex flex-wrap gap-2">
            <button class="btn btn-primary" onclick={() => run('apply')}
              >Confirm and save {batch.count}</button
            >
            <button class="btn btn-outline" onclick={() => (confirming = false)}>Cancel</button>
          </div>
        </div>
      {/if}
      <p class="text-xs mt-3 opacity-70 break-all">
        {batch.model} · {new Date(batch.updated * 1000).toLocaleString()} · {batch.id}
      </p>
    </div>
    {#if groups.length}
      <div class="divide-y divide-base-300 mt-3">
        {#each groups as [name, n] (name)}
          <button
            class="flex w-full items-center justify-between gap-3 text-left text-sm py-2 hover:text-primary"
            aria-pressed={expanded && filter === name}
            onclick={() => {
              filter = name;
              expanded = true;
              query = '';
            }}
          >
            <span>{name}</span><span class="font-semibold tabular-nums">{n} ›</span>
          </button>
        {/each}
      </div>
      <button
        class="btn btn-outline btn-sm mt-3"
        aria-expanded={expanded}
        onclick={() => {
          expanded = !expanded;
          query = filter = '';
        }}
      >
        {expanded ? 'Hide decisions' : 'Inspect decisions'}
      </button>
      {#if expanded}
        <div class="flex flex-wrap gap-2 my-3">
          <input
            class="input input-sm grow min-w-0"
            type="search"
            aria-label="Search decisions"
            placeholder="Find a word or family"
            bind:value={query}
          />
          <select
            class="select select-sm max-w-full"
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
    {/if}
  {:else if !busy && !error}
    <p class="text-sm mb-3">
      Check saved AI results for family, relationship and paronym decisions.
    </p>
  {/if}
  {#if !confirming}
    <div class="mt-4 flex gap-2 items-center flex-wrap">
      <button
        class="btn btn-sm"
        class:btn-primary={!batch}
        class:btn-outline={!!batch}
        disabled={!!busy}
        onclick={() => run('preview')}>Prepare from saved results</button
      >
      <span class="text-xs opacity-70">No new AI calls</span>
    </div>
  {/if}
</section>
