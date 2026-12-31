<script lang="ts">
  import { editMode } from '../lib/session';
  import type { Entry } from '../lib/types';
  let { entry }: { entry: Entry } = $props();
</script>

{#if entry.families?.length || $editMode}
  <section class="surface p-5 my-5">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h3 class="font-semibold">Word families</h3>
      {#if $editMode && entry.entry_type === 'word'}<a
          class="btn btn-outline btn-xs"
          href={`/families?word=${entry.id}`}>Add to a family</a
        >{/if}
    </div>
    {#each entry.families ?? [] as family (family.id)}
      <div class="border-t border-base-300 py-3 mt-2">
        <a class="link link-primary russian font-semibold" href={`/families/${family.family_id}`}
          >{family.label}</a
        >
        {#if family.via_spelling}
          <small>Via <a class="link russian" href={`/word/${family.via_spelling.id}`}
            >{family.via_spelling.lemma}</a></small>
        {/if}
        {#if family.origin === 'ai'}<span class="badge badge-sm ml-2"
            >AI {family.reviewed ? '· reviewed' : 'suggestion'}</span
          >{/if}
        {#if family.branch}<p class="text-sm">
            Branch: <span class="russian">{family.branch}</span>{family.prefix
              ? ` · ${family.prefix}`
              : ''}
          </p>{/if}
        {#if family.usage_note}<p class="text-sm whitespace-pre-wrap mt-1">
            {family.usage_note}
          </p>{/if}
      </div>
    {/each}
    {#if !entry.families?.length}<p class="text-sm opacity-65 mt-2">No family assigned yet.</p>{/if}
  </section>
{/if}
