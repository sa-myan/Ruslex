<script lang="ts">
  import { onMount } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import { readState, writeState } from '../lib/pageState';

  type Entry = {
    id: number;
    lemma: string;
    pos: string;
    category: string;
    label: string | null;
    planet: boolean;
  };
  type Passage = {
    page_id: number;
    title: string;
    printed_page: number | null;
    pdf_page: number;
    surface: string;
    original?: string;
    start?: number;
    excerpt: string;
    prior: string[];
    disputed: boolean;
    can_link: boolean;
  };
  type Detail = {
    word: Entry;
    meanings: { meaning: string }[];
    passages: Passage[];
    snapshot: string;
    all_books: boolean;
    can_aside: boolean;
    reasons: string[];
  };
  const categories: Record<string, string> = {
    pending_or_deferred: 'Pending or deferred',
    missing_meaning: 'Missing meaning',
    other_unconfirmed: 'Other unconfirmed',
    no_provenance: 'No recorded source',
  };
  const endpoint = '/api/reference-review/gaps';
  let entries = $state<Entry[]>([]);
  let detail = $state<Detail | null>(null);
  let search = $state('');
  let category = $state('');
  let index = $state(0);
  let decision = $state('');
  let override = $state(false);
  const link = $derived(decision === 'approve' || decision === 'geography');
  let busy = $state(false);
  let message = $state('');
  let error = $state('');
  const controller = new AbortController();
  const selected = $derived(detail?.passages[index]);
  const visible = $derived(
    entries.filter(
      (e) =>
        (!category || e.category === category) &&
        (e.lemma.toLowerCase().includes(search.trim().toLowerCase()) ||
          String(e.id) === search.trim()),
    ),
  );
  function detailUrl(id: number, allBooks: boolean) {
    return endpoint + '/' + id + (allBooks ? '?all_books=1' : '');
  }
  async function select(id: number, allBooks = false) {
    busy = true;
    error = decision = '';
    override = false;
    detail = null;
    index = 0;
    try {
      detail = await request<Detail>(detailUrl(id, allBooks), { signal: controller.signal });
      writeState('gap-entry', id);
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
  async function load(preferred: number) {
    busy = true;
    error = decision = '';
    override = false;
    detail = null;
    try {
      entries = (await request<{ entries: Entry[] }>(endpoint, { signal: controller.signal }))
        .entries;
      const first = visible.find((e) => e.id === preferred) ?? visible[0];
      if (first) await select(first.id);
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
  onMount(() => {
    void load(readState('gap-entry', 0));
    return () => controller.abort();
  });
  async function save() {
    if (!detail || !decision || !selected || busy) return;
    const entry = detail.word;
    const next = visible.find((e) => e.id > entry.id)?.id ?? 0;
    const aside = !link;
    busy = true;
    error = message = '';
    try {
      await mutate(detailUrl(entry.id, detail.all_books), 'PATCH', {
        action: decision,
        index,
        snapshot: detail.snapshot,
        override,
      });
      message = aside
        ? 'Set aside ' + entry.lemma + '. No book link added.'
        : 'Linked ' + entry.lemma + ' to ' + selected.title + '.';
      await load(next);
    } catch (e) {
      error = errorMessage(e);
      decision = '';
    } finally {
      busy = false;
    }
  }
</script>

<div class="flex items-center justify-between gap-3 mb-3">
  <h2 class="text-2xl font-bold">Not from a book <span class="badge">{entries.length}</span></h2>
  <button class="btn btn-sm" disabled={busy} onclick={() => load(detail?.word.id ?? 0)}
    >Refresh</button
  >
</div>
<p class="text-sm opacity-75 mb-4">
  All entries left after excluding every book. Saved passages are leads. Confirm only the exact word
  and use shown here.
</p>
<div class="flex flex-wrap gap-2 mb-3">
  <input
    class="input input-bordered"
    placeholder="Find lemma or entry ID"
    aria-label="Find lemma or entry ID"
    bind:value={search}
    disabled={busy}
  />
  <select
    class="select select-bordered"
    aria-label="Gap category"
    bind:value={category}
    disabled={busy}
  >
    <option value="">All entries ({entries.length})</option>
    {#each Object.entries(categories) as [key, label]}
      <option value={key}>{label} ({entries.filter((e) => e.category === key).length})</option>
    {/each}
  </select>
</div>
<p role="status" class="text-sm mb-2">{busy ? 'Loading…' : message}</p>
{#if error}<p role="alert" class="alert alert-error">{error}</p>{/if}
<div class="grid gap-4 lg:grid-cols-[minmax(14rem,1fr)_minmax(0,2fr)]">
  <div class="surface max-h-52 lg:max-h-[65vh] overflow-auto p-1">
    {#each visible as e (e.id)}
      <button
        class="w-full text-left rounded-lg p-2 hover:bg-base-200"
        class:bg-base-200={detail?.word.id === e.id}
        aria-pressed={detail?.word.id === e.id}
        disabled={busy}
        onclick={() => select(e.id)}
      >
        <span lang="ru" class="font-semibold">{e.lemma}</span>
        <span class="text-xs opacity-60">{e.pos}</span>
        <span class="block text-xs opacity-70"
          >#{e.id} · {e.planet
            ? 'Planet'
            : e.label === 'geography'
              ? 'Place'
              : categories[e.category]}</span
        >
      </button>
    {:else}
      {#if !busy}<p class="p-3">No matching entries.</p>{/if}
    {/each}
  </div>
  {#if detail && visible.some((e) => e.id === detail?.word.id)}
    {@const w = detail.word}
    <section class="surface p-4 min-w-0">
      <h3 class="text-xl font-bold">
        <a class="link" href={'/word/' + w.id} target="_blank" rel="noopener noreferrer"
          >{w.lemma} ↗</a
        >
        <span class="badge badge-outline">{w.pos}</span>
        {#if w.label === 'geography'}<span class="badge">Place</span>{/if}
      </h3>
      <p class="my-2">{detail.meanings.map((m) => m.meaning).join(' · ') || 'No active meaning'}</p>
      {#if !w.planet}
        <button
          class="btn btn-sm mb-3"
          disabled={busy}
          onclick={() => select(w.id, !detail?.all_books)}
        >
          {detail.all_books ? 'Show saved sources' : 'Search all books'}
        </button>
        {#if detail.all_books}<p class="text-sm mb-2">
            Showing saved sources plus headword and saved inflection matches across all books.
          </p>{/if}
      {/if}
      {#if w.planet}
        <p>Planet names are outside this review.</p>
      {:else if selected}
        <select
          aria-label="Recorded passage"
          class="select select-bordered w-full"
          disabled={busy}
          bind:value={index}
          onchange={() => {
            decision = '';
            override = false;
          }}
        >
          {#each detail.passages as p, i}
            <option value={i}
              >{i + 1} / {detail.passages.length} · {p.title} · {p.printed_page ??
                'PDF ' + p.pdf_page} · {p.surface || 'No exact match'}</option
            >
          {/each}
        </select>
        <a
          class="link text-sm inline-block my-2"
          target="_blank"
          rel="noopener noreferrer"
          href={'/textbook-page/' + selected.page_id}
          >Open page {selected.printed_page ?? 'PDF ' + selected.pdf_page} ↗</a
        >
        {#if selected.original && selected.start !== undefined}
          {@const offset = Array.from(selected.excerpt)
            .slice(0, Math.min(selected.start, 135))
            .join('').length}
          <p lang="ru" class="whitespace-pre-wrap break-words border rounded-lg p-3">
            {selected.excerpt.slice(0, offset)}<mark>{selected.original}</mark
            >{selected.excerpt.slice(offset + selected.original.length)}
          </p>
        {:else}
          <p>The recorded form was not found on this page.</p>
        {/if}
        {#each selected.prior as reason}
          <p class="my-2 text-sm">Previous review — {reason}</p>
        {/each}
        {#if detail.reasons.length}
          <details class="my-2 text-sm">
            <summary>Entry review notes</summary>
            {#each detail.reasons as r}<p class="mt-2">{r}</p>{/each}
          </details>
        {/if}
        {#if selected.excerpt}
          <div class="flex gap-2 flex-wrap mt-4">
            {#if selected.can_link && w.label !== 'geography'}
              <button
                class="btn btn-sm btn-primary"
                disabled={busy}
                onclick={() => (decision = 'approve')}>Link to book</button
              >
            {/if}
            {#if selected.can_link && w.pos === 'NOUN'}
              <button
                class="btn btn-sm btn-outline"
                disabled={busy}
                onclick={() => (decision = 'geography')}>Link as place</button
              >
            {/if}
            {#if detail.can_aside && selected.can_link}
              <button class="btn btn-sm" disabled={busy} onclick={() => (decision = 'person')}
                >Person only</button
              >
              <button class="btn btn-sm" disabled={busy} onclick={() => (decision = 'organization')}
                >Organization only</button
              >
              <button class="btn btn-sm" disabled={busy} onclick={() => (decision = 'title')}
                >Title or brand only</button
              >
            {/if}
          </div>
          {#if !selected.can_link}<p class="text-sm mt-3">
              Check the headword, full phrase and part of speech before linking.
            </p>{/if}
          {#if decision}
            <div class="bg-base-200 p-3 rounded-lg mt-3">
              {#if decision === 'approve' || decision === 'geography'}
                <p>
                  Confirm «{selected.original}» as {w.lemma} ({w.pos}) {decision === 'geography'
                    ? 'in its geographical use'
                    : ''} in {selected.title}?
                </p>
                {#if selected.disputed}
                  <label class="flex items-start gap-2 mt-3 font-semibold">
                    <input
                      type="checkbox"
                      class="checkbox checkbox-sm"
                      bind:checked={override}
                      disabled={busy}
                    />
                    Override the prior objection for this link and keep its history.
                  </label>
                {/if}
              {:else}
                <p>
                  Set aside this entire entry under {decision === 'person'
                    ? 'People'
                    : decision === 'organization'
                      ? 'Organizations'
                      : 'Titles and brands'}? Check all recorded passages first. This removes it
                  from default vocabulary and keeps it in the names filter.
                </p>
              {/if}
              <div class="flex gap-2 mt-3">
                <button
                  class="btn btn-primary btn-sm"
                  disabled={busy || (link && selected.disputed && !override)}
                  onclick={save}>Confirm decision</button
                >
                <button class="btn btn-ghost btn-sm" disabled={busy} onclick={() => (decision = '')}
                  >Cancel</button
                >
              </div>
            </div>
          {/if}
        {/if}
      {:else}
        <p>No recorded passage. No book link can be confirmed.</p>
      {/if}
    </section>
  {:else if !busy && visible.length}
    <p class="p-4">Select an entry to inspect its sources.</p>
  {/if}
</div>
