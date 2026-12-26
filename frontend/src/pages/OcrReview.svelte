<script lang="ts">
  import { editMode } from '../lib/session';
  import EvidenceText from '../components/EvidenceText.svelte';
  import { reviewEvidenceHref } from '../lib/evidence';
  import { readState, writeState } from '../lib/pageState';
  import { onMount } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import ReviewActions from '../components/ReviewActions.svelte';

  type Analysis = { lemma: string; pos: string; entry_type?: string; known?: boolean };
  type Item = {
    id: number;
    surface: string;
    status: string;
    reason: string;
    book_title: string;
    book_edition: string;
    analyses: Analysis[];
    evidence: { page_id: number; pdf_page: number; printed_page: number; context: string }[];
  };
  type Result = { item: Item | null; total: number; counts: Record<string, number> };
  let queue = $state<'pending' | 'done'>(readState('ocr-queue', 'pending'));
  let result = $state<Result | null>(null);
  let after = $state(readState('ocr-after', 0));
  let choice = $state('');
  let custom = $state(false);
  let manualLemma = $state('');
  let manualPOS = $state('NOUN');
  let manualKind = $state('word');
  let note = $state('');
  $effect(() => {
    writeState('ocr-after', after);
    writeState('ocr-queue', queue);
    if (result?.item) writeState(`ocr-note:${result.item.id}`, note);
  });

  let busy = $state(false);
  let error = $state('');
  let notice = $state('');
  let seq = 0;
  onMount(() => {
    void load();
  });
  async function load(): Promise<void> {
    const current = ++seq;
    busy = true;
    error = '';
    try {
      const res = await request<Result>(`/api/ocr-review/next?queue=${queue}&after=${after}`);
      if (current === seq) {
        result = res;
        choice = '';
        custom = false;
        manualLemma = '';
        manualPOS = 'NOUN';
        manualKind = 'word';
        note = readState(`ocr-note:${res.item?.id}`, '');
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
    if (!id || busy) return;
    after = id;
    void load();
  }
  async function decide(action: 'admit' | 'exclude'): Promise<void> {
    const item = result?.item;
    if (!item || busy || (action === 'admit' && !$editMode)) return;
    if (action === 'admit' && !custom && choice === '') {
      error = 'Select a verified dictionary analysis before admitting this form.';
      return;
    }
    if (action === 'admit' && custom && !manualLemma.trim()) {
      error = 'Enter the verified canonical Russian headword.';
      return;
    }
    busy = true;
    error = '';
    notice = '';
    try {
      await mutate(`/api/ocr-review/${item.id}/decision`, 'PATCH', {
        action,
        ...(action === 'admit'
          ? custom
            ? {
                manual_identity: { lemma: manualLemma, pos: manualPOS, entry_type: manualKind },
              }
            : { analysis_index: Number(choice) }
          : {}),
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

<svelte:head
  ><title
    >{result?.item ? `${result.item.surface} · OCR review | Ruslex` : 'OCR review | Ruslex'}</title
  ></svelte:head
>

<div class="mb-6">
  <p class="kicker">Ambiguous textbook forms</p>
  <h2 class="text-2xl font-bold">OCR exceptions</h2>
  <p class="text-sm opacity-70 mt-2">
    Only uncertain OCR classifications appear here. Admit using an existing morphological analysis,
    or exclude an OCR artifact. Neither action approves a new dictionary word as fully reviewed.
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
      <p class="text-xs opacity-60">
        {item.book_title}{item.book_edition ? ` · ${item.book_edition}` : ''}
      </p>
      <h3 class="russian text-3xl font-bold">{item.surface}</h3>
      {#if item.reason}<p class="text-sm opacity-80">{item.reason}</p>{/if}
      <ReviewActions
        subject={item.surface}
        {busy}
        actions={item.status === 'needs_review'
          ? [
              {
                label: 'Admit form',
                key: 'a',
                variant: 'btn-success',
                disabled:
                  !$editMode || (!custom && choice === '') || (custom && !manualLemma.trim()),
                run: () => decide('admit'),
              },
              {
                label: 'Exclude OCR',
                key: 'r',
                variant: 'btn-error',
                run: () => decide('exclude'),
              },
              { label: 'Skip', key: 's', variant: 'btn-ghost', run: skip },
            ]
          : [{ label: 'Next', key: 's', run: skip }]}
      />
      {#if item.status === 'needs_review'}
        {#if !$editMode}
          <p class="text-sm">
            Turn on Edit mode to admit a form. Admission can create a dictionary entry.
          </p>
        {/if}
        <label class="field w-full">
          <span>Reason (optional)</span>
          <textarea
            class="textarea textarea-bordered w-full"
            rows="2"
            maxlength="1000"
            bind:value={note}
          ></textarea>
        </label>
      {/if}
      {#each item.evidence as source}
        <div class="border-t border-base-300 py-2">
          <p class="text-xs opacity-60">
            PDF {source.pdf_page} · Printed {source.printed_page} ·
            <a
              class="link link-primary"
              href={reviewEvidenceHref(source.page_id, 'ocr', item.id, item.surface)}
              target="_blank"
              rel="noopener noreferrer">Full page ↗</a
            >
          </p>
          <p class="russian"><EvidenceText text={source.context} surface={item.surface} /></p>
        </div>
      {/each}
      {#if item.status === 'needs_review'}
        <label class="field w-full">
          <span>Dictionary analysis</span>
          <select
            class="select select-bordered w-full"
            bind:value={choice}
            disabled={custom && $editMode}
          >
            <option value="">Select an analysis</option>
            {#each item.analyses as analysis, i}
              <option value={String(i)}>
                {analysis.lemma} · {analysis.pos} · {analysis.entry_type ?? 'word'}
              </option>
            {/each}
          </select>
        </label>
        {#if $editMode}
          <label class="flex gap-2 items-center text-sm">
            <input type="checkbox" class="checkbox checkbox-sm" bind:checked={custom} />
            Correct lemma absent: enter a manually verified identity
          </label>
          {#if custom}
            <div class="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <label class="field"
                ><span>Canonical headword</span>
                <input
                  class="input input-bordered"
                  bind:value={manualLemma}
                  placeholder="Русское слово"
                /></label
              >
              <label class="field"
                ><span>Dictionary POS</span>
                <select class="select select-bordered" bind:value={manualPOS}>
                  {#each ['NOUN', 'VERB', 'ADJF', 'ADJS', 'ADVB', 'NPRO', 'NUMR', 'INFN', 'PREP', 'CONJ', 'PRCL', 'INTJ', 'PRED', 'COMP', 'OTHER'] as pos}
                    <option value={pos}>{pos}</option>
                  {/each}
                </select></label
              >
              <label class="field"
                ><span>Entry type</span>
                <select class="select select-bordered" bind:value={manualKind}>
                  <option value="word">Word</option>
                  <option value="abbreviation">Abbreviation</option>
                </select></label
              >
            </div>
            <p class="text-xs opacity-70">
              Only use a manual identity when the textbook context confirms it. New words still need
              vocabulary review.
            </p>
          {/if}
        {/if}
      {:else}
        <p class="text-sm opacity-70">Recorded classification: {item.status}</p>
      {/if}
    </div>
  {:else if result}
    <p class="mt-5 opacity-70">No items in this queue.</p>
  {/if}
</section>
