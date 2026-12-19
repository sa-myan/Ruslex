<script lang="ts">
  import EvidenceText from '../components/EvidenceText.svelte';
  import { evidenceHref } from '../lib/evidence';
  import { readState, writeState } from '../lib/pageState';
  import { onMount } from 'svelte';
  import { mutate, request } from '../lib/http';
  import { navigate } from '../lib/navigation';
  import { errorMessage } from '../lib/errors';
  import type { Sense, SenseCleanupResponse } from '../lib/types';
  import ReviewActions from '../components/ReviewActions.svelte';

  type Queue = 'pending' | 'deferred' | 'all' | 'done';
  type Action = 'merge' | 'keep' | 'reject' | 'defer';
  let queue = $state<Queue>(readState('sense-queue', 'pending'));
  $effect(() => writeState('sense-queue', queue));
  let after = $state(readState('sense-after', 0));
  $effect(() => writeState('sense-after', after));
  let result = $state<SenseCleanupResponse | null>(null);
  let selectedTarget = $state<number | null>(null);
  let note = $state('');
  let jumpTerm = $state('');
  let busy = $state(false);
  let notice = $state('');
  let error = $state('');
  let lastDecisionId = $state<number | null>(null);
  let sequence = 0;
  $effect(() => {
    if (result?.item) writeState(`sense-note:${result.item.sense_id}`, note);
  });
  let item = $derived(result?.item ?? null);
  let activeSenses = $derived(
    item?.existing_senses.filter((sense) => item?.mergeable_ids.includes(sense.id)) ?? [],
  );
  let unresolved = $derived((result?.counts.pending ?? 0) + (result?.counts.deferred ?? 0));
  let finished = $derived(
    (result?.counts.kept ?? 0) + (result?.counts.merged ?? 0) + (result?.counts.rejected ?? 0),
  );

  async function load(find = ''): Promise<void> {
    const current = ++sequence;
    busy = true;
    error = '';
    try {
      const params = new URLSearchParams({ queue, after: String(after) });
      if (find) params.set('find', find);
      const incoming = await request<SenseCleanupResponse>(
        '/api/sense-cleanup/next?' + params.toString(),
      );
      if (current !== sequence) return;
      result = incoming;
      note = readState(`sense-note:${incoming.item?.sense_id}`, incoming.item?.notes ?? '');
      const proposed = incoming.item?.suggested_target_id;
      selectedTarget =
        typeof proposed === 'number' && incoming.item?.mergeable_ids.includes(proposed)
          ? proposed
          : null;
    } catch (err) {
      if (current === sequence) error = errorMessage(err);
    } finally {
      if (current === sequence) busy = false;
    }
  }

  function switchQueue(next: Queue): void {
    queue = next;
    after = 0;
    result = null;
    notice = '';
    void load();
  }

  function skip(): void {
    if (!item || busy) return;
    after = item.sense_id;
    notice = '';
    void load();
  }

  async function findItem(): Promise<void> {
    if (!jumpTerm.trim() || busy) return;
    await load(jumpTerm.trim());
    if (!error && result?.item) {
      queue =
        result.item.status === 'pending' || result.item.status === 'deferred' ? 'all' : 'done';
      after = result.item.sense_id;
      jumpTerm = '';
    } else if (!error) error = 'No candidate found for that lemma or sense ID.';
  }

  async function decide(action: Action, target: number | null = null): Promise<void> {
    const current = item;
    if (!current || busy) return;
    if (action === 'merge' && target === null) {
      error = 'Select an existing meaning to receive this sense.';
      return;
    }
    busy = true;
    error = '';
    try {
      await mutate('/api/sense-cleanup/' + current.sense_id + '/decision', 'PATCH', {
        action,
        target_sense_id: action === 'merge' ? target : null,
        notes: note,
      });
      lastDecisionId = current.sense_id;
      after = current.sense_id;
      notice = {
        merge: 'Merged; original sense retained and undo is available.',
        keep: 'Kept as a separate published meaning.',
        reject: 'Rejected; preserved as an inactive sense.',
        defer: 'Deferred for later.',
      }[action];
    } catch (err) {
      error = errorMessage(err);
      busy = false;
      return;
    }
    busy = false;
    await load();
  }

  async function undo(id = lastDecisionId): Promise<void> {
    if (!id || busy) return;
    busy = true;
    error = '';
    try {
      await mutate('/api/sense-cleanup/' + id + '/decision', 'PATCH', {
        action: 'undo',
      });
      lastDecisionId = null;
      queue = 'all';
      after = 0;
      notice = 'Decision undone.';
    } catch (err) {
      error = errorMessage(err);
      busy = false;
      return;
    }
    busy = false;
    await load(String(id));
  }

  async function acceptSuggestion(): Promise<void> {
    if (!item || !item.suggested_action) return;
    if (item.suggested_action === 'merge') {
      const target = item.suggested_target_id;
      if (typeof target === 'number' && activeSenses.some((s) => s.id === target))
        await decide('merge', target);
    } else if (['keep', 'reject', 'defer'].includes(item.suggested_action)) {
      await decide(item.suggested_action as Action);
    }
  }

  onMount(() => {
    void load();
  });
</script>

<svelte:head
  ><title>{item ? `${item.lemma} · Semantic review | Ruslex` : 'Semantic review | Ruslex'}</title
  ></svelte:head
>

{#snippet evidence(sense: Sense)}
  {#if sense.description}
    <p class="text-sm opacity-75 mt-1">{sense.description}</p>
  {/if}
  {#each sense.examples.slice(0, 3) as example (example.id)}
    <p class="text-sm border-l-2 border-base-300 pl-3 mt-2">
      <span class="russian">{example.russian}</span>
      {#if example.english}<span class="opacity-60"> — {example.english}</span>{/if}
    </p>
  {/each}
  {#if sense.patterns.length}
    <p class="text-xs opacity-70 mt-2">
      Patterns: {sense.patterns
        .slice(0, 3)
        .map((p) => p.pattern)
        .join(' · ')}
    </p>
  {/if}
  {#if sense.tags.length}
    <p class="text-xs opacity-60 mt-2">Tags: {sense.tags.map((t) => t.name).join(', ')}</p>
  {/if}
{/snippet}

<div class="mb-5">
  <p class="kicker">Editor workflow</p>
  <h2 class="text-3xl font-bold">Semantic review</h2>
  <p class="text-sm opacity-70 mt-2">
    Compare meanings side-by-side. AI suggestions never apply automatically.
  </p>
</div>
<section class="surface p-4 sm:p-5 mb-4 space-y-3">
  <div class="flex items-center justify-between gap-3 flex-wrap">
    <div class="flex gap-2 flex-wrap items-center">
      <span class="badge badge-outline">{unresolved} unresolved</span>
      <span class="badge badge-ghost">{finished} reviewed</span>
      {#if item}<span class="text-xs opacity-60">Candidate #{item.sense_id}</span>{/if}
    </div>
    {#if lastDecisionId && !item}
      <button class="btn btn-outline btn-sm" disabled={busy} onclick={() => undo()}
        >↶ Undo last</button
      >
    {/if}
  </div>
  <div class="flex items-end gap-3 flex-wrap">
    <label class="field">
      <span>Queue</span>
      <select
        class="select select-bordered"
        value={queue}
        onchange={(e) => switchQueue(e.currentTarget.value as Queue)}
      >
        <option value="pending">Pending</option>
        <option value="deferred">Deferred</option>
        <option value="all">Pending + deferred</option>
        <option value="done">Reviewed (undo)</option>
      </select>
    </label>
    <form
      class="flex items-end gap-2 flex-1 min-w-56"
      onsubmit={(e) => {
        e.preventDefault();
        void findItem();
      }}
    >
      <label class="field flex-1">
        <span>Jump to word or sense</span>
        <input
          class="input input-bordered w-full russian"
          type="search"
          placeholder="отработать or #123"
          maxlength="150"
          bind:value={jumpTerm}
        />
      </label>
      <button class="btn btn-outline btn-sm" disabled={busy || !jumpTerm.trim()}>Find</button>
    </form>
  </div>
  {#if notice}<p class="text-success text-sm" role="status">{notice}</p>{/if}
  {#if error}<p class="text-error text-sm" role="alert">{error}</p>{/if}
</section>

{#if busy && !result}
  <div class="loading loading-spinner" aria-label="Loading semantic review"></div>
{:else if result && !result.installed}
  <section class="surface p-6">
    <p>
      Semantic review storage is not initialized yet. Apply the POS repair to register new
      candidates, or recover records after a previous migration.
    </p>
  </section>
{:else if item}
  <section class="surface p-4 sm:p-5 mb-4 flex flex-wrap items-center justify-between gap-3">
    <div>
      <h3 class="russian text-3xl font-bold">{item.lemma}</h3>
      <p class="text-sm opacity-60">
        {item.pos} · sense #{item.sense_id} · {item.status}
        {#if item.merge_target_id}
          · merged into #{item.merge_target_id}{/if}
      </p>
    </div>
    <button
      class="btn btn-outline btn-sm"
      onclick={() => window.open('/word/' + item?.lexeme_id, '_blank', 'noopener,noreferrer')}
      >Open full entry ↗</button
    >
  </section>

  <ReviewActions
    subject={item.lemma}
    {busy}
    actions={item.status === 'pending' || item.status === 'deferred'
      ? [
          {
            label: 'Keep separate',
            key: 'a',
            aliases: ['k'],
            variant: 'btn-success',
            run: () => decide('keep'),
          },
          {
            label: 'Reject',
            key: 'r',
            aliases: ['x'],
            variant: 'btn-error',
            run: () => decide('reject'),
          },
          { label: 'Defer', key: 'd', run: () => decide('defer') },
          { label: 'Skip', key: 's', aliases: ['n'], variant: 'btn-ghost', run: skip },
          {
            label: 'Merge selected',
            key: 'm',
            variant: 'btn-primary',
            disabled: selectedTarget === null,
            run: () => decide('merge', selectedTarget),
          },
          ...(lastDecisionId ? [{ label: 'Undo last', key: 'u', run: () => undo() }] : []),
        ]
      : [
          { label: 'Undo this decision', key: 'u', run: () => undo(item.sense_id) },
          { label: 'Next', key: 's', aliases: ['n'], run: skip },
        ]}
  />

  {#if item.status === 'pending' || item.status === 'deferred'}
    <p class="text-xs opacity-60 mb-4">
      Merge copies unique examples, patterns and tags; the original sense remains inactive, not
      deleted. Reject is also non-destructive.
    </p>
    <section class="surface p-4 sm:p-5 mb-4">
      <label class="field mb-4">
        <span>Private review note (optional)</span>
        <textarea
          class="textarea textarea-bordered w-full"
          rows="2"
          maxlength="1000"
          bind:value={note}
          placeholder="Reason or source to check"
        ></textarea>
      </label>
    </section>
  {/if}

  <div class="grid grid-cols-1 lg:grid-cols-2 gap-4 items-start">
    <section class="surface p-4 sm:p-5">
      <p class="kicker">Candidate</p>
      <h4 class="text-xl font-semibold mt-2">{item.candidate.meaning}</h4>
      {@render evidence(item.candidate)}
      {#if item.source_sense_id}
        <p class="text-xs opacity-60 mt-3">
          Archived entry #{item.source_lexeme_id} · original sense #{item.source_sense_id}
        </p>
      {/if}
      {#if item.sources.length}
        <div class="mt-4 border-t border-base-300 pt-3">
          <h5 class="font-medium text-sm mb-2">Textbook evidence</h5>
          {#each item.sources as source, i (i)}
            <div class="mb-2">
              <p class="text-xs opacity-60">
                {source.title} · PDF {source.pdf_page}{#if source.page_id}
                  · <a
                    class="link link-primary"
                    href={evidenceHref(
                      source.page_id,
                      item.source_lexeme_id ?? item.lexeme_id,
                      source.surface,
                    )}
                    target="_blank"
                    rel="noopener noreferrer">Full page ↗</a
                  >{/if}
              </p>
              <p class="russian text-sm">
                <EvidenceText text={source.context || source.surface} surface={source.surface} />
              </p>
            </div>
          {/each}
        </div>
      {/if}
      {#if item.suggested_action}
        <div class="border border-base-300 rounded-lg p-3 mt-4">
          <p class="font-medium text-sm">
            AI suggests {item.suggested_action}
            {#if item.suggested_target_id}
              into #{item.suggested_target_id}{/if}
          </p>
          <p class="text-sm mt-1 opacity-80">{item.suggested_reason}</p>
          <p class="text-xs opacity-55 mt-1">{item.suggested_model} · unverified</p>
          {#if item.status === 'pending' || item.status === 'deferred'}
            <button class="btn btn-primary btn-sm mt-2" disabled={busy} onclick={acceptSuggestion}
              >Accept suggestion</button
            >
          {/if}
        </div>
      {/if}
    </section>
    <section class="surface p-4 sm:p-5">
      <div class="flex justify-between items-baseline gap-2 mb-3">
        <h4 class="font-semibold text-lg">Existing meanings</h4>
        <span class="text-xs opacity-60">{activeSenses.length} active</span>
      </div>
      <p class="text-xs opacity-65 mb-3">Select a published sense as the merge target.</p>
      <div class="space-y-3">
        {#each item.existing_senses as sense (sense.id)}
          <label
            class="block p-3 rounded-lg border border-base-300 cursor-pointer"
            class:border-primary={selectedTarget === sense.id}
            class:bg-base-200={selectedTarget === sense.id}
            class:opacity-55={!sense.active}
          >
            <div class="flex gap-2 items-start">
              <input
                type="radio"
                name="merge_target"
                checked={selectedTarget === sense.id}
                disabled={busy ||
                  !item.mergeable_ids.includes(sense.id) ||
                  item.status === 'merged'}
                onchange={() => (selectedTarget = sense.id)}
                class="radio radio-sm radio-primary mt-1 shrink-0"
              />
              <div>
                <p class="font-semibold">
                  {sense.meaning} <span class="text-xs opacity-60">#{sense.id}</span>
                </p>
                {#if !item.mergeable_ids.includes(sense.id)}
                  <p class="text-xs opacity-60">Inactive or awaiting its own review</p>
                {/if}
                {@render evidence(sense)}
              </div>
            </div>
          </label>
        {/each}
        {#if !item.existing_senses.length}
          <p class="text-sm opacity-70">No other meanings. Keep or defer this candidate.</p>
        {/if}
      </div>
    </section>
  </div>
{:else if result && !busy}
  <section class="surface p-8 text-center">
    <p class="font-semibold">No candidates remain in this queue.</p>
    <p class="text-sm opacity-70 mt-2">Switch to deferred or reviewed to revisit decisions.</p>
  </section>
{/if}
