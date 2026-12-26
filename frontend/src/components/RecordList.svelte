<script lang="ts">
  import { onMount } from 'svelte';
  import { readState, writeState } from '../lib/pageState';
  import OriginBadge from './OriginBadge.svelte';
  import { mutate } from '../lib/http';
  import { editMode } from '../lib/session';
  import { errorMessage } from '../lib/errors';
  import type { Example, Pattern } from '../lib/types';

  interface Props {
    wordId: number;
    senseId: number;
    kind: 'examples' | 'patterns';
    items: (Example | Pattern)[];
    patterns?: Pattern[];
    examples?: Example[];
    refresh: () => Promise<boolean>;
    onSaved: () => void;
    onSaveStart: () => void;
  }

  let {
    wordId,
    senseId,
    kind,
    items,
    refresh,
    onSaved,
    onSaveStart,
    patterns = [],
    examples = [],
  }: Props = $props();

  let editingId = $state<number | null>(null);
  let adding = $state(false);
  let russian = $state('');
  let english = $state('');
  let pattern = $state('');
  let error = $state('');
  let saving = $state(false);
  let coverageIds = $state<number[]>([]);
  $effect(() => {
    if (adding)
      writeState(`record:${wordId}:${senseId}:${kind}`, {
        editingId,
        russian,
        english,
        pattern,
        coverageIds,
      });
  });
  onMount(() => {
    const saved = readState<{
      editingId: number | null;
      russian: string;
      english: string;
      pattern: string;
      coverageIds?: number[];
    } | null>(`record:${wordId}:${senseId}:${kind}`, null);
    if (saved) {
      editingId = saved.editingId;
      russian = saved.russian;
      english = saved.english;
      pattern = saved.pattern;
      coverageIds = saved.coverageIds ?? [];
      adding = true;
    }
  });
  function discard() {
    adding = false;
    writeState(`record:${wordId}:${senseId}:${kind}`, null);
  }

  let visibleItems = $derived(items.filter((item) => item.active));

  function start(item?: Example | Pattern): void {
    editingId = item?.id ?? null;
    russian = item && 'russian' in item ? item.russian : '';
    english = item && 'english' in item ? item.english : '';
    pattern = item && 'pattern' in item ? item.pattern : '';
    coverageIds = item && 'russian' in item ? (item.pattern_ids ?? []) : [];
    error = '';
    adding = true;
  }

  async function save(): Promise<void> {
    onSaveStart();
    saving = true;
    error = '';
    try {
      const url = `/api/lexemes/${wordId}/senses/${senseId}/${kind}${editingId ? `/${editingId}` : ''}`;
      const body =
        kind === 'examples' ? { russian, english, pattern_ids: coverageIds } : { pattern };
      await mutate(url, editingId ? 'PUT' : 'POST', body);
      if (await refresh()) {
        discard();
        onSaved();
      }
    } catch (err) {
      error = errorMessage(err);
    } finally {
      saving = false;
    }
  }

  async function toggle(item: Example | Pattern): Promise<void> {
    onSaveStart();
    error = '';
    try {
      await mutate(`/api/lexemes/${wordId}/records/${kind}/${item.id}/active`, 'PATCH', {
        active: !item.active,
      });
      if (await refresh()) onSaved();
    } catch (err) {
      error = errorMessage(err);
    }
  }
</script>

{#if visibleItems.length || $editMode}
  <section class="mt-3">
    <div class="flex justify-between items-center mb-2">
      <h5 class="font-semibold text-sm capitalize">{kind}</h5>
      {#if $editMode}
        <button class="btn btn-xs btn-outline" onclick={() => start()}>+ Add</button>
      {/if}
    </div>
    <div class="space-y-2">
      {#each visibleItems as item (item.id)}
        <div class:opacity-50={!item.active} class="pl-3 border-l-2 border-base-300 text-sm">
          {#if 'russian' in item}
            <p class="russian" id={`example-${item.id}`}>{item.russian}</p>
            <OriginBadge origin={item.origin} reviewed={item.reviewed} />
            {#if item.pattern_ids?.length}<p class="text-xs opacity-65">
                Shows: {patterns
                  .filter((p) => item.pattern_ids?.includes(p.id))
                  .map((p) => p.pattern)
                  .join(' · ')}
              </p>{/if}
            {#if item.english}<p class="opacity-70">{item.english}</p>{/if}
          {:else}
            <p class="russian">{item.pattern}</p>
            <OriginBadge origin={item.origin} reviewed={item.reviewed} />
            {@const demonstrating = examples.filter((e) => e.pattern_ids?.includes(item.id))}
            <p class="text-xs opacity-65">
              {#if demonstrating.length}Examples: {#each demonstrating as e}<a
                    class="link mr-2"
                    href={`#example-${e.id}`}>#{e.id}</a
                  >{/each}{:else}Example coverage not yet established{/if}
            </p>
          {/if}
          {#if $editMode}
            <div class="flex gap-1 mt-1">
              <button class="btn btn-ghost btn-xs" onclick={() => start(item)}>Edit</button>
              <button class="btn btn-ghost btn-xs" onclick={() => toggle(item)}>
                {item.active ? 'Delete' : 'Restore'}
              </button>
            </div>
          {/if}
        </div>
      {/each}
    </div>

    {#if adding && $editMode}
      <form
        class="mt-3 p-3 bg-base-200 rounded-lg space-y-2"
        onsubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        {#if kind === 'examples'}
          <label class="field">
            <span>Russian example</span>
            <textarea disabled={saving} bind:value={russian} required></textarea>
          </label>
          <label class="field">
            <span>English translation</span>
            <textarea disabled={saving} bind:value={english}></textarea>
          </label>
          {#if patterns.length}<fieldset class="space-y-2">
              <legend>Patterns demonstrated</legend>{#each patterns as option}<label
                  class="flex gap-2 items-start"
                  ><input
                    type="checkbox"
                    class="checkbox checkbox-sm"
                    value={option.id}
                    disabled={saving}
                    bind:group={coverageIds}
                  /><span class="russian">{option.pattern}</span></label
                >{/each}
            </fieldset>{/if}
        {:else}
          <label class="field">
            <span>Grammar pattern</span>
            <textarea disabled={saving} bind:value={pattern} required></textarea>
          </label>
        {/if}
        {#if error}<p class="text-error text-sm" role="alert">{error}</p>{/if}
        <div class="flex gap-2">
          <button class="btn btn-primary btn-sm" disabled={saving}>Save</button>
          <button class="btn btn-sm" type="button" disabled={saving} onclick={discard}>
            Discard draft
          </button>
        </div>
      </form>
    {/if}
    {#if error && !adding}<p class="text-error text-sm" role="alert">{error}</p>{/if}
  </section>
{/if}
