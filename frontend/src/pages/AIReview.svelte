<script lang="ts">
  import type { ComponentProps } from 'svelte';
  import BacklogReview from './BacklogReview.svelte';
  import ReviewCorrections from './ReviewCorrections.svelte';
  import CombinedReview from './CombinedReview.svelte';
  import { editMode } from '../lib/session';
  import { errorMessage } from '../lib/errors';
  import { mutate, request } from '../lib/http';

  let { queues, open, refresh }: ComponentProps<typeof BacklogReview> = $props();

  type Vote = {
    id: number;
    action: string;
    confidence: string;
    reason: string;
    label: string;
    model: string;
    eligible: boolean;
    words: { id: number; lemma: string }[];
    option: { lemma?: string; pos?: string; reading?: string; meaning?: string } | null;
  };
  type Report = { name: string; category: string; model: string; revision: string; rows: Vote[] };
  type ApplyResult = { applied: number[]; skipped: { id: number; reason: string }[] };

  let corrections = $state(false);
  let combined = $state<string | null>(null);
  let name = $state('');
  let report = $state<Report | null>(null);
  let selected = $state<number[]>([]);
  let result = $state<ApplyResult | null>(null);
  let busy = $state(false);
  let error = $state('');
  const eligible = $derived(
    report?.rows.filter(
      (row) =>
        row.eligible &&
        !result?.applied.includes(row.id) &&
        !result?.skipped.some((skipped) => skipped.id === row.id),
    ) ?? [],
  );

  const needsEdit = $derived(report?.category === 'ocr' && !$editMode);

  async function load() {
    busy = true;
    error = '';
    report = null;
    result = null;
    selected = [];
    try {
      const loaded = await request<Report>(`/api/review/ai/${encodeURIComponent(name.trim())}`);
      if (['relationships', 'paronyms', 'families'].includes(loaded.category)) {
        combined = loaded.name;
      } else report = loaded;
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }

  async function apply() {
    if (
      !report ||
      needsEdit ||
      !selected.length ||
      !confirm(`Apply ${selected.length} selected review decisions?`)
    )
      return;
    busy = true;
    error = '';
    try {
      const response = await mutate<ApplyResult>(
        `/api/review/ai/${encodeURIComponent(report.name)}`,
        'POST',
        {
          ids: selected,
          revision: report.revision,
        },
      );
      result = {
        applied: [...(result?.applied ?? []), ...response.applied],
        skipped: [...(result?.skipped ?? []), ...response.skipped],
      };
      selected = [];
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
</script>

<section class="surface p-4 sm:p-5">
  <h2 class="text-xl font-semibold mb-3">AI second pass</h2>
  {#if corrections}
    <ReviewCorrections close={() => (corrections = false)} />
  {:else if combined !== null}
    <CombinedReview initial={combined} close={() => (combined = null)} />
  {:else}
    <BacklogReview {queues} {open} {refresh} />
    <details class="mt-5 border-t border-base-300 pt-3">
      <summary class="text-sm font-semibold cursor-pointer py-2">Advanced review tools</summary>
      <div class="mb-5 flex flex-wrap gap-3 items-center">
        <button class="btn btn-outline btn-sm" disabled={busy} onclick={() => (combined = '')}
          >Combine audits</button
        >
        <button class="btn btn-sm btn-outline" disabled={busy} onclick={() => (corrections = true)}
          >Source corrections</button
        >
        <p class="text-sm">Review relationships, paronyms and families together.</p>
      </div>
      <form
        class="flex flex-wrap gap-2 mb-3"
        onsubmit={(event) => {
          event.preventDefault();
          void load();
        }}
      >
        <input
          class="input"
          aria-label="Audit name"
          placeholder="Audit name"
          bind:value={name}
          required
          maxlength="64"
        />
        <button class="btn btn-outline" disabled={busy}>Load audit</button>
      </form>
      {#if !report}
        <p class="text-sm opacity-70">Open a saved audit by name.</p>
      {/if}
      {#if error}<div class="alert alert-error mt-3" role="alert">{error}</div>{/if}
      {#if report}
        <p class="text-sm mb-3">
          {report.model} · {report.rows.length} reviewed · {eligible.length} eligible to apply · {report.rows.filter(
            (item) => item.action === 'abstain',
          ).length} abstained
        </p>
        {#if eligible.length && needsEdit}
          <p class="text-sm mb-2">
            Turn on Edit mode to apply OCR admissions that can create entries.
          </p>
        {/if}
        {#if eligible.length}
          <div class="flex flex-wrap gap-2 mb-3">
            <button
              type="button"
              class="btn btn-outline btn-sm"
              disabled={busy}
              onclick={() =>
                (selected =
                  selected.length === eligible.length ? [] : eligible.map((item) => item.id))}
              >{selected.length === eligible.length ? 'Clear selection' : 'Select eligible'}</button
            >
            <button
              type="button"
              class="btn btn-primary btn-sm"
              disabled={busy || needsEdit || !selected.length}
              onclick={() => void apply()}>Apply selected ({selected.length})</button
            >
          </div>
        {/if}
        {#if result}
          <p class="text-sm mb-3" role="status">
            {result.applied.length} applied · {result.skipped.length} skipped
          </p>
        {/if}
        {#each report.rows as vote (vote.id)}
          {@const skipped = result?.skipped.find((item) => item.id === vote.id)}
          <article class="border-t border-base-300 py-3">
            <div class="flex gap-2 items-center">
              {#if eligible.some((item) => item.id === vote.id)}
                <input
                  type="checkbox"
                  class="checkbox checkbox-sm"
                  bind:group={selected}
                  value={vote.id}
                  disabled={busy}
                  aria-label={`Select ${vote.label} (review ${vote.id})`}
                />
              {/if}
              <span class="font-semibold russian">{vote.label}</span>
              <span class="text-xs opacity-70">#{vote.id}</span>
            </div>
            <p class="text-sm mt-1">
              {#if result?.applied.includes(vote.id)}Applied
              {:else if skipped}Skipped. {skipped.reason}
              {:else if vote.action === 'abstain'}Human review
              {:else}
                {vote.action} · {vote.confidence} confidence{vote.eligible
                  ? ''
                  : ' · human decision'}
              {/if}
            </p>
            {#if vote.option}
              <p class="text-sm russian">
                {vote.option.reading ?? vote.option.lemma ?? vote.option.meaning}{vote.option.pos
                  ? ` · ${vote.option.pos}`
                  : ''}
              </p>
            {/if}
            <p class="text-sm opacity-70">{vote.reason}</p>
            {#if vote.words?.length}
              <div class="flex gap-3 flex-wrap text-xs mt-1">
                {#each vote.words as word (word.id)}
                  <a
                    class="link link-primary russian"
                    href={`/word/${word.id}`}
                    target="_blank"
                    rel="noopener">{word.lemma}</a
                  >
                {/each}
              </div>
            {/if}
            {#if vote.model !== report.model}<p class="text-xs opacity-65">{vote.model}</p>{/if}
          </article>
        {/each}
      {/if}
    </details>
  {/if}
</section>
