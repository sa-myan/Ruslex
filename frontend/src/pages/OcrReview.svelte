<script lang="ts">
  import { onMount } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';

  type Analysis = { lemma: string; pos: string; entry_type?: string; known?: boolean };
  type Item = {
    id: number; surface: string; status: string; reason: string;
    book_title: string; book_edition: string; analyses: Analysis[];
    evidence: { pdf_page: number; printed_page: number; context: string }[];
  };
  type Result = { item: Item | null; total: number; counts: Record<string, number> };
  let queue = $state<'pending' | 'done'>('pending');
  let result = $state<Result | null>(null);
  let after = $state(0);
  let choice = $state('');
  let note = $state('');
  let busy = $state(false);
  let error = $state('');
  let notice = $state('');
  let seq = 0;
  onMount(() => { void load(); });
  async function load(): Promise<void> {
    const current = ++seq;
    busy = true;
    error = '';
    try {
      const res = await request<Result>(`/api/ocr-review/next?queue=${queue}&after=${after}`);
      if (current === seq) {
        result = res;
        choice = '';
        note = '';
      }
    } catch (err) {
      if (current === seq) error = errorMessage(err);
    } finally {
      if (current === seq) busy = false;
    }
  }
  function changeQueue(): void {
    after = 0;
    result = null;
    void load();
  }
  function skip(): void {
    const id = result?.item?.id;
    if (!id) return;
    after = id;
    void load();
  }
  async function decide(action: 'admit' | 'exclude'): Promise<void> {
    const item = result?.item;
    if (!item || busy) return;
    if (action === 'admit' && choice === '') {
      error = 'Select a verified dictionary analysis before admitting this form.';
      return;
    }
    busy = true;
    error = '';
    notice = '';
    try {
      await mutate(`/api/ocr-review/${item.id}/decision`, 'PATCH', {
        action,
        ...(action === 'admit' ? { analysis_index: Number(choice) } : {}),
        note,
      });
      notice = action === 'admit' ? 'Form admitted with textbook evidence.' : 'OCR form excluded.';
      after = item.id;
      busy = false;
      await load();
    } catch (err) {
      error = errorMessage(err);
      busy = false;
    }
  }
</script>

<div class="mb-6">
  <p class="kicker">Ambiguous textbook forms</p>
  <h2 class="text-2xl font-bold">OCR exceptions</h2>
  <p class="text-sm opacity-70 mt-2">
    Only uncertain OCR classifications appear here. Admit using an existing
    morphological analysis, or exclude an OCR artifact. Neither action approves a
    new dictionary word as fully reviewed.
  </p>
</div>
<section class="surface p-4 sm:p-5">
  <div class="flex justify-between items-center gap-3 flex-wrap">
    <label class="field">
      <span>Queue</span>
      <select bind:value={queue} onchange={changeQueue}>
        <option value="pending">Unresolved</option>
        <option value="done">Previously classified</option>
      </select>
    </label>
    <span class="badge badge-outline">{result?.total ?? '—'} items</span>
  </div>
  {#if error}<p class="text-error mt-4" role="alert">{error}</p>{/if}
  {#if notice}<p class="text-success mt-4" role="status">{notice}</p>{/if}
  {#if busy}<span class="loading loading-spinner mt-4" aria-label="Loading"></span>{/if}
  {#if result?.item}
    {@const item = result.item}
    <div class="mt-5 space-y-4">
      <p class="text-xs opacity-60">{item.book_title}{item.book_edition ? ` · ${item.book_edition}` : ''}</p>
      <h3 class="russian text-3xl font-bold">{item.surface}</h3>
      {#if item.reason}<p class="text-sm opacity-80">{item.reason}</p>{/if}
      {#each item.evidence as source}
        <div class="border-t border-base-300 py-2">
          <p class="text-xs opacity-60">PDF {source.pdf_page} · Printed {source.printed_page}</p>
          <p class="russian">{source.context}</p>
        </div>
      {/each}
      {#if item.status === 'needs_review'}
        <label class="field w-full">
          <span>Dictionary analysis</span>
          <select class="select select-bordered w-full" bind:value={choice}>
            <option value="">Select an analysis</option>
            {#each item.analyses as analysis, i}
              <option value={String(i)}>
                {analysis.lemma} · {analysis.pos} · {analysis.entry_type ?? 'word'}
              </option>
            {/each}
          </select>
        </label>
        <p class="text-xs opacity-70">
          If the correct lemma is absent, leave this unresolved and use the existing terminal review workflow.
        </p>
        <label class="field w-full">
          <span>Reason (optional)</span>
          <textarea class="textarea textarea-bordered w-full" rows="2" maxlength="1000" bind:value={note}></textarea>
        </label>
        <div class="flex gap-2 flex-wrap">
          <button class="btn btn-success" disabled={busy || choice === ''} onclick={() => decide('admit')}>Admit form</button>
          <button class="btn btn-error" disabled={busy} onclick={() => decide('exclude')}>Exclude OCR</button>
          <button class="btn btn-ghost" disabled={busy} onclick={skip}>Skip</button>
        </div>
      {:else}
        <p class="text-sm opacity-70">Recorded classification: {item.status}</p>
        <button class="btn btn-ghost" onclick={skip}>Next</button>
      {/if}
    </div>
  {:else if result}
    <p class="mt-5 opacity-70">No items in this queue.</p>
  {/if}
</section>
