<script lang="ts">
  import AccessPage from './AccessPage.svelte';
  import { onMount } from 'svelte';
  import { mutate, request } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import { user, canReadBooks } from '../lib/session';
  import type { Book, User } from '../lib/types';

  let books = $state<Book[]>([]);
  let busy = $state(true);
  let error = $state('');

  let saving = $state(false);
  let accessError = $state('');

  async function setPublicAccess(enabled: boolean) {
    if (saving || !$user?.can_manage_books) return;
    if (
      enabled &&
      !window.confirm(
        'Allow anyone to read all current and future books without signing in? Original PDFs stay private.',
      )
    )
      return;
    saving = true;
    accessError = '';
    try {
      const result = await mutate<{ public_books: boolean }>('/api/book-access', 'POST', {
        public_books: enabled,
      });
      if ($user?.can_manage_books) $user = { ...$user, public_books: result.public_books };
    } catch (reason) {
      accessError = 'Could not verify the change. Reload to check access. ' + errorMessage(reason);
    } finally {
      saving = false;
    }
  }

  onMount(async () => {
    try {
      if (!$canReadBooks) return;
      if ($user?.can_manage_books) {
        const current = await request<User>('/api/auth/me');
        if ($user?.username === current.username) $user = current;
      }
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

{#if $user?.can_manage_books && !busy}
  <section class="surface p-5 mb-6" aria-label="Book access">
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div>
        <h3 class="font-semibold" aria-live="polite">
          {$user.public_books ? 'Public reading is on' : 'Public reading is off'}
        </h3>
        <p class="text-sm mt-1">
          {$user.public_books
            ? 'Anyone can read all current and future books, including illustrations.'
            : 'Only reviewers and editors can read full pages.'}
          Original PDFs stay private.
        </p>
      </div>
      <button
        class="btn btn-sm {$user.public_books ? 'btn-primary' : 'btn-outline'}"
        disabled={saving}
        onclick={() => setPublicAccess(!$user?.public_books)}
        >{saving
          ? 'Saving…'
          : $user.public_books
            ? 'Turn off public reading'
            : 'Allow public reading'}</button
      >
    </div>
    {#if accessError}<p class="text-error mt-3" role="alert">{accessError}</p>{/if}
  </section>
{/if}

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
