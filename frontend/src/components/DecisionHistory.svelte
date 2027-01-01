<script lang="ts" generics="Item extends { id: number; status?: string; review_status?: string }">
  import { onMount, type Snippet } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import ReviewActions from './ReviewActions.svelte';

  const labels = { approved: 'Approved', rejected: 'Rejected', auto_applied: 'Automatic' };
  type Row = {
    id: number;
    original?: number;
    category?: string;
    source: string;
    target?: string;
    kind?: string;
    status: keyof typeof labels;
    decided_at: string | null;
  };
  let {
    endpoint,
    focusId,
    historyQuery = '',
    details,
    onUndone,
    saving = $bindable(false),
  }: {
    endpoint: string;
    focusId?: number;
    historyQuery?: string;
    details: Snippet<[Item]>;
    onUndone: (id: number) => void;
    saving?: boolean;
  } = $props();

  let rows = $state.raw<Row[]>([]);
  let loading = $state(true);
  let listError = $state('');
  let query = $state('');
  let status = $state('');
  let limit = $state(40);
  let selected = $state<number | null>(null);
  let item = $state.raw<Item | null>(null);
  let error = $state('');
  let current: AbortController | undefined;

  function normalize(value: string) {
    return value.toLowerCase().replaceAll('ё', 'е').replaceAll('\u0301', '');
  }
  const terms = $derived(
    normalize(query)
      .split(/[\s→↔/]+/)
      .filter(Boolean),
  );
  const matches = $derived(
    rows.filter((row) => {
      if (status && status !== row.status) return false;
      if (!terms.length) return true;
      if (/^#\d+$/.test(query)) return query === '#' + (row.original ?? row.id);
      const text = normalize(
        [row.source, row.target, row.kind, '#' + (row.original ?? row.id)].join(' '),
      );
      return terms.every((term) => text.includes(term));
    }),
  );

  function close() {
    current?.abort();
    selected = null;
    item = null;
    error = '';
  }
  function reset() {
    close();
    limit = 40;
  }
  async function load() {
    reset();
    const controller = new AbortController();
    current = controller;
    loading = true;
    listError = '';
    try {
      const result = await request<Row[]>(endpoint + '/history' + historyQuery, {
        signal: controller.signal,
      });
      if (!controller.signal.aborted) {
        rows = result;
        if (focusId && !query) {
          const row = rows.find((r) => r.id === focusId);
          if (row) {
            query = '#' + (row.original ?? row.id);
            loading = false;
            await toggle(row);
          } else listError = 'The saved decision has changed. Refresh the checks.';
        }
      }
    } catch (e) {
      if (!controller.signal.aborted) listError = errorMessage(e);
    } finally {
      if (!controller.signal.aborted) loading = false;
    }
  }
  onMount(() => {
    void load();
    return () => current?.abort();
  });

  async function toggle(row: Row) {
    if (saving) return;
    const collapse = selected === row.id;
    close();
    if (collapse) return;
    selected = row.id;
    const controller = new AbortController();
    current = controller;
    try {
      const result = await request<{ item: Item | null }>(endpoint + '/history/' + row.id, {
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      const detail = result.item;
      if (detail?.id !== row.id || (detail.review_status ?? detail.status) !== row.status)
        throw new Error('This decision changed. Refresh the list.');
      item = detail;
    } catch (e) {
      if (!controller.signal.aborted) error = errorMessage(e);
    }
  }

  async function undo() {
    if (!item || item.id !== selected || saving) return;
    const id = item.id;
    saving = true;
    error = '';
    try {
      await mutate(endpoint + '/' + id + '/decision', 'PATCH', {
        action: 'undo',
        expected_status: item.review_status ?? item.status,
      });
      saving = false;
      onUndone(id);
    } catch (e) {
      saving = false;
      error = errorMessage(e);
    }
  }
</script>

<section class="mt-4" aria-label="Decision history">
  <div class="flex flex-wrap gap-2">
    <input
      type="search"
      class="input grow min-w-0 w-40"
      placeholder="Search words"
      aria-label="Search decisions"
      bind:value={query}
      oninput={reset}
      disabled={saving || loading}
    />
    <select
      class="select w-auto"
      aria-label="Decision status"
      bind:value={status}
      onchange={reset}
      disabled={saving || loading}
    >
      <option value="">All decisions</option>
      {#each Object.entries(labels) as [value, label]}
        {#if value !== 'auto_applied' || rows.some((r) => r.status === value)}
          <option {value}>{label}</option>
        {/if}
      {/each}
    </select>
  </div>
  {#if loading}
    <p class="py-4" role="status">Loading decisions…</p>
  {:else}
    <div class="flex items-center justify-between my-2">
      <span class="text-sm opacity-70" role="status"
        >{matches.length} of {rows.length} · newest first</span
      >
      <button class="btn btn-ghost btn-sm" onclick={load} disabled={saving}>Refresh</button>
    </div>
    {#if listError}
      <p role="alert" class="alert alert-error">{listError}</p>
    {:else}
      <ul class="divide-y divide-base-300">
        {#each matches.slice(0, limit) as row (row.id)}
          {@const expanded = row.id === selected}
          <li>
            <button
              class="flex w-full text-left items-center gap-2 py-3 rounded-lg hover:bg-base-200"
              class:bg-base-200={expanded}
              disabled={saving}
              aria-expanded={expanded}
              onclick={() => toggle(row)}
            >
              <span class="grow min-w-0 break-words">
                <span class="russian font-semibold"
                  >{row.source}{row.target ? ' → ' + row.target : ''}</span
                >
                <span class="block text-xs opacity-65 mt-1"
                  >{row.kind ? row.kind + ' · ' : ''}{row.category === 'paronyms'
                    ? 'P'
                    : row.original
                      ? 'R'
                      : ''}#{row.original ?? row.id}</span
                >
              </span>
              <span
                class="badge badge-sm shrink-0"
                class:badge-error={row.status === 'rejected'}
                class:badge-success={row.status === 'approved'}>{labels[row.status]}</span
              >
              <span class="mr-1" aria-hidden="true">{expanded ? '▾' : '▸'}</span>
            </button>
            {#if expanded}
              <div class="pb-4 px-1">
                {#if error}<p role="alert" class="alert alert-error mt-2">{error}</p>{/if}
                {#if item}
                  {#if row.decided_at}<p class="text-xs opacity-70 mt-2">
                      {new Date(
                        row.decided_at.replace(' ', 'T') +
                          (row.decided_at.includes('T') ? '' : 'Z'),
                      ).toLocaleString()}
                    </p>{/if}
                  <ReviewActions
                    subject={row.source + (row.target ? ' → ' + row.target : '')}
                    busy={saving}
                    actions={[{ label: 'Undo decision', key: 'u', run: undo }]}
                  />
                  {@render details(item)}
                {:else if !error}
                  <p class="py-3" role="status">Loading decision…</p>
                {/if}
              </div>
            {/if}
          </li>
        {:else}
          <li class="text-sm py-4">
            {rows.length ? 'No matching decisions.' : 'No saved decisions yet.'}
          </li>
        {/each}
      </ul>
      {#if matches.length > limit}
        <button class="btn btn-outline w-full mt-2" disabled={saving} onclick={() => (limit += 40)}
          >Show more</button
        >
      {/if}
    {/if}
  {/if}
</section>
