<script lang="ts">
  import AccessPage from './AccessPage.svelte';
  import { onMount } from 'svelte';
  import { request } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import { canReadBooks } from '../lib/session';
  import type { Book } from '../lib/types';

  let books = $state<Book[]>([]);
  let busy = $state(true);
  let error = $state('');

  onMount(async () => {
    try {
      if (!$canReadBooks) return;
      books = await request<Book[]>('/api/books');
    } catch (reason) {
      error = errorMessage(reason);
    } finally {
      busy = false;
    }
  });
</script>

<svelte:head><title>Books | Ruslex</title></svelte:head>

<h2 class="text-3xl font-bold mb-6">Books</h2>

{#if !$canReadBooks}
  <AccessPage path="/books" />
{:else if busy}
  <div class="loading loading-spinner" aria-label="Loading books"></div>
{:else if error}
  <div class="alert alert-error" role="alert">{error}</div>
{:else if !books.length}
  <p class="surface p-5">No books have been imported yet.</p>
{:else}
  <div class="grid gap-4 sm:grid-cols-2">
    {#each books as book (book.id)}
      <a class="surface p-5 block hover:border-primary" href={`/books/${book.id}`}>
        <h3 lang="ru" class="text-lg font-semibold">{book.title}</h3>
        {#if book.edition}<p class="text-sm opacity-70 mt-1">{book.edition}</p>{/if}
        <p class="text-sm opacity-65 mt-3">
          {book.page_count}
          {book.page_count === 1 ? 'page' : 'pages'}
        </p>
      </a>
    {/each}
  </div>
{/if}
