<script lang="ts">
  import { readState, writeState } from '../lib/pageState';
  import { onMount } from 'svelte';
  import { request } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import { canEdit, canReview } from '../lib/session';
  import FastReview from './Review.svelte';
  import PronunciationReview from './PronunciationReview.svelte';
  import ConstructionReview from './ConstructionReview.svelte';
  import SenseCleanup from './SenseCleanup.svelte';
  import RelationshipReview from './RelationshipReview.svelte';
  import FamilyReview from './FamilyReview.svelte';
  import OcrReview from './OcrReview.svelte';
  import ReferenceReview from './ReferenceReview.svelte';
  import SenseComparison from './SenseComparison.svelte';
  import ReviewChecks from './ReviewChecks.svelte';
  import AIReview from './AIReview.svelte';

  type Category = {
    id: string;
    label: string;
    pending: number;
    deferred: number;
    available: boolean;
  };
  type Inbox = { categories: Category[]; pending: number; deferred: number; note: string };
  let focusId = $state<number>();
  function inspect(key: string) {
    const family = key.startsWith('F');
    const id = Number(key.slice(1));
    focusId = family ? id : 2 * id + Number(key.startsWith('P'));
    if (!family) writeState('rel-kind', '');
    writeState(family ? 'family-queue' : 'rel-queue:links', 'done');
    selected = family ? 'families' : 'relationships';
  }
  let report = $state<Inbox | null>(null);
  let selected = $state(readState('review-category', ''));
  $effect(() => writeState('review-category', selected));
  let error = $state('');
  let busy = $state(false);
  let requestId = 0;

  onMount(() => {
    void refresh();
  });
  async function refresh(): Promise<void> {
    const current = ++requestId;
    busy = true;
    error = '';
    try {
      const next = await request<Inbox>('/api/review/inbox');
      if (current === requestId) report = next;
    } catch (err) {
      if (current === requestId) error = errorMessage(err);
    } finally {
      if (current === requestId) busy = false;
    }
  }
  function open(category: string): void {
    selected = category;
    if (category === 'ai') void refresh();
  }
  function back(): void {
    focusId = undefined;
    selected = '';
    void refresh();
  }
</script>

<svelte:head
  ><title
    >{selected
      ? `${report?.categories.find((c) => c.id === selected)?.label ?? (selected === 'ai' ? 'AI second pass' : selected)} · Review inbox | Ruslex`
      : 'Review inbox | Ruslex'}</title
  ></svelte:head
>

{#if selected !== 'ai'}
  <div class="mb-6">
    <p class="kicker">Review desk</p>
    <h2 class="text-3xl font-bold">Review inbox</h2>
    <p class="text-sm opacity-70 mt-2">
      Choose a queue to review pending decisions.
      {#if $canReview}For optional proofreading, open <a class="link" href="/content-review"
          >Review when convenient</a
        >.{/if}
    </p>
  </div>
{/if}
{#if selected}
  <div class="mb-5 flex gap-2 items-center">
    <button class="btn btn-outline btn-sm" onclick={back}>← Review inbox</button>
    {#if selected !== 'ai'}<span class="text-sm opacity-60"
        >{report?.categories.find((c) => c.id === selected)?.label ?? selected}</span
      >{/if}
  </div>
  {#key selected}
    {#if selected === 'ai' && $canEdit}
      {#if error}<div class="alert alert-error mb-3" role="alert">{error}</div>{/if}
      <AIReview queues={busy || error ? [] : (report?.categories ?? [])} {open} {refresh} />
    {:else if selected === 'senses' && $canEdit}
      <SenseComparison />
    {:else if selected === 'checks' && $canEdit}
      <ReviewChecks {inspect} />
    {:else if selected === 'references' && $canEdit}
      <ReferenceReview />
    {:else if selected === 'ocr' && $canEdit}
      <OcrReview />
    {:else if selected === 'lexemes' && $canReview}
      <FastReview />
    {:else if selected === 'constructions' && $canReview}
      <ConstructionReview />
    {:else if selected === 'pronunciations' && $canEdit}
      <PronunciationReview />
    {:else if selected === 'meanings' && $canEdit}
      <SenseCleanup />
    {:else if selected === 'paronyms' && $canEdit}
      <RelationshipReview unified initialKind="paronym" />
    {:else if selected === 'families' && $canEdit}
      <FamilyReview {focusId} />
    {:else if selected === 'relationships' && $canEdit}
      <RelationshipReview unified {focusId} />
    {:else}
      <div class="surface p-5">You do not have permission for this review type.</div>
    {/if}
  {/key}
{:else}
  {#if error}<div class="alert alert-error mb-5" role="alert">{error}</div>{/if}
  {#if busy}<span class="loading loading-spinner mb-3" aria-label="Loading inbox"></span>{/if}
  {#if report}
    <section class="surface p-4 sm:p-5">
      <div class="flex items-center justify-between gap-3 mb-5 flex-wrap">
        <div>
          <p class="text-sm opacity-70">Available reviews</p>
          <p class="text-3xl font-bold">{report.pending}</p>
          <p class="text-sm opacity-60">{report.deferred} deferred</p>
        </div>
        <div class="flex flex-wrap gap-2">
          {#if $canEdit}
            <button class="btn btn-outline btn-sm" onclick={() => open('senses')}
              >Sense comparison</button
            >
            <button class="btn btn-outline btn-sm" onclick={() => open('checks')}
              >Review checks</button
            >
            <button class="btn btn-outline btn-sm" onclick={() => open('ai')}>AI second pass</button
            >
          {/if}
          <button class="btn btn-outline btn-sm" onclick={() => void refresh()}>Refresh</button>
        </div>
      </div>
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
        {#each report.categories as category (category.id)}
          <button
            class="p-4 border border-base-300 rounded-xl text-left hover:border-primary focus-visible:outline-primary"
            disabled={!category.available}
            onclick={() => open(category.id)}
          >
            <div class="flex justify-between gap-2 font-semibold">
              <span>{category.label}</span>
              <span class="badge badge-outline">{category.pending}</span>
            </div>
            <p class="text-xs opacity-65 mt-2">
              {#if !category.available}Not initialized{:else if category.pending === 0}
                No new exceptions{:else}Items awaiting a decision{/if}
              {#if category.deferred}
                · {category.deferred} deferred{/if}
            </p>
          </button>
        {/each}
      </div>
      <p class="text-xs opacity-60 mt-4">{report.note}</p>
    </section>
  {/if}
{/if}
