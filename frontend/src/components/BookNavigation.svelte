<script lang="ts">
  import { navigate } from '../lib/navigation';
  import type { BookPage } from '../lib/types';

  interface Props { pages: BookPage[]; pageId: number }
  let { pages, pageId }: Props = $props();
  let index = $derived(pages.findIndex((page) => page.page_id === pageId));

  function goTo(page: BookPage): void {
    navigate(`/textbook-page/${page.page_id}`);
  }
</script>

<nav aria-label="Book pages" class="grid grid-cols-2 items-center gap-3 sm:flex sm:justify-between">
  <button class="btn btn-outline btn-sm col-start-1 row-start-1 justify-self-start" disabled={index <= 0} onclick={() => goTo(pages[index - 1])}>
    ← Previous
  </button>
  <label class="col-span-2 row-start-2 flex flex-wrap items-center justify-center gap-2 text-sm">
    <span>Page</span>
    <select
      class="select select-bordered select-sm max-w-full"
      value={pageId}
      onchange={(event) => navigate(`/textbook-page/${event.currentTarget.value}`)}
    >
      {#each pages as page (page.page_id)}
        <option value={page.page_id}>PDF {page.pdf_page} · Printed {page.printed_page}</option>
      {/each}
    </select>
    <span class="opacity-60">{index + 1} / {pages.length}</span>
  </label>
  <button class="btn btn-outline btn-sm col-start-2 row-start-1 justify-self-end" disabled={index < 0 || index >= pages.length - 1} onclick={() => goTo(pages[index + 1])}>
    Next →
  </button>
</nav>
