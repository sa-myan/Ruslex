<script lang="ts">
  import { onMount } from 'svelte';
  import { mutate, request } from '../lib/http';
  import { readState, writeState } from '../lib/pageState';
  import EvidenceText from '../components/EvidenceText.svelte';
  import { evidenceHref } from '../lib/evidence';
  import { canReview } from '../lib/session';
  import { errorMessage } from '../lib/errors';
  import type { ReviewNext, Status } from '../lib/types';
  import ReviewActions from '../components/ReviewActions.svelte';

  const filters = ['unreviewed', 'followup', 'kept', 'all'];

  let filter = $state(readState('fast-filter', 'unreviewed'));
  let after = $state(readState('fast-after', 0));
  let batch = $state<ReviewNext | null>(null);
  let busy = $state(false);
  let error = $state('');
  let sequence = 0;

  onMount(() => {
    void load();
  });

  async function load(): Promise<void> {
    const version = ++sequence;
    busy = true;
    error = '';
    try {
      const data = await request<ReviewNext>(`/api/review/next?filter=${filter}&after=${after}`);
      if (version === sequence) {
        batch = data;
        writeState('fast-filter', filter);
        writeState('fast-after', after);
      }
    } catch (err) {
      if (version === sequence) error = errorMessage(err);
    } finally {
      if (version === sequence) busy = false;
    }
  }

  function changeFilter(): void {
    after = 0;
    batch = null;
    void load();
  }

  async function choose(status: Status): Promise<void> {
    const wordId = batch?.word?.id;
    if (!wordId || busy) return;
    if (
      status === 'hidden' &&
      !confirm(`Delete the entry “${batch?.word?.lemma}”? You can restore it in Undo changes.`)
    )
      return;
    busy = true;
    error = '';
    try {
      await mutate(`/api/lexemes/${wordId}`, 'PATCH', { human_status: status });
      after = wordId;
      await load();
    } catch (err) {
      error = errorMessage(err);
    } finally {
      busy = false;
    }
  }

  function skip(): void {
    const wordId = batch?.word?.id;
    if (!wordId || busy) return;
    after = wordId;
    void load();
  }
</script>

<svelte:head
  ><title
    >{batch?.word ? `${batch.word.lemma} · Fast review | Ruslex` : 'Fast review | Ruslex'}</title
  ></svelte:head
>

{#if $canReview}
  <div class="mb-6">
    <p class="kicker">Review workflow</p>
    <h2 class="text-3xl font-bold">Fast review</h2>
  </div>
  <section class="surface p-5">
    <div class="flex flex-wrap items-center justify-between gap-2 mb-5">
      <label class="field">
        <span>Review queue</span>
        <select bind:value={filter} onchange={changeFilter}>
          {#each filters as option}<option value={option}>{option}</option>{/each}
        </select>
      </label>
      <span class="badge badge-outline">{batch?.total ?? '—'} total</span>
    </div>
    {#if busy}<div class="loading loading-spinner"></div>{/if}
    {#if error}<div class="alert alert-error" role="alert">{error}</div>{/if}
    {#if batch?.word}
      <h3 class="russian text-3xl font-bold">
        {batch.word.lemma} <span class="text-base opacity-50">{batch.word.pos}</span>
      </h3>
      <a
        class="link link-primary inline-block my-3"
        href={`/word/${batch.word.id}`}
        target="_blank"
        rel="noopener noreferrer"
      >
        Open complete entry ↗
      </a>
      <ReviewActions
        subject={batch.word.lemma}
        {busy}
        actions={[
          { label: 'Approve', key: 'a', variant: 'btn-success', run: () => choose('kept') },
          { label: 'Delete', key: 'r', variant: 'btn-error', run: () => choose('hidden') },
          { label: 'Defer', key: 'd', run: () => choose('followup') },
          { label: 'Skip', key: 's', variant: 'btn-ghost', run: skip },
          { label: 'Reset to unreviewed', run: () => choose('unreviewed') },
        ]}
      />
      {#each batch.sources as source}
        <div class="border-t border-base-300 py-2">
          <small class="opacity-55">{source.title} · PDF {source.pdf_page}</small>
          {#if source.page_id}
            <a
              class="link link-primary text-xs ml-2"
              href={evidenceHref(source.page_id, batch.word!.id, source.surface)}
              target="_blank"
              rel="noopener noreferrer">Full page ↗</a
            >
          {/if}
          <p class="russian"><EvidenceText text={source.reading ?? source.context} surface={source.surface} /></p>
        </div>
      {/each}
    {:else if batch}
      <div class="p-8 text-center">No words remain in this queue.</div>
    {/if}
  </section>
{/if}
