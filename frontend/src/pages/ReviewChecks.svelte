<script lang="ts">
  import { onMount } from 'svelte';
  import { request } from '../lib/http';
  import { errorMessage } from '../lib/errors';

  type Word = { id: number; lemma: string };
  type Gap = Word & { pos: string; status: string; prior: number };
  type Finding = {
    key: string;
    kind: string;
    status: string;
    words: Word[];
    flags: string[];
    meanings?: string[];
    date?: string;
    placement?: { label: string; prefix: string; branch: string }[];
    advice?: { vote: string; reason: string };
  };
  type Report = {
    missing: Gap[];
    items: Finding[];
    totals: { links: number; decisions: number; families: number };
    model?: string;
    created?: string;
    matched: number;
  };
  let { inspect }: { inspect: (key: string) => void } = $props();
  let report = $state.raw<Report>();
  let error = $state('');
  let busy = $state(false);
  let search = $state('');
  let mode = $state('all');
  let limit = $state(40);
  const normalize = (s: string) => s.toLowerCase().replaceAll('ё', 'е').replaceAll('\u0301', '');
  const items = $derived(
    (report?.items ?? []).filter((i) => {
      if (mode === 'ai' && !i.advice) return false;
      if (mode === 'past' && !['approved', 'rejected', 'auto_applied'].includes(i.status))
        return false;
      if (mode === 'live' && i.status !== 'live') return false;
      const text = normalize(
        [i.key, i.kind, i.status, ...i.words.map((w) => w.lemma), ...i.flags].join(' '),
      );
      return normalize(search)
        .trim()
        .split(/\s+/)
        .every((t) => text.includes(t));
    }),
  );
  const gaps = $derived(
    (report?.missing ?? []).filter((w) =>
      normalize(w.lemma + ' ' + w.id).includes(normalize(search.trim())),
    ),
  );
  async function load() {
    busy = true;
    error = '';
    try {
      report = await request<Report>('/api/review/checks');
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
  onMount(() => {
    void load();
  });
</script>

<section class="surface p-4 sm:p-6 space-y-4">
  <div class="flex flex-wrap gap-2 items-center justify-between">
    <h2 class="text-xl font-bold">Review checks</h2>
    <button class="btn btn-outline btn-sm" disabled={busy} onclick={load}>Refresh</button>
  </div>
  <p class="text-sm">
    These checks never change a decision. A warning can also reflect a later edit.
  </p>
  {#if error}<p role="alert">{error}</p>{/if}
  {#if busy}<p role="status">Checking the dictionary…</p>
  {:else if report}
    <p class="text-sm opacity-75">
      {report.totals.links} links · {report.totals.decisions} relationship decisions · {report
        .totals.families} family decisions
    </p>
    {#if report.model}
      <p class="text-xs opacity-70">
        {report.model} · {report.matched} current matches · {report.created}
      </p>
    {/if}
    <div class="flex flex-wrap gap-2">
      <select
        class="select w-auto max-w-full"
        aria-label="Show checks"
        bind:value={mode}
        onchange={() => (limit = 40)}
      >
        <option value="all">All findings ({report.items.length})</option>
        <option value="past">Past decisions</option>
        <option value="ai">AI flags ({report.items.filter((i) => i.advice).length})</option>
        <option value="live">Other live links</option>
        <option value="missing">Missing meanings ({report.missing.length})</option>
      </select>
      <input
        class="input grow w-36 min-w-0"
        type="search"
        aria-label="Search checks"
        placeholder="Search words or IDs"
        bind:value={search}
        oninput={() => (limit = 40)}
      />
    </div>
    <div class="divide-y divide-base-300">
      {#if mode === 'missing'}
        {#each gaps.slice(0, limit) as word (word.id)}
          <a class="block py-3" target="_blank" rel="noopener noreferrer" href={'/word/' + word.id}>
            <strong class="russian link link-primary">{word.lemma} ↗</strong>
            <span class="text-xs opacity-70">
              #{word.id} · {word.pos} · {word.status}{word.prior
                ? ' · Check archived or blank meanings'
                : ''}</span
            >
          </a>
        {:else}<p class="py-3">No matching gaps.</p>{/each}
      {:else}
        {#each items.slice(0, limit) as i (i.key)}
          <details class="py-3">
            <summary class="cursor-pointer">
              <strong class="russian">{i.words.map((w) => w.lemma).join(' → ')}</strong>
              <span class="text-xs opacity-75">{i.kind} · {i.status} · {i.key}</span>
              {#if i.advice}<span class="badge badge-outline badge-sm">AI flag</span>{/if}
            </summary>
            <div class="mt-3 space-y-2 text-sm">
              {#if i.meanings}<p>{i.meanings.join(' ↔ ')}</p>{/if}
              {#each i.placement ?? [] as m}<p>
                  {[m.label, m.prefix, m.branch].filter(Boolean).join(' · ')}
                </p>{/each}
              {#each i.flags as f}<p>{f}</p>{/each}
              {#if i.advice}<p>
                  <strong>AI suggests {i.advice.vote}.</strong>
                  {i.advice.reason}
                </p>{/if}
              <div class="flex gap-3 flex-wrap items-center">
                {#if ['approved', 'rejected', 'auto_applied'].includes(i.status)}
                  <button class="btn btn-sm btn-outline" onclick={() => inspect(i.key)}
                    >Inspect decision</button
                  >
                {/if}
                {#each i.words as w}
                  <a
                    class="link link-primary"
                    target="_blank"
                    rel="noopener noreferrer"
                    href={'/word/' + w.id}>{w.lemma} ↗</a
                  >
                {/each}
              </div>
            </div>
          </details>
        {:else}<p class="py-3">No matching findings.</p>{/each}
      {/if}
    </div>
    {#if (mode === 'missing' ? gaps.length : items.length) > limit}
      <button class="btn btn-outline w-full" onclick={() => (limit += 40)}>Show more</button>
    {/if}
  {/if}
</section>
