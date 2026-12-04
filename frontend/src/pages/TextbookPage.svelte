<script lang="ts">
  import { onMount } from 'svelte';
  import { request } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import BookNavigation from '../components/BookNavigation.svelte';
  import type { BookContents } from '../lib/types';

  interface Props { pageId?: number; bookId?: number }
  let { pageId, bookId }: Props = $props();

  type TextbookPage = {
    page_id: number; book_id: number; title: string; edition: string;
    pdf_page: number; printed_page: number; markdown: string; source: string;
  };

  let page = $state<TextbookPage | null>(null);
  let book = $state<BookContents | null>(null);
  let pageHtml = $state('');
  let busy = $state(true);
  let error = $state('');

  onMount(async () => {
    try {
      if (bookId !== undefined) {
        book = await request<BookContents>(`/api/books/${bookId}/pages`);
        if (!book.pages.length) return;
      }
      const firstPageId = pageId ?? book!.pages[0].page_id;
      const [value, { renderTextbookMarkdown }] = await Promise.all([
        request<TextbookPage>(`/api/textbook-pages/${firstPageId}`),
        import('../lib/textbookMarkdown'),
      ]);
      book ??= await request<BookContents>(`/api/books/${value.book_id}/pages`);
      pageHtml = renderTextbookMarkdown(value.markdown);
      page = value;
    } catch (reason) {
      error = errorMessage(reason);
    } finally {
      busy = false;
    }
  });
</script>

<svelte:head>
  <title>{page ? `${page.title} · PDF ${page.pdf_page} | Ruslex` : book ? `${book.title} | Ruslex` : 'Book reader | Ruslex'}</title>
</svelte:head>

<div class="mb-5">
  <a class="link link-primary text-sm" href="/books">← Books</a>
</div>

{#if busy}
  <div class="loading loading-spinner" aria-label="Loading textbook page"></div>
{:else if error}
  <div class="alert alert-error" role="alert">{error}</div>
{:else if page && book}
  <div class="mb-5"><BookNavigation pages={book.pages} pageId={page.page_id} /></div>
  <section class="surface p-5">
    <h2 lang="ru" class="text-xl font-semibold">{page.title}{page.edition ? ` · ${page.edition}` : ''}</h2>
    <p class="text-sm opacity-70 mt-1">
      PDF page {page.pdf_page} · Printed page {page.printed_page}
    </p>
    <article lang="ru" class="textbook-markdown russian border-t border-base-300 mt-5 pt-5 break-words leading-relaxed">
      {@html pageHtml}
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
    h1 { font-size: 1.65em; }
    h2 { font-size: 1.4em; }
    h3 { font-size: 1.2em; }
    h4 { font-size: 1.1em; }
    :is(p, ul, ol, blockquote, pre, hr, .textbook-table) { margin-block: 0.85em; }
    :is(ul, ol) { padding-inline-start: 1.65em; }
    ul { list-style-type: disc; }
    ol { list-style-type: decimal; }
    li > :is(ul, ol) { margin-block: 0.25em; }
    a { color: var(--color-primary); text-decoration: underline; text-underline-offset: 0.15em; }
    blockquote { border-inline-start: 3px solid var(--color-base-300); padding-inline-start: 1em; }
    hr { border-color: var(--color-base-300); }
    code, pre { border-radius: 0.25em; background: var(--color-base-200); }
    code { padding: 0.1em 0.25em; }
    pre { padding: 0.75em; overflow-x: auto; }
    pre code { padding: 0; }
    .textbook-table, .katex-block { overflow-x: auto; }
    table { border-collapse: collapse; }
    th, td {
      border: 1px solid var(--color-base-300);
      padding: 0.35em 0.65em;
      text-align: start;
      vertical-align: top;
    }
    th { background: var(--color-base-200); }
    .textbook-illustration { color: var(--color-base-content); opacity: 0.7; font-size: 0.875em; }
  }
  .textbook-markdown > :global(:first-child) { margin-block-start: 0; }
  .textbook-markdown > :global(:last-child) { margin-block-end: 0; }
</style>
