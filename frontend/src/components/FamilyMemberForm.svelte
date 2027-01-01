<script lang="ts">
  import { untrack } from 'svelte';
  import EntryPicker from './EntryPicker.svelte';
  import { mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import type { EntryReference, FamilyMember } from '../lib/types';
  let {
    familyId,
    member,
    initialWord = null,
    onSaved,
    onCancel,
  }: {
    familyId: number;
    member?: FamilyMember;
    initialWord?: EntryReference | null;
    onSaved: () => Promise<void>;
    onCancel: () => void;
  } = $props();
  const initial = untrack(() => ({ member, initialWord }));
  let selected = $state<EntryReference | null>(
    initial.member
      ? { id: initial.member.lexeme_id, lemma: initial.member.lemma, pos: initial.member.pos }
      : initial.initialWord,
  );
  let branch = $state(initial.member?.branch ?? ''),
    prefix = $state(initial.member?.prefix ?? ''),
    note = $state(initial.member?.usage_note ?? ''),
    busy = $state(false),
    error = $state('');
  async function save() {
    if (!selected) {
      error = 'Choose a dictionary word';
      return;
    }
    busy = true;
    error = '';
    try {
      await mutate(
        `/api/families/${familyId}/members${member ? `/${member.id}` : ''}`,
        member ? 'PUT' : 'POST',
        {
          lexeme_id: selected.id,
          branch,
          prefix,
          usage_note: note,
          ...(member ? { revision: member.revision } : {}),
        },
      );
      await onSaved();
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
</script>

<form
  class="surface p-4 my-4 space-y-3"
  onsubmit={(e) => {
    e.preventDefault();
    void save();
  }}
>
  <h4 class="font-semibold">{member ? 'Edit family membership' : 'Add a dictionary word'}</h4>
  {#if member}<p class="russian">{member.lemma}</p>{:else}<EntryPicker
      {selected}
      onSelect={(word) => (selected = word)}
    />{/if}
  <label class="field"
    ><span>Prefix branch</span><input
      bind:value={branch}
      maxlength="100"
      placeholder="e.g. подписать; empty for the general family"
    /></label
  >
  <label class="field"
    ><span>Prefix</span><input bind:value={prefix} maxlength="40" placeholder="e.g. под-" /></label
  >
  <label class="field"
    ><span>Meaning and usage in this branch</span><textarea bind:value={note} maxlength="1500"
    ></textarea></label
  >
  <p class="text-xs opacity-65">
    A branch groups related verbs and their nouns/adjectives. It does not assert a direct derivation
    or an aspect partnership.
  </p>
  {#if error}<p role="alert" class="text-error">{error}</p>{/if}
  <button class="btn btn-primary btn-sm" disabled={busy}>Save membership</button>
  <button class="btn btn-ghost btn-sm" type="button" disabled={busy} onclick={onCancel}
    >Cancel</button
  >
</form>
