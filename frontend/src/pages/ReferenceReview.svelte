<script lang="ts">
  import { onMount } from 'svelte';
  import GapReview from './GapReview.svelte';
  import ReviewActions from '../components/ReviewActions.svelte';
  import { errorMessage } from '../lib/errors';
  import { evidenceSegments, russianReading } from '../lib/evidence';
  import { request, mutate } from '../lib/http';
  import { readState, writeState } from '../lib/pageState';

  type Item = {
    id: number;
    cursor: number;
    alternatives: number;
    snapshot: string;
    status: string;
    lexeme_id: number;
    lemma: string;
    pos: string;
    surface: string;
    stale: boolean;
    meanings: { meaning: string; description: string }[];
    page_id: number;
    title: string;
    edition: string;
    printed_page: number | null;
    pdf_page: number;
    passages: string[];
    ocr_spellings?: Record<string, string>;
    reason: string;
    prior: string[];
  };
  type Result = { item: Item | null; counts: Record<string, number> };
  let result = $state<Result | null>(null);
  let gaps = $state(readState('reference-gaps', false));
  let queue = $state(readState('reference-queue', 'pending'));
  let after = $state(readState('reference-cursor', 0));
  let offset = $state(0);
  let passage = $state(0);
  let busy = $state(false);
  let error = $state('');
  let saved = $state('');
  const controller = new AbortController();

  async function load(index = 0) {
    busy = true;
    error = '';
    try {
      const params = new URLSearchParams({ queue, after: String(after), offset: String(index) });
      const data = await request<Result>(`/api/reference-review/next?${params}`, {
        signal: controller.signal,
      });
      if (!data.item && data.counts[queue])
        throw new Error('The queue changed. Refresh to continue.');
      offset = index;
      passage = 0;
      result = data;
      writeState('reference-queue', queue);
      writeState('reference-cursor', after);
    } catch (e) {
      error = errorMessage(e);
      result = null;
    } finally {
      busy = false;
    }
  }
  onMount(() => {
    if (!gaps) void load();
    return () => controller.abort();
  });

  async function decide(action: 'approve' | 'reject' | 'defer') {
    const item = result?.item;
    if (!item || busy || item.stale) return;
    busy = true;
    saved = error = '';
    try {
      await mutate(`/api/reference-review/${item.id}/decision`, 'PATCH', {
        action,
        status: item.status,
        snapshot: item.snapshot,
        passage,
      });
      saved =
        action === 'approve'
          ? `Confirmed ${item.lemma} in ${item.title}.`
          : action === 'reject'
            ? `Rejected «${item.surface}» on this page.`
            : 'Book reference deferred.';
      if (action !== 'reject') after = item.cursor;
      await load();
    } catch (e) {
      error = errorMessage(e);
      result = null;
    } finally {
      busy = false;
    }
  }
</script>

<div role="group" aria-label="Reference review scope" class="join mb-4">
  {#each ['Passage queue', 'Not from a book'] as label, i}
    <button class="btn btn-sm join-item" class:btn-primary={gaps === (i === 1)}
      aria-pressed={gaps === (i === 1)} disabled={busy}
      onclick={() => {
        gaps = i === 1;
        writeState('reference-gaps', gaps);
        saved = '';
        if (!gaps) void load();
      }}>{label}</button>
  {/each}
</div>
{#if gaps}
  <GapReview />
{:else}
<div class="flex flex-wrap gap-3 items-center">
  <h2 class="text-2xl font-bold">Book references</h2>
  <select
    class="select select-bordered"
    aria-label="Queue"
    bind:value={queue}
    disabled={busy}
    onchange={() => {
      after = 0;
      saved = '';
      void load();
    }}
  >
    <option value="pending">Pending ({result?.counts.pending ?? 0})</option>
    <option value="deferred">Deferred ({result?.counts.deferred ?? 0})</option>
  </select>
</div>
<p class="text-sm opacity-75 my-3">
  Confirm the dictionary word only when the passage identifies it. The passage need not be a good
  example sentence.
</p>
<p role="status" class="text-sm">{busy ? 'Loading…' : saved}</p>
{#if error}
  <div class="alert alert-error" role="alert">
    {error}
    <button class="btn btn-sm" onclick={() => load()}>Refresh</button>
  </div>
{:else if result?.item}
  {@const item = result.item}
  <section class="surface p-4 sm:p-5 mt-3">
    <h3 class="text-2xl font-semibold">
      <a
        class="link russian"
        href={`/word/${item.lexeme_id}`}
        target="_blank"
        rel="noopener noreferrer">{item.lemma} ↗</a
      >
      <span class="badge badge-outline">{item.pos}</span>
    </h3>
    {#each item.meanings as sense}
      <p>{sense.meaning}{sense.description ? ` · ${sense.description}` : ''}</p>
    {/each}
    <ReviewActions
      subject={`${item.lemma} · ${item.title}`}
      {busy}
      actions={[
        {
          label: 'Approve reference',
          key: 'a',
          variant: 'btn-primary',
          disabled: item.stale,
          run: () => decide('approve'),
        },
        {
          label: 'Reject form on page',
          key: 'r',
          variant: 'btn-outline btn-error',
          disabled: item.stale,
          run: () => decide('reject'),
        },
        {
          label: 'Defer book',
          key: 'd',
          disabled: item.stale || queue === 'deferred',
          run: () => decide('defer'),
        },
        {
          label: 'Skip',
          key: 's',
          run: () => {
            after = item.cursor;
            saved = '';
            return load();
          },
        },
      ]}
    />
    {#if item.stale}
      <p class="alert alert-warning">
        This source or decision changed. Rescan before reviewing it.
      </p>
    {/if}
    <div class="flex gap-3 items-center flex-wrap">
      <strong>{item.title}{item.edition ? ` · ${item.edition}` : ''}</strong>
      <a
        class="link text-sm"
        href={`/textbook-page/${item.page_id}`}
        target="_blank"
        rel="noopener noreferrer"
      >
        {item.printed_page !== null ? `Page ${item.printed_page} · ` : ''}PDF {item.pdf_page} ↗
      </a>
    </div>
    <p class="text-sm my-2"><strong>{item.surface}</strong> · {item.reason}</p>
    {#each item.prior as reason}
      <p class="text-sm opacity-75 mb-2">Previous review — {reason}</p>
    {/each}
    {#if item.alternatives > 1}
      <div class="flex gap-3 items-center mb-3">
        <button
          class="btn btn-outline btn-sm"
          disabled={busy || !offset}
          onclick={() => load(offset - 1)}>Previous</button
        >
        <span class="text-sm">Candidate {offset + 1} of {item.alternatives}</span>
        <button
          class="btn btn-outline btn-sm"
          disabled={busy || offset + 1 >= item.alternatives}
          onclick={() => load(offset + 1)}>Next</button
        >
      </div>
    {/if}
    {#each item.passages as text, i}
      {@const reading = russianReading(text, true, item.ocr_spellings)}
      <label
        class="block border rounded-lg p-4 mb-3 break-words"
        class:border-primary={passage === i}
      >
        {#if item.passages.length > 1}
          <input type="radio" name="passage" bind:group={passage} value={i} disabled={busy} />
          Passage {i + 1}
        {/if}
        <span lang="ru" class="block russian whitespace-pre-wrap"
          >{#each evidenceSegments(reading, item.surface) as part}{#if part.hit}<mark
                >{part.text}</mark
              >{:else}{part.text}{/if}{/each}</span
        >
      </label>
      {#if reading !== text}
        <details class="mb-3 text-sm">
          <summary class="cursor-pointer">Original OCR for passage {i + 1}</summary>
          <p lang="ru" class="russian whitespace-pre-wrap mt-2 break-words">{text}</p>
        </details>
      {/if}
    {/each}
    <p class="text-sm opacity-70">
      Approval saves one book reference. Rejection covers this form on this page only. Other pages
      and forms remain eligible.
    </p>
  </section>
{:else if result && !busy}
  <p class="surface p-5 mt-3">No {queue} book references remain.</p>
{/if}
{/if}
