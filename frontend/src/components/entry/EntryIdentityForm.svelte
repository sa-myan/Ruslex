<script lang="ts">
  import { untrack } from 'svelte';
  import type { Entry, Metadata } from '../../lib/types';

  interface Props {
    entry: Entry;
    metadata: Metadata | null;
    onSave: (fields: Record<string, unknown>) => Promise<boolean>;
    onCancel: () => void;
  }

  let { entry, metadata, onSave, onCancel }: Props = $props();

  let lemma = $state(untrack(() => entry.lemma));
  let pos = $state(untrack(() => entry.pos));
  let entryType = $state(untrack(() => entry.entry_type));
  let aspect = $state(untrack(() => entry.aspect ?? ''));
  let animacy = $state(untrack(() => entry.animacy ?? ''));
  let expansion = $state(untrack(() => entry.metadata?.expansion ?? ''));
  let reading = $state(untrack(() => entry.metadata?.reading ?? ''));
  let category = $state(untrack(() => entry.metadata?.category ?? ''));
  let saving = $state(false);

  async function save(): Promise<void> {
    saving = true;
    try {
      const saved = await onSave({
        lemma,
        pos,
        entry_type: entryType,
        aspect: aspect || null,
        animacy: animacy || null,
        metadata: { expansion, reading, category },
      });
      if (saved) onCancel();
    } finally {
      saving = false;
    }
  }
</script>

<form
  class="surface p-5 mb-4 space-y-3"
  onsubmit={(event) => {
    event.preventDefault();
    void save();
  }}
>
  <div class="grid md:grid-cols-2 gap-3">
    <label class="field">
      <span>Russian headword</span>
      <input disabled={saving} bind:value={lemma} required />
    </label>
    <label class="field">
      <span>Part of speech</span>
      <select
        disabled={saving}
        bind:value={pos}
        onchange={() => {
          if (pos !== 'NOUN') animacy = '';
          if (pos !== 'VERB') aspect = '';
        }}
      >
        {#each metadata?.parts_of_speech ?? [] as part}
          <option value={part.code}>{part.label} ({part.code})</option>
        {/each}
      </select>
    </label>
    <label class="field">
      <span>Entry type</span>
      <select disabled={saving} bind:value={entryType}>
        <option value="word">Word</option>
        <option value="expression">Expression</option>
        <option value="abbreviation">Abbreviation</option>
      </select>
    </label>
    {#if pos === 'VERB'}
      <label class="field">
        <span>Aspect</span>
        <select disabled={saving} bind:value={aspect}>
          <option value="">Not set</option>
          {#each metadata?.aspects ?? [] as value}<option {value}>{value}</option>{/each}
        </select>
      </label>
    {/if}
    {#if pos === 'NOUN'}
      <label class="field">
        <span>Noun animacy</span>
        <select disabled={saving} bind:value={animacy}>
          <option value="">Not set</option>
          {#each metadata?.animacies ?? [] as value}<option {value}>{value}</option>{/each}
        </select>
      </label>
    {/if}
  </div>
  <label class="field"
    ><span>Learner category (optional)</span><input
      disabled={saving}
      bind:value={category}
      maxlength="500"
    /></label
  >
  {#if entryType === 'abbreviation'}<label class="field"
      ><span>Russian expansion</span><input
        disabled={saving}
        bind:value={expansion}
        maxlength="500"
      /></label
    ><label class="field"
      ><span>How it is read</span><input
        disabled={saving}
        bind:value={reading}
        maxlength="500"
      /></label
    >{/if}
  <button class="btn btn-primary" disabled={saving}>Save details</button>
  <button class="btn ml-2" type="button" disabled={saving} onclick={onCancel}>Cancel</button>
</form>
