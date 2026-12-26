<script lang="ts">
  import { editMode } from '../lib/session';
  import EvidenceText from '../components/EvidenceText.svelte';
  import { evidenceHref } from '../lib/evidence';
  import { readState, writeState } from '../lib/pageState';
  import { onMount } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import PronunciationEditor from '../components/entry/PronunciationEditor.svelte';
  import type { Entry } from '../lib/types';
  import ReviewActions from '../components/ReviewActions.svelte';

  type Queue = 'pending' | 'deferred' | 'all';
  type Option = {
    reading: string;
    reference_ids: string[];
    reference_types: string[];
    reference_glosses: string[];
    source_warnings: string[];
  };
  type AiSuggestion = {
    action: 'select' | 'suggest' | 'review';
    reading: string;
    reference_id: string;
    confidence: 'high' | 'medium' | 'low';
    sense_ids: number[];
    reason: string;
    model: string;
    book: string;
    independently_verified: false;
  };
  type Response = {
    entry: Entry | null;
    total: number;
    note: string;
    deferred: boolean;
    options: Option[];
    ai_suggestion: AiSuggestion | null;
  };
  let queue = $state<Queue>(readState('pronunciation-queue', 'pending'));
  let after = $state(readState('pronunciation-after', 0));
  let result = $state<Response | null>(null);
  let note = $state('');
  $effect(() => {
    writeState('pronunciation-after', after);
    writeState('pronunciation-queue', queue);
    if (result?.entry) writeState(`pronunciation-note:${result.entry.id}`, note);
  });

  let jumpTerm = $state('');
  let draftReading = $state('');
  let draftToken = $state(0);
  let busy = $state(false);
  let editorSaving = $state(false);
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
      const response = await request<Response>(
        `/api/pronunciation-review/next?queue=${encodeURIComponent(queue)}&after=${after}`,
      );
      if (current === seq) {
        result = response;
        note = readState(`pronunciation-note:${response.entry?.id}`, response.note);
        draftReading = '';
        draftToken = 0;
      }
    } catch (err) {
      if (current === seq) error = errorMessage(err);
    } finally {
      if (current === seq) busy = false;
    }
  }
  async function jumpToEntry(): Promise<void> {
    const term = jumpTerm.trim();
    if (!term || busy) return;
    const current = ++seq;
    busy = true;
    error = '';
    notice = '';
    try {
      // Search the whole unresolved queue, including deferred entries; no writes.
      const response = await request<Response>(
        `/api/pronunciation-review/next?queue=all&find=${encodeURIComponent(term)}`,
      );
      if (current !== seq) return;
      if (!response.entry) {
        error = `No unresolved entry matches "${term}". Check the exact lemma or ID; verified and hidden entries are excluded.`;
        return;
      }
      queue = 'all';
      after = response.entry.id;
      result = response;
      note = readState(`pronunciation-note:${response.entry?.id}`, response.note);
      draftReading = '';
      draftToken = 0;
      jumpTerm = '';
    } catch (err) {
      if (current === seq) error = errorMessage(err);
    } finally {
      if (current === seq) busy = false;
    }
  }
  function useOption(reading: string): void {
    draftReading = reading;
    draftToken += 1;
  }
  function selectQueue(value: Queue): void {
    queue = value;
    after = 0;
    result = null;
    notice = '';
    void load();
  }
  function next(): void {
    if (!result?.entry || busy || editorSaving) return;
    after = result.entry.id;
    notice = '';
    void load();
  }
  async function refresh(): Promise<boolean> {
    const id = result?.entry?.id;
    if (!id) return false;
    try {
      const entry = await request<Entry>(`/api/lexemes/${id}`);
      if (result?.entry?.id === id) result = { ...result, entry };
      return true;
    } catch (err) {
      error = errorMessage(err);
      return false;
    }
  }
  async function saveDeferral(deferred: boolean): Promise<void> {
    const id = result?.entry?.id;
    if (!id || busy || editorSaving) return;
    busy = true;
    error = '';
    try {
      await mutate(`/api/pronunciation-review/${id}/defer`, 'PUT', {
        deferred,
        note: deferred ? note : '',
      });
      after = id;
      notice = deferred ? 'Deferred for later' : 'Returned to pending queue';
      await load();
    } catch (err) {
      error = errorMessage(err);
    } finally {
      busy = false;
    }
  }
  function saved(): void {
    const id = result?.entry?.id;
    if (!id) return;
    after = id;
    notice = 'Pronunciation saved';
    void load();
  }
</script>

<svelte:head
  ><title
    >{result?.entry
      ? `${result.entry.stressed_lemma ?? result.entry.lemma} · Stress and ё review | Ruslex`
      : 'Stress and ё review | Ruslex'}</title
  ></svelte:head
>

<div class="mb-5">
  <p class="kicker">Pronunciation workflow</p>
  <h2 class="text-3xl font-bold">Stress and ё review</h2>
  <p class="text-sm opacity-70 mt-2">
    Entries without a verified reading, including existing OpenRussian-sourced or disputed readings.
    A saved, verified reading removes the entry from this queue. Deferrals are separate from the
    dictionary's general review status.
  </p>
</div>

<section class="surface p-4 sm:p-5 mb-4">
  <div class="flex flex-wrap items-center justify-between gap-3">
    <label class="field">
      <span>Queue</span>
      <select value={queue} onchange={(event) => selectQueue(event.currentTarget.value as Queue)}>
        <option value="pending">Pending</option>
        <option value="deferred">Deferred</option>
        <option value="all">All unresolved</option>
      </select>
    </label>
    <span class="badge badge-outline">{result?.total ?? '—'} entries</span>
  </div>
  <form
    class="flex flex-wrap items-end gap-2 mt-4"
    onsubmit={(event) => {
      event.preventDefault();
      void jumpToEntry();
    }}
  >
    <label class="field flex-1 min-w-48">
      <span>Jump to unresolved entry</span>
      <input
        type="search"
        class="input input-bordered w-full russian"
        placeholder="Exact Russian headword or #123"
        maxlength="150"
        bind:value={jumpTerm}
      />
    </label>
    <button type="submit" class="btn btn-outline btn-sm" disabled={busy || !jumpTerm.trim()}
      >Find entry</button
    >
  </form>
  <p class="text-xs opacity-60 mt-2">
    Finds an exact lemma or entry ID across pending and deferred entries, without changing their
    status.
  </p>
  {#if notice}<p class="text-success text-sm mt-3" role="status">{notice}</p>{/if}
  {#if error}<p class="text-error text-sm mt-3" role="alert">{error}</p>{/if}
  {#if busy}<div
      class="loading loading-spinner mt-4"
      aria-label="Loading pronunciation queue"
    ></div>{/if}
  {#if result?.entry}
    {@const entry = result.entry}
    <div class="border-t border-base-300 mt-4 pt-5">
      <div class="flex items-start justify-between flex-wrap gap-3">
        <div>
          <h3 class="russian text-3xl font-bold">{entry.stressed_lemma ?? entry.lemma}</h3>
          <p class="text-sm opacity-60">{entry.pos} · {entry.entry_type} · #{entry.id}</p>
        </div>
        <a
          class="btn btn-sm btn-outline"
          href={`/word/${entry.id}`}
          target="_blank"
          rel="noopener noreferrer">Complete entry ↗</a
        >
      </div>

      <ReviewActions
        subject={entry.stressed_lemma ?? entry.lemma}
        busy={busy || editorSaving}
        actions={[
          result.deferred
            ? { label: 'Return to pending', key: 'a', run: () => saveDeferral(false) }
            : { label: 'Defer', key: 'd', run: () => saveDeferral(true) },
          { label: 'Skip', key: 's', variant: 'btn-ghost', run: next },
        ]}
      />

      {#if entry.senses.length}
        <div class="mt-4">
          <h4 class="font-semibold mb-1">Meanings</h4>
          {#each entry.senses.filter((sense) => sense.active) as sense (sense.id)}
            <p class="text-sm my-1"><span class="opacity-60">#{sense.id}</span> {sense.meaning}</p>
          {/each}
        </div>
      {/if}
      <div class="mt-4">
        <label class="field">
          <span>Reason to defer (optional; private to this queue)</span>
          <textarea
            class="textarea textarea-bordered w-full"
            rows="2"
            maxlength="1000"
            bind:value={note}
            placeholder="e.g. ambiguous homograph, compound stress, check source meaning"
          ></textarea>
        </label>
      </div>
      {#if entry.sources.length}
        <div class="mt-4">
          <h4 class="font-semibold mb-2">Textbook context</h4>
          {#each entry.sources.slice(0, 3) as source, index (index)}
            <div class="border-t border-base-300 py-2">
              <small class="opacity-60">{source.title} · PDF {source.pdf_page}</small>
              {#if source.page_id}
                <a
                  class="link link-primary text-xs ml-2"
                  href={evidenceHref(source.page_id, result!.entry!.id, source.surface)}
                  target="_blank"
                  rel="noopener noreferrer">Full page ↗</a
                >
              {/if}
              <p class="russian text-sm mt-1">
                <EvidenceText text={source.context} surface={source.surface} />
              </p>
            </div>
          {/each}
        </div>
      {/if}
      {#if result.ai_suggestion}
        <section class="mt-5 border border-warning/50 rounded-lg p-4">
          <h4 class="font-semibold mb-2">Saved AI analysis (unverified)</h4>
          <p class="text-xs opacity-70 mb-3">
            From {result.ai_suggestion.book}, generated by {result.ai_suggestion.model}. This
            suggestion is NOT independently verified and has NOT been inserted into the dictionary.
            Check the stress, ё, and meanings before accepting.
          </p>
          <p class="text-sm mb-2">
            Model action: <strong>{result.ai_suggestion.action}</strong>
            · Self-reported confidence: {result.ai_suggestion.confidence}
          </p>
          {#if result.ai_suggestion.reading}
            <div class="flex items-center flex-wrap gap-3">
              <strong class="russian text-xl">{result.ai_suggestion.reading}</strong>
              <button
                type="button"
                class="btn btn-outline btn-sm"
                disabled={busy || !$editMode}
                onclick={() => {
                  if (result?.ai_suggestion?.reading) useOption(result.ai_suggestion.reading);
                }}
              >
                Copy to editor for manual checking
              </button>
            </div>
          {:else}
            <p class="text-sm">The model abstained; no reading was proposed.</p>
          {/if}
          {#if result.ai_suggestion.sense_ids.length}
            <p class="text-xs mt-2 opacity-70">
              Proposed meaning IDs: {result.ai_suggestion.sense_ids.join(', ')}
              (select meanings independently in the editor)
            </p>
          {/if}
          <p class="text-sm mt-2">{result.ai_suggestion.reason}</p>
        </section>
      {/if}
      {#if result.options.length}
        <section class="mt-5">
          <h4 class="font-semibold mb-1">OpenRussian reading alternatives</h4>
          <p class="text-xs opacity-65 mb-3">
            Offline reference suggestions, not verified Ruslex readings. Choose one to prefill the
            editor, then check the meanings and explicitly save.
            <a
              class="link"
              href="https://en.openrussian.org/"
              target="_blank"
              rel="noopener noreferrer">OpenRussian</a
            >
            ·
            <a
              class="link"
              href="https://creativecommons.org/licenses/by-sa/4.0/"
              target="_blank"
              rel="noopener noreferrer">CC BY-SA 4.0</a
            >
          </p>
          <div class="space-y-2">
            {#each result.options as option (option.reading)}
              <div
                class="border border-base-300 rounded-lg p-3 flex items-start justify-between gap-3 flex-wrap"
              >
                <div class="min-w-0">
                  <p class="russian text-xl font-medium">{option.reading}</p>
                  {#if option.reference_glosses.length}
                    <p class="text-sm mt-1">{option.reference_glosses.join('; ')}</p>
                  {/if}
                  <p class="text-xs opacity-60 mt-1">
                    {option.reference_types.join(', ') || 'Unknown source type'}
                  </p>
                  {#if option.source_warnings.length}
                    <p class="text-error text-xs mt-2">
                      Source warning: {option.source_warnings.join('; ')}. Verify independently
                      before manually entering a reading.
                    </p>
                  {/if}
                </div>
                <button
                  type="button"
                  class="btn btn-outline btn-sm"
                  disabled={!$editMode || option.source_warnings.length > 0 || busy}
                  onclick={() => useOption(option.reading)}
                >
                  Use in editor
                </button>
              </div>
            {/each}
          </div>
        </section>
      {/if}
      <div class="mt-5">
        {#if $editMode}
          {#key entry.id}
            <PronunciationEditor
              {entry}
              {refresh}
              onSaved={saved}
              bind:saving={editorSaving}
              suggestedReading={draftReading}
              suggestionToken={draftToken}
            />
          {/key}
        {:else}
          <p class="text-sm">Turn on Edit mode to enter or save a pronunciation.</p>
        {/if}
      </div>
    </div>
  {:else if result && !busy}
    <p class="py-8 text-center opacity-70">No entries in this queue.</p>
  {/if}
</section>
