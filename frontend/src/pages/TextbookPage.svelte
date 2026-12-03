<script lang="ts">
  import { onMount } from 'svelte';
  import { request } from '../lib/http';
  import { errorMessage } from '../lib/errors';

  interface Props { pageId: number }
  let { pageId }: Props = $props();

  type TextbookPage = {
    page_id: number; book_id: number; title: string; edition: string;
    pdf_page: number; printed_page: number; markdown: string; source: string;
  };

  let page = $state<TextbookPage | null>(null);
  let busy = $state(true);
  let error = $state('');

  onMount(() => {
    void request<TextbookPage>(`/api/textbook-pages/${pageId}`)
      .then((value) => { page = value; })
      .catch((reason) => { error = errorMessage(reason); })
      .finally(() => { busy = false; });
  });
</script>

<svelte:head>
  <title>{page ? `${page.title} · PDF ${page.pdf_page} | Ruslex` : 'Textbook page | Ruslex'}</title>
</svelte:head>

<div class="mb-5">
  <p class="kicker">Source text · read-only</p>
  <h2 class="text-2xl font-bold">Textbook page</h2>
  <p class="text-sm opacity-65 mt-2">
    Opened separately so your review stays at the same item. Use your browser's Find
    command to locate the word in the complete OCR text.
  </p>
</div>

{#if busy}
  <div class="loading loading-spinner" aria-label="Loading textbook page"></div>
{:else if error}
  <div class="alert alert-error" role="alert">{error}</div>
{:else if page}
  <section class="surface p-5">
    <h3 class="text-xl font-semibold">{page.title}{page.edition ? ` · ${page.edition}` : ''}</h3>
    <p class="text-sm opacity-70 mt-1">
      PDF page {page.pdf_page} · Printed page {page.printed_page}
    </p>
    <p class="text-xs opacity-60 mt-2">
      This is the stored OCR transcription, not an image of the original printed PDF.
    </p>
    <div class="border-t border-base-300 mt-5 pt-5">
      <div class="russian whitespace-pre-wrap break-words leading-relaxed text-base">{page.markdown}</div>
    </div>
  </section>
{/if}
