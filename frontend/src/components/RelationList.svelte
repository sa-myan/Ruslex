<script lang="ts">
  import { isPlainClick } from '../lib/navigation';
  import { onDestroy } from 'svelte';
  import { mutate, request } from '../lib/http';
  import { navigate } from '../lib/navigation';
  import { editMode } from '../lib/session';
  import { errorMessage, isAbortError } from '../lib/errors';
  import type { Entry, EntryReference, Relation, Sense } from '../lib/types';
  import EntryPicker from './EntryPicker.svelte';

  interface Props {
    entry: Entry;
    scope?: number | null;
    refresh: () => Promise<boolean>;
    onSaved: () => void;
    onSaveStart: () => void;
    aspectPairs?: 'only' | 'exclude';
    showArchived?: boolean;
  }

  let {
    entry,
    scope = null,
    refresh,
    onSaved,
    onSaveStart,
    aspectPairs,
    showArchived = false,
  }: Props = $props();

  const relationshipTypes = [
    'aspect_pair',
    'paronym',
    'synonym',
    'antonym',
    'derivation',
    'related',
  ];

  let editing = $state(false);
  let editingId = $state<number | null>(null);
  let selected = $state<EntryReference | null>(null);
  let relationType = $state('related');
  let ownSense = $state<number | null>(null);
  let otherSense = $state<number | null>(null);
  let otherSenses = $state<Sense[]>([]);
  let notes = $state('');
  let explanation = $state('');
  let originalExplanation = $state('');
  let error = $state('');

  let lookupController: AbortController | undefined;
  let lookupVersion = 0;

  let scoped = $derived(
    entry.relations.filter((relation) => {
      const senseId =
        relation.direction === 'outgoing' ? relation.source_sense_id : relation.target_sense_id;
      if (aspectPairs === 'only') {
        return (
          relation.relation_type === 'aspect_pair' &&
          (senseId === null ||
            entry.senses.some((sense) => sense.id === senseId && (sense.active || showArchived)))
        );
      }
      if (aspectPairs === 'exclude' && relation.relation_type === 'aspect_pair') return false;
      return senseId === scope;
    }),
  );

  onDestroy(() => lookupController?.abort());

  async function pick(item: EntryReference | null): Promise<void> {
    lookupController?.abort();
    const version = ++lookupVersion;
    selected = item;
    otherSense = null;
    otherSenses = [];
    if (!item) return;

    const controller = new AbortController();
    lookupController = controller;
    try {
      const detail = await request<Entry>(`/api/lexemes/${item.id}`, { signal: controller.signal });
      if (version === lookupVersion) otherSenses = detail.senses;
    } catch (err) {
      if (version === lookupVersion && !isAbortError(err)) error = errorMessage(err);
    }
  }

  async function start(relation?: Relation): Promise<void> {
    editing = true;
    editingId = relation?.id ?? null;
    relationType = relation?.relation_type ?? (aspectPairs === 'only' ? 'aspect_pair' : 'related');
    ownSense = relation
      ? relation.direction === 'outgoing'
        ? relation.source_sense_id
        : relation.target_sense_id
      : scope;
    notes = relation?.notes ?? '';
    explanation = relation?.explanation ?? '';
    originalExplanation = relation?.ai_explanation ?? '';
    error = '';

    if (relation) {
      await pick({ id: relation.other_id, lemma: relation.other_lemma, pos: relation.other_pos });
      if (selected?.id === relation.other_id) {
        otherSense =
          relation.direction === 'outgoing' ? relation.target_sense_id : relation.source_sense_id;
      }
    } else {
      await pick(null);
    }
  }

  async function save(): Promise<void> {
    if (!selected) {
      error = 'Select a related entry';
      return;
    }
    onSaveStart();
    error = '';
    try {
      const url = `/api/lexemes/${entry.id}/relations${editingId ? `/${editingId}` : ''}`;
      await mutate(url, editingId ? 'PUT' : 'POST', {
        target_lexeme_id: selected.id,
        relation_type: relationType,
        source_sense_id: ownSense,
        target_sense_id: otherSense,
        notes,
        ...(relationType === 'paronym' ? { explanation } : {}),
      });
      if (await refresh()) {
        editing = false;
        onSaved();
      }
    } catch (err) {
      error = errorMessage(err);
    }
  }

  async function remove(relation: Relation): Promise<void> {
    if (!confirm(`Remove relationship to ${relation.other_lemma}?`)) return;
    onSaveStart();
    error = '';
    try {
      await mutate(`/api/lexemes/${entry.id}/relations/${relation.id}`, 'DELETE');
      if (await refresh()) onSaved();
    } catch (err) {
      error = errorMessage(err);
    }
  }
</script>

{#if scoped.length || $editMode}
  <div class="mt-4 rounded-xl p-3 bg-base-200/50 border border-base-300">
    <div class="flex justify-between items-center mb-2">
      <h4 class="text-sm font-semibold">
        {aspectPairs === 'only'
          ? 'Aspect pairs'
          : scope === null
            ? 'Entry-wide relationships'
            : 'Related to this meaning'}
      </h4>
      {#if $editMode}
        <button
          class="btn btn-xs btn-outline"
          onclick={() => {
            editing ? (editing = false) : void start();
          }}
        >
          {editing ? 'Cancel' : '+ Link'}
        </button>
      {/if}
    </div>

    {#each [...new Set(scoped.map((r) => (aspectPairs === 'only' ? r.other_id : r.id)))] as groupId}
      {@const group = scoped.filter(
        (r) => (aspectPairs === 'only' ? r.other_id : r.id) === groupId,
      )}
      {@const first = group[0]}
      <div class="border-t border-base-300 py-2 text-sm">
        <div class="flex flex-wrap items-center gap-2">
          {#if aspectPairs !== 'only'}<span class="badge badge-sm"
              >{first.relation_type.replace('_', ' ')}{first.relation_type === 'derivation'
                ? first.direction === 'outgoing'
                  ? ' →'
                  : ' ←'
                : ''}</span
            >{/if}
          <a
            class="link link-primary russian font-semibold"
            href={`/word/${first.other_id}`}
            onclick={(event) => {
              if (!isPlainClick(event)) return;
              event.preventDefault();
              navigate(`/word/${first.other_id}`);
            }}>{first.other_lemma}</a
          >
          {#if aspectPairs === 'only' && first.other_aspect}<span class="text-xs opacity-65"
              >{first.other_aspect}</span
            >{/if}
        </div>
        {#each group as relation (relation.id)}
          {@const ownId =
            relation.direction === 'outgoing' ? relation.source_sense_id : relation.target_sense_id}
          {@const ownMeaning = entry.senses.find((s) => s.id === ownId)?.meaning}
          <div class="flex flex-wrap gap-2 items-center mt-1">
            {#if aspectPairs === 'only'}<small class="opacity-70"
                >{ownMeaning ?? 'Source meaning unspecified'} ↔ {relation.other_sense_meaning ??
                  'Partner meaning unspecified'}</small
              >
            {:else if relation.other_sense_meaning}<small class="opacity-70"
                >{relation.other_sense_meaning}</small
              >{/if}
            {#if relation.relation_type === 'paronym'}
              <div class="w-full space-y-1">
                {#if relation.explanation}
                  <p class="whitespace-pre-wrap">
                    <strong>Difference in usage:</strong>
                    {relation.explanation}
                  </p>
                  {#if relation.ai_explanation}
                    <span class="badge badge-sm"
                      >{relation.explanation === relation.ai_explanation
                        ? 'AI suggestion'
                        : 'Edited explanation'}</span
                    >
                  {/if}
                {/if}
                {#if relation.ai_explanation && relation.ai_explanation !== relation.explanation}
                  <details>
                    <summary class="cursor-pointer text-xs opacity-70"
                      >Original AI explanation</summary
                    >
                    <p class="whitespace-pre-wrap mt-1">{relation.ai_explanation}</p>
                  </details>
                {/if}
              </div>
            {/if}
            {#if relation.origin === 'ai'}<span class="badge badge-sm"
                >AI {relation.reviewed ? '· reviewed' : 'suggestion'}</span
              >{/if}
            {#if relation.notes && $editMode}<small>{relation.notes}</small>{/if}
            {#if relation.via_spelling}
              <small>Via <a class="link russian" href={`/word/${relation.via_spelling.id}`}
                >{relation.via_spelling.lemma}</a></small>
            {:else if $editMode}<button class="btn btn-ghost btn-xs" onclick={() => start(relation)}
                >Edit</button
              ><button class="btn btn-ghost btn-xs" onclick={() => remove(relation)}>Remove</button
              >{/if}
          </div>
        {/each}
      </div>
    {/each}

    {#if editing && $editMode}
      <form
        class="space-y-3 border-t border-base-300 pt-3"
        onsubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <div class="field">
          <span>Related entry</span>
          <EntryPicker {selected} onSelect={pick} />
        </div>
        <label class="field">
          <span>Relationship type</span>
          <select bind:value={relationType}>
            {#each relationshipTypes as type}
              <option value={type}>{type.replace('_', ' ')}</option>
            {/each}
          </select>
        </label>
        {#if scope === null}
          <label class="field">
            <span>This entry's sense (optional)</span>
            <select bind:value={ownSense}>
              <option value={null}>Whole entry</option>
              {#each entry.senses as sense}<option value={sense.id}>{sense.meaning}</option>{/each}
            </select>
          </label>
        {/if}
        <label class="field">
          <span>Related entry's sense</span>
          <select bind:value={otherSense}>
            <option value={null}>Whole entry</option>
            {#each otherSenses as sense}<option value={sense.id}>{sense.meaning}</option>{/each}
          </select>
        </label>
        {#if relationType === 'paronym'}
          <label class="field">
            <span>Difference in usage</span>
            <textarea bind:value={explanation} maxlength="3000"></textarea>
            <small>Shown with the paronym pair on both word pages.</small>
          </label>
          {#if originalExplanation}
            <details>
              <summary class="cursor-pointer text-sm">Original AI explanation</summary>
              <p class="whitespace-pre-wrap mt-1">{originalExplanation}</p>
            </details>
          {/if}
        {/if}
        <label class="field">
          <span>Private notes</span>
          <textarea bind:value={notes}></textarea>
        </label>
        {#if error}<p class="text-error text-sm" role="alert">{error}</p>{/if}
        <button class="btn btn-primary btn-sm">Save relationship</button>
      </form>
    {/if}
    {#if error && !editing}<p class="text-error text-sm" role="alert">{error}</p>{/if}
  </div>
{/if}
