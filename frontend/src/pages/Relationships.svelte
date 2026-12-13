<script lang="ts">
  import { onMount } from 'svelte';
  import { request } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import type { Page } from '../lib/types';
  type Link = {
    id: number;
    explanation?: string;
    ai_explanation?: string;
    source_id: number;
    target_id: number;
    source_lemma: string;
    target_lemma: string;
    source_meaning: string | null;
    target_meaning: string | null;
  };
  const initial = new URLSearchParams(location.search);
  let kind = $state(initial.get('type') ?? 'paronym'),
    page = $state(Number(initial.get('page')) || 1),
    data = $state<Page<Link> | null>(null),
    error = $state(''),
    busy = $state(false);
  async function load() {
    busy = true;
    error = '';
    try {
      const params = new URLSearchParams({ type: kind, page: String(page) });
      data = await request<Page<Link>>(`/api/relationships?${params}`);
      history.replaceState({}, '', `/relationships?${params}`);
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
  onMount(() => {
    void load();
  });
</script>

<svelte:head><title>Relationships · {kind} | Ruslex</title></svelte:head>
<h2 class="text-3xl font-bold mb-5">Relationships</h2>
<label class="field mb-5"
  ><span>Relationship type</span><select
    bind:value={kind}
    onchange={() => {
      page = 1;
      void load();
    }}
    >{#each ['paronym', 'aspect_pair', 'synonym', 'antonym', 'derivation', 'related'] as type}<option
        value={type}>{type.replace('_', ' ')}</option
      >{/each}</select
  ></label
>
{#if error}<p role="alert" class="alert alert-error">{error}</p>{/if}
{#each data?.items ?? [] as link}<article class="surface p-4 my-3">
    <a class="link russian" href={`/word/${link.source_id}`}>{link.source_lemma}</a> ↔
    <a class="link russian" href={`/word/${link.target_id}`}>{link.target_lemma}</a>
    <p class="text-sm opacity-70">
      {link.source_meaning ?? 'Meaning unspecified'} ↔ {link.target_meaning ??
        'Meaning unspecified'}
    </p>
    {#if kind === 'paronym' && link.explanation}
      <p class="whitespace-pre-wrap mt-2">
        <strong>Difference in usage:</strong>
        {link.explanation}
      </p>
      {#if link.ai_explanation}<span class="badge badge-sm mt-1"
          >{link.explanation === link.ai_explanation ? 'AI suggestion' : 'Edited explanation'}</span
        >{/if}
    {/if}
  </article>{:else}{#if data}<p>No saved relationships of this type.</p>{/if}{/each}
<div class="flex gap-3 my-4">
  <button
    class="btn btn-outline btn-sm"
    disabled={busy || page <= 1}
    onclick={() => {
      page--;
      void load();
    }}>Previous</button
  ><span>{data?.page ?? 1} / {data?.pages ?? 1}</span><button
    class="btn btn-outline btn-sm"
    disabled={busy || !data || page >= data.pages}
    onclick={() => {
      page++;
      void load();
    }}>Next</button
  >
</div>
