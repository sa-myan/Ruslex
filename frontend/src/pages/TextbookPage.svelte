<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { markEvidence } from '../lib/evidence';
  import { readState, writeState } from '../lib/pageState';
  import { canReadBooks } from '../lib/session';
  import AccessPage from './AccessPage.svelte';
  import { request } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import BookNavigation from '../components/BookNavigation.svelte';
  import type { BookContents } from '../lib/types';

  interface Props {
    pageId?: number;
    bookId?: number;
  }
  let { pageId, bookId }: Props = $props();

  type TextbookPage = {
    images?: Record<string, string>;
    original_pdf?: string | null;
    page_id: number;
    book_id: number;
    title: string;
    edition: string;
    pdf_page: number;
    printed_page: number;
    markdown: string;
    proofread_markdown?: string;
    corrections?: {before: string; after: string}[];
    ocr_spellings?: Record<string, string>;
    source?: string;
    highlight?: { surface: string; context: string } | null;
  };

  let page = $state<TextbookPage | null>(null);
  let book = $state<BookContents | null>(null);
  let pageHtml = $state('');
  let sourceHtml = $state('');
  let original = $state(false);
  let busy = $state(true);
  let error = $state('');
  let article = $state<HTMLElement>();
  let highlightMissing = $state(false);

  onMount(async () => {
    if (!$canReadBooks) return;
    try {
      if (bookId !== undefined) {
        book = await request<BookContents>(`/api/books/${bookId}/pages`);
        if (!book.pages.length) return;
      }
      const saved =
        bookId !== undefined
          ? readState<number | undefined>(`book:${bookId}`, undefined)
          : undefined;
      const firstPageId =
        pageId ?? (book!.pages.some((p) => p.page_id === saved) ? saved : book!.pages[0].page_id);
      const [value, { renderTextbookMarkdown }] = await Promise.all([
        request<TextbookPage>(`/api/textbook-pages/${firstPageId}${location.search}`),
        import('../lib/textbookMarkdown'),
      ]);
      book ??= await request<BookContents>(`/api/books/${value.book_id}/pages`);
      sourceHtml = renderTextbookMarkdown(value.markdown, value.images, {}, true);
      pageHtml = value.proofread_markdown !== undefined
        ? renderTextbookMarkdown(value.proofread_markdown, value.images, {}, true)
        : renderTextbookMarkdown(value.markdown, value.images, value.ocr_spellings);
      original = !!(value.highlight && value.proofread_markdown !== undefined);
      page = value;
      writeState(`book:${value.book_id}`, value.page_id);
      busy = false;
      await tick();
      const highlightRequested = ['word', 'ocr_review', 'construction'].some((key) =>
        new URLSearchParams(location.search).has(key),
      );
      if (article && value.highlight)
        highlightMissing = !markEvidence(article, value.highlight.surface, value.highlight.context);
      else highlightMissing = highlightRequested;
    } catch (reason) {
      error = errorMessage(reason);
    } finally {
      busy = false;
    }
  });
</script>

<svelte:head>
  <title
    >{page
      ? `${page.title} · PDF ${page.pdf_page} | Ruslex`
      : book
        ? `${book.title} | Ruslex`
        : 'Book reader | Ruslex'}</title
  >
</svelte:head>

<div class="mb-5">
  <a class="link link-primary text-sm" href="/books">← Books</a>
</div>

{#if !$canReadBooks}
  <AccessPage path={location.pathname} />
{:else if busy}
  <div class="loading loading-spinner" aria-label="Loading textbook page"></div>
{:else if error}
  <div class="alert alert-error" role="alert">{error}</div>
{:else if page && book}
  <div class="mb-5"><BookNavigation pages={book.pages} pageId={page.page_id} /></div>
  <section class="surface p-5">
    <h2 lang="ru" class="text-xl font-semibold">
      {page.title}{page.edition ? ` · ${page.edition}` : ''}
    </h2>
    <p class="text-sm opacity-70 mt-1">
      PDF page {page.pdf_page} · Printed page {page.printed_page}
    </p>
    {#if highlightMissing}<p class="text-sm opacity-70">
        The saved excerpt could not be located for highlighting on this version of the page.
      </p>{/if}
    {#if page.original_pdf}<a
        class="link inline-block my-3"
        href={page.original_pdf}
        target="_blank"
        rel="noopener noreferrer">Open original PDF page ↗</a
      >{/if}
    {#if page.corrections?.length}
      <div class="flex flex-wrap items-center gap-3 mt-3">
        <strong class="text-sm">{original ? 'Original OCR' : 'PDF-checked reading'}</strong>
        <button class="btn btn-sm btn-outline" onclick={() => { original = !original; }}>
          {original ? 'Show corrected reading' : 'Show original OCR'}
        </button>
      </div>
      <details class="text-sm mt-3">
        <summary class="cursor-pointer">{page.corrections.length} spelling and text corrections</summary>
        <ul lang="ru" class="russian mt-2">
          {#each page.corrections as edit}
            <li>{edit.before} → {edit.after}</li>
          {/each}
        </ul>
      </details>
    {:else if page.ocr_spellings && Object.keys(page.ocr_spellings).length}
      <details class="text-sm mt-3">
        <summary class="cursor-pointer">Suggested OCR readings</summary>
        <p class="opacity-75 mt-2">
          Readings use a Russian dictionary or the surrounding phrase. Check stress against the
          original page.
        </p>
        <ul class="mt-2 russian" lang="ru">
          {#each Object.entries(page.ocr_spellings) as [word, reading]}
            <li>{word} → {reading}</li>
          {/each}
        </ul>
      </details>
    {/if}
    <article
      bind:this={article}
      lang="ru"
      class="textbook-markdown russian border-t border-base-300 mt-5 pt-5 break-words leading-relaxed"
    >
      {@html original ? sourceHtml : pageHtml}
    </article>
  </section>
  <div class="mt-5"><BookNavigation pages={book.pages} pageId={page.page_id} /></div>
{:else if book}
  <h2 lang="ru" class="text-xl font-semibold">{book.title}</h2>
  <p class="surface p-5 mt-5">This book has no imported pages yet.</p>
{/if}

<style>
  .textbook-markdown :global {
    :is(h1, h2, h3, h4, h5, h6) {
      margin-block: 1.25em 0.45em;
      line-height: 1.3;
      font-weight: 700;
    }
    h1 {
      font-size: 1.65em;
    }
    h2 {
      font-size: 1.4em;
    }
    h3 {
      font-size: 1.2em;
    }
    h4 {
      font-size: 1.1em;
    }
    :is(p, ul, ol, blockquote, pre, hr, .textbook-table) {
      margin-block: 0.85em;
    }
    :is(ul, ol) {
      padding-inline-start: 1.65em;
    }
    ul {
      list-style-type: disc;
    }
    ol {
      list-style-type: decimal;
    }
    li > :is(ul, ol) {
      margin-block: 0.25em;
    }
    a {
      color: var(--color-primary);
      text-decoration: underline;
      text-underline-offset: 0.15em;
    }
    blockquote {
      border-inline-start: 3px solid var(--color-base-300);
      padding-inline-start: 1em;
    }
    hr {
      border-color: var(--color-base-300);
    }
    code,
    pre {
      border-radius: 0.25em;
      background: var(--color-base-200);
    }
    code {
      padding: 0.1em 0.25em;
    }
    pre {
      padding: 0.75em;
      overflow-x: auto;
    }
    pre code {
      padding: 0;
    }
    .textbook-table,
    .katex-block {
      overflow-x: auto;
    }
    table {
      border-collapse: collapse;
    }
    th,
    td {
      border: 1px solid var(--color-base-300);
      padding: 0.35em 0.65em;
      text-align: start;
      vertical-align: top;
    }
    th {
      background: var(--color-base-200);
    }
    .textbook-illustration {
      color: var(--color-base-content);
      opacity: 0.7;
      font-size: 0.875em;
    }
  }
  .textbook-markdown > :global(:first-child) {
    margin-block-start: 0;
  }
  .textbook-markdown > :global(:last-child) {
    margin-block-end: 0;
  }
</style>
