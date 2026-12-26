<script lang="ts">
  import { onMount } from 'svelte';
  import { request } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import type { Stats } from '../lib/types';

  let stats = $state<Stats | null>(null);
  let error = $state('');

  onMount(() => {
    void request<Stats>('/api/stats')
      .then((data) => {
        stats = data;
      })
      .catch((err) => {
        error = errorMessage(err);
      });
  });
</script>

<svelte:head><title>Statistics | Ruslex</title></svelte:head>

<p class="kicker">Active dictionary</p>
<h2 class="text-3xl font-bold mt-2 mb-6">Statistics</h2>
<p class="mb-4 text-sm opacity-70">
  Active records only. Review states describe vocabulary decisions, not proof that every example or
  meaning has been checked.
</p>
{#if error}<div class="alert alert-error" role="alert">{error}</div>{/if}
{#if stats}
  <div class="grid sm:grid-cols-2 lg:grid-cols-3 gap-4">
    {#each Object.entries(stats.counts) as [title, count]}
      <div class="surface p-5">
        <p class="meta-label">{title}</p>
        <p class="text-3xl font-semibold mt-3">{count.toLocaleString()}</p>
      </div>
    {/each}
  </div>
  <div class="grid md:grid-cols-2 gap-4 mt-5">
    <section class="surface p-5">
      <h3 class="font-bold mb-3">Active entry categories</h3>
      {#each Object.entries(stats.entry_types ?? {}) as [type, count]}
        <p class="py-2 flex justify-between border-b border-base-300">
          <span
            >{type === 'abbreviation'
              ? 'Abbreviations'
              : type === 'expression'
                ? 'Expressions'
                : 'Words'}</span
          >
          <strong>{count.toLocaleString()}</strong>
        </p>
      {/each}
    </section>
    <section class="surface p-5">
      <h3 class="font-bold mb-3">Entry review statuses</h3>
      {#each Object.entries(stats.word_status) as [status, count]}
        <p class="py-2 flex justify-between border-b border-base-300">
          <span>{status}</span><strong>{count}</strong>
        </p>
      {/each}
    </section>
    <section class="surface p-5">
      <h3 class="font-bold mb-3">OCR review statuses</h3>
      {#each Object.entries(stats.review_status) as [status, count]}
        <p class="py-2 flex justify-between border-b border-base-300">
          <span>{status}</span><strong>{count}</strong>
        </p>
      {/each}
    </section>
  </div>
{:else if !error}
  <span class="loading loading-spinner"></span>
{/if}
