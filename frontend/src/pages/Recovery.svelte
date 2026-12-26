<script lang="ts">
  import { onMount } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  type Item = { id: number; subject: string; label: string; reason: string; created_at: string };
  let next = $state<number | null>(null);
  let items = $state<Item[]>([]),
    error = $state(''),
    busy = $state(false),
    notice = $state('');
  async function load(older = false) {
    try {
      const response = await request<{ items: Item[]; next: number | null }>(
        `/api/recovery${older && next ? `?before=${next}` : ''}`,
      );
      items = older ? [...items, ...response.items] : response.items;
      next = response.next;
    } catch (e) {
      error = errorMessage(e);
    }
  }
  async function undo(id: number) {
    busy = true;
    error = '';
    try {
      await mutate('/api/recovery', 'POST', { id });
      notice = 'Restored.';
      await load();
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

<svelte:head><title>Undo changes | Ruslex</title></svelte:head>
<h2 class="text-3xl font-bold mb-4">Undo changes</h2>
<p class="mb-5">Recover a mistaken deletion. Deleted content is absent from the dictionary.</p>
{#if error}<p class="alert alert-error" role="alert">{error}</p>{/if}{#if notice}<p role="status">
    {notice}
  </p>{/if}
{#each items as item}<div class="surface p-4 my-3 flex gap-4 justify-between">
    <span>{item.reason} · {item.label} · {new Date(item.created_at).toLocaleString()}</span><button
      class="btn btn-outline btn-sm"
      disabled={busy}
      onclick={() => undo(item.id)}>Undo</button
    >
  </div>{:else}<p>No deletions to undo.</p>{/each}

{#if next}<button class="btn btn-outline btn-sm" onclick={() => load(true)}>Older changes</button
  >{/if}
