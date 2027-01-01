<script lang="ts">
  import { onMount } from 'svelte';
  import { mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import { downloadReview } from '../lib/reviewSelection';
  import { evidenceHref } from '../lib/evidence';
  let { close }: { close: () => void } = $props();
  type Item = {
    kind: 'alias' | 'rename' | 'contrast';
    id: number;
    old: string;
    new: string;
    target: number | null;
    issue: string;
    ticket?: string;
    pages: { id: number; pdf: number; title: string; surface: string; excerpt: string }[];
  };
  let items = $state<Item[]>([]),
    busy = $state(true),
    error = $state(''),
    chosen = $state<Item | null>(null);
  let page = $state<number | null>(null),
    confirmation = $state(''),
    backup = $state('');
  let expected = $derived(chosen?.kind === 'contrast' ? 'CORRECT ' + chosen.id : chosen?.new);
  const url = '/api/review/ai-batch/';
  onMount(async () => {
    try {
      items = (await mutate<{ items: Item[] }>(url + 'corrections', 'POST', {})).items;
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  });
  function downloadSources() {
    downloadReview('ruslex-sources', {
      corrections: items.map(({ kind, id, old, new: proposed, target, issue, pages }) => ({
        kind,
        id,
        old,
        proposed,
        target,
        issue,
        pages: pages.map(({ id, title, pdf, surface, excerpt }) => ({
          id,
          title,
          pdf,
          surface,
          excerpt,
        })),
      })),
    });
  }
  function select(item: Item | null) {
    chosen = item;
    page = null;
    confirmation = '';
    error = '';
  }
  async function save() {
    if (
      !chosen?.ticket ||
      busy ||
      confirmation !== expected ||
      (chosen.kind !== 'contrast' && page === null)
    )
      return;
    busy = true;
    error = '';
    try {
      const result = await mutate<{ backup: string }>(url + 'correct', 'POST', {
        ticket: chosen.ticket,
        page,
        confirmation,
      });
      backup = result.backup;
      items = items.filter((i) => i !== chosen);
      select(null);
    } catch (e) {
      error = errorMessage(e);
      confirmation = '';
    } finally {
      busy = false;
    }
  }
</script>

<button class="btn btn-sm btn-ghost" onclick={close} disabled={busy}>← Saved audits</button>
{#if !busy && items.length}
  <button class="btn btn-sm btn-outline" onclick={downloadSources}>Download source checks</button>
{/if}
<h4 class="font-semibold my-3">Check source spellings and explanations</h4>
<p class="text-sm mb-3">
  Review one correction at a time. Open the linked page and check the original wording. The source
  text and saved model decisions stay unchanged. Run preflight again after any corrections.
</p>
{#if error}<p role="alert" class="alert alert-error">{error}</p>{/if}
{#if backup}<p role="status" class="alert alert-success break-all">
    Correction saved. Backup · lexicon/review-backups/{backup}
  </p>{/if}
{#if busy}<p role="status">Working…</p>{/if}
{#each items as item}
  {#if !chosen || chosen === item}
    <article class="py-4 border-t border-base-300 space-y-3">
      {#if item.kind === 'contrast'}
        <strong>Paronym #{item.id} · Correct and approve</strong>
        <p>{item.old}</p>
        <p>{item.new}</p>
      {:else}
        <h5 class="font-semibold text-lg" lang="ru">
          <a href={'/word/' + item.id} target="_blank" rel="noopener" class="link">{item.old}</a> → {item.new}
        </h5>
        {#if item.target}<p>
            Link this spelling to <a
              class="link"
              target="_blank"
              rel="noopener"
              href={'/word/' + item.target}>entry #{item.target}</a
            >. Both records remain available.
          </p>
        {:else}<p>
            Rename entry #{item.id} and regenerate unambiguous forms. Conflicting pronunciations will
            be marked disputed.
          </p>{/if}
        {#if item.old === 'южно-африканский'}<p>
            Check for the ordinary adjective. Preserve the official name Южно-Африканская
            Республика.
          </p>{/if}
      {/if}
      {#if item.issue}<p class="font-medium">{item.issue}</p>
        {#each item.pages as p}
          <p>
            <a
              class="link"
              href={evidenceHref(p.id, item.id, p.surface)}
              target="_blank"
              rel="noopener">{p.title} · PDF {p.pdf} ↗</a
            >
            {p.excerpt}
          </p>
        {/each}
      {:else if chosen !== item}<button
          class="btn btn-sm btn-outline"
          disabled={busy}
          onclick={() => select(item)}>Inspect correction</button
        >
      {:else}
        {#each item.pages as p}
          <div class="bg-base-200 rounded-lg p-3">
            <a
              class="link"
              href={evidenceHref(p.id, item.id, p.surface)}
              target="_blank"
              rel="noopener">{p.title} · PDF {p.pdf} ↗</a
            >
            <p lang="ru" class="my-2">{p.excerpt}</p>
            <label class="flex gap-2"
              ><input
                class="radio radio-sm"
                type="radio"
                bind:group={page}
                value={p.id}
                disabled={busy}
              /> I checked this source and the intended meaning.</label
            >
          </div>
        {/each}
        <p>Type <code>{expected}</code> to confirm this live change.</p>
        <div class="flex flex-wrap gap-2">
          <input
            aria-label="Confirm correction"
            class="input input-sm input-bordered"
            autocomplete="off"
            bind:value={confirmation}
            disabled={busy}
          />
          <button
            class="btn btn-primary btn-sm"
            disabled={busy ||
              confirmation !== expected ||
              (item.kind !== 'contrast' && page === null)}
            onclick={save}>Back up and save correction</button
          >
          <button class="btn btn-sm" disabled={busy} onclick={() => select(null)}>Cancel</button>
        </div>
      {/if}
    </article>
  {/if}
{:else}
  {#if !busy && !error}<p>No outstanding matching corrections.</p>{/if}
{/each}
