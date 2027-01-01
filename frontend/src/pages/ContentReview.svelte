<script lang="ts">
  import { onMount } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import { readState, writeState } from '../lib/pageState';
  type Item = {
    table: 'senses' | 'examples' | 'patterns';
    id: number;
    word_id: number;
    lemma: string;
    content: Record<string, string>;
    origin: string;
    fingerprint: string;
    issues?: string[];
  };
  const labels = { senses: 'Meaning', examples: 'Example', patterns: 'Usage pattern' };
  let last = $state<Item | null>(null);
  let item = $state<Item | null>(null),
    after = $state(readState('leisurely', 0)),
    error = $state(''),
    busy = $state(false);
  async function load() {
    busy = true;
    error = '';
    try {
      const r = await request<{ item: Item | null }>(`/api/content-review?after=${after}`);
      item = r.item;
      writeState('leisurely', after);
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
  async function next(reviewed = false) {
    if (!item || busy) return;
    busy = true;
    try {
      if (reviewed) {
        await mutate('/api/content-review', 'PATCH', {
          table: item.table,
          id: item.id,
          fingerprint: item.fingerprint,
        });
        last = item;
      } else after++;
      await load();
    } catch (e) {
      error = errorMessage(e);
      busy = false;
    }
  }
  onMount(() => {
    void load();
  });
</script>

<svelte:head><title>Review when convenient | Ruslex</title></svelte:head>
{#if last}<button
    class="btn btn-outline btn-sm mb-4"
    disabled={busy}
    onclick={async () => {
      try {
        await mutate('/api/content-review', 'PATCH', {
          table: last!.table,
          id: last!.id,
          action: 'undo',
          fingerprint: last!.fingerprint,
        });
        last = null;
        await load();
      } catch (e) {
        error = errorMessage(e);
      }
    }}>Undo last review</button
  >{/if}
<h2 class="text-3xl font-bold mb-4">Review when convenient</h2>
<p class="mb-5">
  Check one meaning, example or usage pattern at a time. Reviewed marks this version for everyone.
  Skip leaves it in the queue.
</p>
{#if error}<p class="alert alert-error" role="alert">{error}</p>{/if}
{#if item}<section class="surface p-5 space-y-4">
    <p class="kicker">{labels[item.table]}</p>
    <a
      class="link russian text-xl"
      href={`/word/${item.word_id}`}
      target="_blank"
      rel="noopener noreferrer">{item.lemma} ↗</a
    ><span class="badge ml-3">{item.origin === 'ai' ? 'AI' : 'Unverified'}</span
    >{#each item.issues ?? [] as reason}<p class="text-sm opacity-70">
        AI suggests checking: {reason}
      </p>{/each}{#each Object.values(item.content) as text}<p class="whitespace-pre-wrap">
        {text}
      </p>{/each}
    <div class="flex gap-3">
      <button class="btn btn-primary" disabled={busy} onclick={() => next(true)}>Reviewed</button
      ><button class="btn btn-outline" disabled={busy} onclick={() => next()}>Skip</button><a
        class="btn btn-ghost"
        href={`/word/${item.word_id}`}
        target="_blank"
        rel="noopener noreferrer">Open entry ↗</a
      >
    </div>
  </section>{:else if !busy}<p>Nothing to review here right now.</p>{/if}
