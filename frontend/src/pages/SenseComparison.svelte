<script lang="ts">
  import { onMount } from 'svelte';
  import { request } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import type { LearnerGroup } from '../lib/types';
  type Card = {
    id: number;
    lemma: string;
    pos: string;
    source: string;
    before: {
      id: number;
      meaning: string;
      description: string;
      example?: [string, string] | null;
      patterns: string[];
      readings: string[];
      curated: boolean;
    }[];
    groups: LearnerGroup[];
    action: string;
    confidence: string;
    hold: string;
    reason: string;
    verified?: { accept: boolean; reason: string };
    saved_model?: string;
    links: number;
    examples: number;
  };
  type Preview = {
    available: boolean;
    mode: string;
    revision: string;
    active?: string;
    has_full: boolean;
    rows: Card[];
    matches: number;
    total: number;
    model: string;
    created: string;
    ready: number;
    held: number;
    recovered: number;
    reused: number;
    calls: number;
  };
  const actions: Record<string, string> = {
    group: 'Group uses',
    clarify: 'Clarify',
    keep: 'Keep',
    add: 'Add meaning',
    split: 'Separate meanings',
    review: 'Check evidence',
  };
  let report = $state.raw<Preview>();
  let busy = $state(false);
  let error = $state('');
  let query = $state(''),
    category = $state(''),
    mode = $state('');
  let page = $state(1);
  let pending: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout>;
  async function load(next = 1) {
    clearTimeout(timer);
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    busy = true;
    error = '';
    try {
      const data = await request<Preview>(
        '/api/review/senses?' +
          new URLSearchParams({ mode, q: query, filter: category, page: String(next) }),
        { signal: controller.signal },
      );
      if (!controller.signal.aborted) {
        report = data;
        page = next;
      }
    } catch (e) {
      if (!controller.signal.aborted) error = errorMessage(e);
    } finally {
      if (!controller.signal.aborted) busy = false;
    }
  }
  onMount(() => {
    void load();
    return () => {
      clearTimeout(timer);
      pending?.abort();
    };
  });
</script>

<section class="space-y-4" aria-label="Sense comparison">
  <div class="flex gap-2 items-center justify-between flex-wrap">
    <h2 class="text-2xl font-bold">Sense comparison</h2>
    <button
      class="btn btn-sm btn-outline"
      disabled={busy}
      onclick={() => {
        mode = '';
        void load();
      }}>Refresh</button
    >
  </div>
  {#if error}<p role="alert" class="alert alert-error">{error}</p>{/if}
  {#if busy}<p role="status">Loading comparison…</p>{/if}
  {#if report?.available}
    <div class="surface p-4 space-y-3">
      <div class="flex gap-2 flex-wrap items-center">
        <span class="kicker">{report.mode === 'pilot' ? 'Pilot' : 'Full dictionary'}</span>
        {#if report.has_full}
          <button
            class="btn btn-ghost btn-sm"
            onclick={() => {
              mode = report?.mode === 'pilot' ? 'full' : 'pilot';
              query = '';
              category = '';
              void load();
            }}
          >
            {report.mode === 'pilot' ? 'View full review' : 'View pilot'}
          </button>
        {/if}
      </div>
      <p class="text-lg font-semibold">
        {report.total} entries · {report.ready} proposed changes · {report.held} held
      </p>
      <p class="text-sm">
        {#if report.mode === 'pilot'}Sample only. No changes have been applied.
        {:else if report.active === report.revision}This reading view is active.
        {:else}Preview only. Publication requires terminal confirmation.{/if}
        Original meanings, examples and relationships retain their IDs.
      </p>
      <p class="text-xs opacity-70">
        {report.model} · {report.calls} calls · {report.reused} cached answers · {report.recovered ??
          0} saved suggestions · {report.revision.slice(0, 12)}
      </p>
    </div>
    <div class="flex gap-2 flex-wrap items-center">
      <input
        class="input grow min-w-0 w-36"
        type="search"
        placeholder="Find a word or ID"
        aria-label="Find a word or ID"
        bind:value={query}
        oninput={() => {
          clearTimeout(timer);
          timer = setTimeout(() => void load(), 220);
        }}
      />
      <select
        class="select w-auto max-w-full"
        aria-label="Filter comparisons"
        value={category}
        onchange={(e) => {
          category = e.currentTarget.value;
          void load();
        }}
      >
        <option value="">All entries</option>
        <option value="ready">Proposed changes</option>
        <option value="held">Held for review</option>
        <option value="simple">One original meaning</option>
        <option value="complex">Three or more meanings</option>
        {#each Object.entries(actions) as [value, label]}<option {value}>{label}</option>{/each}
      </select>
      <span class="text-sm opacity-70">{report.matches} matches</span>
    </div>
    {#each report.rows as card (card.id)}
      <article class="surface p-4 sm:p-5 space-y-3">
        <div class="flex flex-wrap items-center gap-2">
          <a
            href={'/word/' + card.id}
            class="russian text-xl font-semibold link link-primary"
            target="_blank"
            rel="noopener noreferrer">{card.lemma} ↗</a
          >
          <span class="opacity-60 text-xs">{card.pos} · #{card.id}</span>
          <span class="badge badge-outline ml-auto">{actions[card.action]}</span>
        </div>
        <div class="grid gap-3 md:grid-cols-2 text-sm">
          <div class="rounded-xl bg-base-200/60 p-3 space-y-3">
            <h3 class="text-xs font-semibold uppercase tracking-wide">
              {card.saved_model ? 'Saved suggestion · unconfirmed' : 'Before'}
            </h3>
            {#each card.before as s, i}
              <div>
                <strong>{i + 1}. {s.meaning}</strong>
                {#if s.curated}<span class="badge badge-sm">Reviewed</span>{/if}
                {#if s.description}<p class="opacity-80">{s.description}</p>{/if}
                {#if s.example}
                  <div class="my-2 border-l-2 border-base-300 pl-2">
                    <p class="russian" lang="ru">{s.example[0]}</p>
                    <p class="opacity-75">{s.example[1]}</p>
                  </div>
                {/if}
                {#if s.readings.length || s.patterns.length}<p class="russian mt-1">
                    {[...s.readings, ...s.patterns].join(' · ')}
                  </p>{/if}
              </div>
            {:else}<p>No active meaning</p>{/each}
          </div>
          <div class="rounded-xl border border-primary/30 p-3 space-y-3">
            <h3 class="text-xs font-semibold uppercase tracking-wide text-primary">
              Proposed learner view
            </h3>
            {#each card.groups as g, i}
              <div>
                <strong>{i + 1}. {g.meaning}</strong>
                {#if g.alternatives.length}<p class="opacity-80">
                    {g.alternatives.join(' · ')}
                  </p>{/if}
                {#each g.usage as note}<p class="mt-1">{note}</p>{/each}
                <p class="text-xs opacity-60 mt-1">
                  {g.ids.length
                    ? 'From ' +
                      g.ids
                        .map((id) => '#' + (card.before.findIndex((s) => s.id === id) + 1))
                        .join(', ')
                    : 'New suggestion'}
                </p>
              </div>
            {:else}<p>
                {card.action === 'keep'
                  ? 'Keep the original meanings and examples.'
                  : 'No replacement proposed.'}
              </p>{/each}
          </div>
        </div>
        <p class="text-sm">{card.reason}</p>
        {#if card.hold}<p class="text-sm pl-2 border-l-2 border-warning">
            <b>Held</b> · {card.hold}
          </p>{/if}
        <details class="text-xs">
          <summary class="cursor-pointer opacity-70"
            >{card.examples} examples · {card.links} links · {card.confidence} confidence</summary
          >
          {#if card.verified}<p class="pt-2">Second reading · {card.verified.reason}</p>{/if}
          <p class="pt-2">
            {card.saved_model
              ? 'Saved by ' + card.saved_model
              : 'Source meaning IDs · ' + card.before.map((s) => s.id).join(', ')}
          </p>
        </details>
      </article>
    {/each}
    {#if report.matches > 24}
      <nav class="flex justify-between items-center gap-2">
        <button class="btn btn-outline" disabled={busy || page === 1} onclick={() => load(page - 1)}
          >Previous</button
        >
        <span>{page} / {Math.ceil(report.matches / 24)}</span>
        <button
          class="btn btn-outline"
          disabled={busy || page * 24 >= report.matches}
          onclick={() => load(page + 1)}>Next</button
        >
      </nav>
    {/if}
  {:else if report && !busy}
    <p class="surface p-4">
      No sample yet. Run <code>./process.sh senses pilot</code> in the server terminal, then refresh.
    </p>
  {/if}
</section>
