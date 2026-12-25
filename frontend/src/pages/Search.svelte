<script lang="ts">
  import { isPlainClick } from '../lib/navigation';
  import { onDestroy, onMount, untrack } from 'svelte';
  import { request } from '../lib/http';
  import { rememberPosition, restorePosition, navigate } from '../lib/navigation';
  import { editMode, reviewMode } from '../lib/session';
  import { errorMessage, isAbortError } from '../lib/errors';
  import { effectiveReviewStatus } from '../lib/searchFilters';
  import type { Book, Metadata, Page, Summary, Tag } from '../lib/types';

  const statuses = ['visible', 'all', 'unreviewed', 'kept', 'followup'];
  const initial = new URLSearchParams(window.location.search);
  const tagCategories = ['grammatical', 'semantic', 'usage'];
  const bookModes = {
    any: 'At least one',
    all: 'All',
    one: 'Exactly one',
  };
  type BookMatch = keyof typeof bookModes;
  const referenceStatuses = {
    '': 'Any',
    confirmed: 'Confirmed book reference',
    unconfirmed: 'Unconfirmed book source',
    pending: 'Pending or deferred book review',
    no_hits: 'No hits in last full scan',
    none: 'No recorded book source',
  };
  type ReferenceStatus = keyof typeof referenceStatuses;
  const statusHelp: Record<ReferenceStatus, string> = {
    '': 'Any status is allowed. Choose a status to check the entry across all books.',
    confirmed: 'At least one book has a confirmed link, including a verified glossary or table.',
    unconfirmed: 'Book history exists, but no occurrence is confirmed.',
    pending: 'A match awaits review in at least one book. Another book may already be confirmed.',
    no_hits: 'No match in the last saved full scan and no confirmed link. OCR can miss words.',
    none: 'No confirmed link or recorded book history. This can include manual or older entries.',
  };
  const initialReferenceStatus = initial.get('reference_status');

  const initialBookIds = [...new Set(initial.getAll('include_book_id'))];
  const legacyBookId = initial.get('book_id');
  const initialBookMatch = initial.get('book_match');

  let query = $state(initial.get('q') ?? '');
  let status = $state(initial.get('status') ?? 'visible');
  let page = $state(Math.max(1, Number(initial.get('page')) || 1));
  let pos = $state(initial.get('pos') ?? '');
  let kind = $state(initial.get('entry_type') ?? '');
  let includedBooks = $state(
    initialBookIds.length ? initialBookIds : legacyBookId ? [legacyBookId] : [],
  );
  let excludedBooks = $state([...new Set(initial.getAll('exclude_book_id'))]);
  const initialUnlinked = initial.get('not_from_book');
  let notFromBook = $state(
    initialUnlinked === 'include' || initialUnlinked === 'exclude' ? initialUnlinked : '',
  );
  const includeUnlinked = $derived(notFromBook === 'include');
  const includeCount = $derived(includedBooks.length + Number(includeUnlinked));
  let excludePending = $state(initial.get('exclude_pending') === '1');
  let bookMatch = $state<BookMatch>(
    initialBookMatch === 'all' || initialBookMatch === 'one' ? initialBookMatch : 'any',
  );
  let bookBasis = $state(initial.get("book_basis") === "verified" ? "verified" : "recorded");
  let identity = $state(initial.get('identity') ?? '');
  let referenceStatus = $state<ReferenceStatus>(
    initialReferenceStatus === 'confirmed' || initialReferenceStatus === 'unconfirmed' ||
      initialReferenceStatus === 'pending' || initialReferenceStatus === 'no_hits' ||
      initialReferenceStatus === 'none' ? initialReferenceStatus : '',
  );
  let pageBookId = $state(initial.get('page_book_id') ?? '');
  const initialPageKind =
    initial.has('printed_page') ||
    initial.has('printed_page_min') ||
    initial.has('printed_page_max')
      ? 'printed'
      : 'pdf';
  let pageKind = $state(initialPageKind);
  let pageFrom = $state(
    initial.get(`${initialPageKind}_page_min`) ?? initial.get(`${initialPageKind}_page`) ?? '',
  );
  let pageTo = $state(
    initial.get(`${initialPageKind}_page_max`) ?? initial.get(`${initialPageKind}_page`) ?? '',
  );
  let selectedTags = $state<number[]>(
    initial
      .getAll('tag_id')
      .map(Number)
      .filter((id) => Number.isSafeInteger(id) && id > 0),
  );

  let tags = $state<Tag[]>([]);
  let books = $state<Book[]>([]);
  let metadata = $state<Metadata | null>(null);
  let results = $state<Page<Summary> | null>(null);
  let busy = $state(false);
  let error = $state('');
  let advanced = $state(
    [...initial.keys()].some((key) => !['q', 'status', 'page', 'page_size'].includes(key)),
  );
  const pageRangeActive = $derived(!!(pageFrom || pageTo));
  const pageRangeNeedsBook = $derived(
    pageRangeActive && includedBooks.length > 1 && !includedBooks.includes(pageBookId),
  );
  const bookLabels = $derived(new Map(books.map((book) => [String(book.id), bookLabel(book)])));
  const includedLabels = $derived(includedBooks.map((id) => bookLabels.get(id) ?? `Book #${id}`));
  const excludedLabels = $derived(excludedBooks.map((id) => bookLabels.get(id) ?? `Book #${id}`));

  let debounceTimer: ReturnType<typeof setTimeout> | undefined;
  let controller: AbortController | undefined;
  let requestVersion = 0;

  onMount(() => {
    void loadMetadata();
    void load();
  });
  onDestroy(() => {
    clearTimeout(debounceTimer);
    controller?.abort();
  });

  async function loadMetadata(): Promise<void> {
    try {
      [tags, books, metadata] = await Promise.all([
        request<Tag[]>('/api/tags'),
        request<Book[]>('/api/books'),
        request<Metadata>('/api/meta'),
      ]);
    } catch (err) {
      error = errorMessage(err);
    }
  }

  function schedule(): void {
    page = 1;
    results = null;
    controller?.abort();
    requestVersion += 1;
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => void load(), 250);
  }

  function bookLabel(book: Book): string {
    return [book.title, book.edition].filter(Boolean).join(' · ');
  }

  function setBook(id: string, choice: string): void {
    includedBooks = includedBooks.filter((book) => book !== id);
    excludedBooks = excludedBooks.filter((book) => book !== id);
    if (choice === 'include') includedBooks = [...includedBooks, id];
    if (choice === 'exclude') excludedBooks = [...excludedBooks, id];
    if (!includedBooks.includes(pageBookId)) pageBookId = '';
    schedule();
  }

  function clearBooks(): void {
    includedBooks = [];
    excludedBooks = [];
    notFromBook = '';
    excludePending = false;
    bookMatch = 'any';
    bookBasis = 'recorded';
    referenceStatus = '';
    pageBookId = '';
    schedule();
  }

  function searchParameters(): URLSearchParams {
    const params = new URLSearchParams({
      q: query,
      status: effectiveReviewStatus($reviewMode, status),
      page: String(page),
      page_size: '40',
    });

    if (pos) params.set('pos', pos);
    if (kind) params.set('entry_type', kind);
    for (const id of includedBooks) params.append('include_book_id', id);
    for (const id of excludedBooks) params.append('exclude_book_id', id);
    if (notFromBook) params.set('not_from_book', notFromBook);
    if (bookBasis === 'verified') params.set('book_basis', bookBasis);
    if (excludedBooks.length && excludePending) params.set('exclude_pending', '1');
    if (identity) params.set('identity', identity);
    if (referenceStatus) params.set('reference_status', referenceStatus);
    if (includeCount > 1 && bookMatch !== 'any') params.set('book_match', bookMatch);
    if (pageRangeActive && pageBookId) params.set('page_book_id', pageBookId);
    if (pageFrom) params.set(`${pageKind}_page_min`, pageFrom);
    if (pageTo) params.set(`${pageKind}_page_max`, pageTo);
    for (const tagId of selectedTags) params.append('tag_id', String(tagId));

    return params;
  }

  async function load(): Promise<void> {
    controller?.abort();
    const version = ++requestVersion;
    const nextController = new AbortController();
    controller = nextController;
    busy = true;
    error = '';

    if (pageRangeNeedsBook) {
      busy = false;
      return;
    }
    if (pageFrom && pageTo && Number(pageFrom) > Number(pageTo)) {
      error = 'First page must not be greater than the last';
      busy = false;
      return;
    }

    try {
      const value = await request<Page<Summary>>(`/api/lexemes?${searchParameters()}`, {
        signal: nextController.signal,
      });
      if (version !== requestVersion) return;

      results = value;
      const url = new URL(window.location.href);
      url.search = searchParameters().toString();
      window.history.replaceState({}, '', url.pathname + url.search);
      rememberPosition();
      restorePosition();
    } catch (err) {
      if (version === requestVersion && !isAbortError(err)) error = errorMessage(err);
    } finally {
      if (version === requestVersion) busy = false;
    }
  }

  function changeMode(): void {
    status = 'visible';
    page = 1;
    results = null;
    void load();
  }

  // Hidden entries are never requested when Review Mode is disabled.
  $effect(() => {
    if (!$reviewMode && status !== 'visible') {
      // Run the reset without subscribing to its incidental synchronous reads.
      untrack(changeMode);
    }
  });

  function toggleTag(id: number): void {
    selectedTags = selectedTags.includes(id)
      ? selectedTags.filter((selected) => selected !== id)
      : [...selectedTags, id];
    schedule();
  }
</script>

<svelte:head
  ><title>{query.trim() ? `Search · ${query.trim()} | Ruslex` : 'Dictionary | Ruslex'}</title
  ></svelte:head
>

<div class="mb-7">
  <p class="kicker">Dictionary</p>
  <h2 class="text-3xl md:text-4xl font-bold mt-2">
    Russian vocabulary<span class="text-primary">.</span>
  </h2>
  <p class="opacity-60 mt-2">Find words, expressions, meanings and textbook references.</p>
</div>

<section class="surface p-5 mb-6 space-y-4">
  <input
    type="search"
    class="input input-lg input-bordered w-full"
    aria-label="Search Russian or English"
    placeholder="Search Russian or English…"
    bind:value={query}
    oninput={schedule}
  />
  {#if $reviewMode}
    <div class="flex flex-wrap items-center gap-2 text-sm">
      <span class="meta-label mr-2">Review status</span>
      {#each statuses as option}
        <button
          class={`btn btn-sm ${status === option ? 'btn-primary' : 'btn-ghost'}`}
          onclick={() => {
            status = option;
            schedule();
          }}>{option}</button
        >
      {/each}
    </div>
  {/if}

  <button
    class="btn btn-sm btn-ghost"
    aria-expanded={advanced}
    onclick={() => {
      advanced = !advanced;
    }}
  >
    {advanced ? '▾' : '▸'} Filters: book, page, names, tags, grammar
  </button>
  {#if advanced}
    <label class="field mt-3">
      <span>Names and vocabulary</span>
      <select bind:value={identity} onchange={schedule}>
        <option value="">Vocabulary including places</option>
        <option value="geography">Geographical names</option>
        <option value="aside">All names set aside</option>
        <option value="person">People</option>
        <option value="organization">Organizations</option>
        <option value="title">Titles and brands</option>
        <option value="linked">Grouped entries and dependent forms</option>
        <option value="all">All entries including grouped forms and names</option>
      </select>
    </label>
    <fieldset aria-labelledby="book-filter-label" class="min-w-0 border-t border-base-300 pt-3">
      <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
        <h3 id="book-filter-label" class="text-sm font-semibold">Books</h3>
        {#if includedBooks.length || excludedBooks.length || notFromBook || referenceStatus}
          <button type="button" class="btn btn-ghost btn-xs" onclick={clearBooks}
            >Clear books</button
          >
        {/if}
      </div>
      <div class="max-h-64 overflow-y-auto">
        {#each books as book (book.id)}
          {@const id = String(book.id)}
          <label class="flex items-center justify-between gap-3 border-b border-base-300/60 py-2">
            <span class="min-w-0 text-sm break-words">{bookLabel(book)}</span>
            <select
              class="select select-sm w-28 shrink-0"
              aria-label={bookLabel(book)}
              value={includedBooks.includes(id)
                ? 'include'
                : excludedBooks.includes(id)
                  ? 'exclude'
                  : 'ignore'}
              onchange={(event) => setBook(id, event.currentTarget.value)}
            >
              <option value="ignore">Ignore</option>
              <option value="include">Include</option>
              <option value="exclude">Exclude</option>
            </select>
          </label>
        {/each}
      </div>
      <label class="flex items-center justify-between gap-3 py-2">
        <span class="min-w-0 text-sm font-medium">Not from a book</span>
        <select
          class="select select-sm w-28 shrink-0"
          aria-label="Not from a book"
          aria-describedby="unlinked-help"
          bind:value={notFromBook}
          onchange={schedule}
        >
          <option value="">Ignore</option>
          <option value="include">Include</option>
          <option value="exclude">Exclude</option>
        </select>
      </label>
      <p id="unlinked-help" class="text-xs opacity-70">
        No confirmed link to any book. Includes unresolved matches and updates as books are added.
      </p>
      <label class="field mt-3">
        <span>Book reference basis</span>
        <select bind:value={bookBasis} onchange={schedule} aria-describedby="basis-help">
          <option value="recorded">Confirmed book occurrences</option>
          <option value="verified">Saved contextual evidence only</option>
        </select>
      </label>
      <p id="basis-help" class="text-xs opacity-70 mt-1">
        {#if bookBasis === 'verified'}
          Real books and page ranges count only saved contextual evidence. A glossary link alone will not count.
        {:else}
          Real books and page ranges count saved contextual evidence and other confirmed uses, such as a glossary entry.
        {/if}
      </p>
      <label class="field mt-3">
        <span>Book reference status</span>
        <select bind:value={referenceStatus} onchange={schedule} aria-describedby="status-help">
          {#each Object.entries(referenceStatuses) as [value, label]}
            <option {value}>{label}</option>
          {/each}
        </select>
      </label>
      <p id="status-help" class="text-xs opacity-70 mt-1">{statusHelp[referenceStatus]}</p>
      {#if excludedBooks.length}
        <label class="flex items-center gap-2 mt-3 text-sm">
          <input type="checkbox" class="checkbox checkbox-sm" bind:checked={excludePending} onchange={schedule} />
          Also exclude pending and deferred matches in excluded books
        </label>
      {/if}
      {#if includeCount > 1}
        <label class="field mt-3">
          <span>Match included books</span>
          <select bind:value={bookMatch} onchange={schedule}>
            {#each Object.entries(bookModes) as [value, label] (value)}
              <option {value}>{label}</option>
            {/each}
          </select>
        </label>
      {/if}
    </fieldset>
    <div class="grid md:grid-cols-2 gap-4 pt-3 border-t border-base-300">
      <label class="field">
        <span>Part of speech</span>
        <select bind:value={pos} onchange={schedule}>
          <option value="">Any</option>
          {#each metadata?.parts_of_speech ?? [] as part}
            <option value={part.code}>{part.label}</option>
          {/each}
        </select>
      </label>
      <label class="field">
        <span>Entry type</span>
        <select bind:value={kind} onchange={schedule}>
          <option value="">All</option>
          <option value="word">Words</option>
          <option value="expression">Expressions</option>
          <option value="abbreviation">Abbreviations</option>
        </select>
      </label>
      <label class="field">
        <span>Page numbering</span>
        <select bind:value={pageKind} onchange={schedule}>
          <option value="pdf">PDF page</option>
          <option value="printed">Printed page</option>
        </select>
      </label>
      {#if includedBooks.length > 1}
        <label class="field">
          <span>Page range book</span>
          <select bind:value={pageBookId} onchange={schedule} aria-invalid={pageRangeNeedsBook}>
            <option value="">Choose a book</option>
            {#each includedBooks as id (id)}
              <option value={id}>{bookLabels.get(id) ?? `Book #${id}`}</option>
            {/each}
          </select>
        </label>
      {/if}
      <label class="field">
        <span>From page</span>
        <input type="text" inputmode="numeric" bind:value={pageFrom} oninput={schedule} />
      </label>
      <label class="field">
        <span>To page</span>
        <input type="text" inputmode="numeric" bind:value={pageTo} oninput={schedule} />
      </label>
    </div>

    {#if pageRangeNeedsBook}
      <p class="text-sm text-error" role="status">Choose a book for the page range.</p>
    {/if}

    {#each tagCategories as category}
      <div class="pt-3 border-t border-base-300">
        <p class="meta-label mb-2">{category} tags</p>
        <div class="flex flex-wrap gap-2">
          {#each tags.filter((tag) => tag.category === category) as tag}
            <button
              class={`badge cursor-pointer ${selectedTags.includes(tag.id) ? 'badge-primary' : 'badge-outline'}`}
              onclick={() => toggleTag(tag.id)}>{tag.name} · {tag.word_count}</button
            >
          {/each}
        </div>
      </div>
    {/each}
    <p class="text-xs opacity-55">Selected tags must all belong to one active sense.</p>
  {/if}
</section>

<div class="flex justify-between items-center mb-3">
  <h3 class="text-lg font-semibold">
    Entries <span class="text-base-content/50">{results?.total ?? '—'}</span>
  </h3>
  <span class="text-xs opacity-60">
    {busy ? 'Searching…' : query ? 'Relevance order' : 'Original entry order'}
  </span>
</div>

{#if includedLabels.length || excludedLabels.length || notFromBook || referenceStatus}
  <p class="text-sm opacity-75 mb-3">
    {#if referenceStatus}{referenceStatuses[referenceStatus]}.{/if}
    {#if includeUnlinked}
      {#if !includedLabels.length && referenceStatus === 'confirmed'}
        A confirmed reference is incompatible with “Not from a book”. Choose Any status to see unlinked entries.
      {:else if !includedLabels.length && pageRangeActive}
        Clear the page range to see entries without a book.
      {:else if !includedLabels.length}
        Showing entries with no confirmed book reference.
      {:else if bookMatch === 'all'}
        No entry can belong to a book and have no confirmed book reference. Choose At least one or Exactly one.
      {:else}
        Showing entries with no confirmed book reference or
        {bookBasis === 'verified' ? 'saved evidence in' : 'a confirmed link to'}
        {bookModes[bookMatch].toLowerCase()} of {includedLabels.join(', ')}.
      {/if}
    {:else if includedLabels.length === 1}
      {bookBasis === "verified" ? "Saved evidence in" : "Associated with"} {includedLabels[0]}.
    {:else if includedLabels.length > 1}
      {bookBasis === "verified" ? "Saved evidence in" : "Associated with"} {bookModes[bookMatch].toLowerCase()} of {includedLabels.join(', ')}.
    {/if}
    {#if notFromBook === 'exclude'}Only entries with a confirmed book reference are included.{/if}
    {#if excludedLabels.length}
      Excluding entries {bookBasis === "verified" ? "with saved evidence in" : "associated with"} {excludedLabels.join(' or ')}.{#if excludePending} Pending and deferred matches are excluded too.{/if}
      {#if books.length && books.every((book) => excludedBooks.includes(String(book.id))) && !notFromBook}
        <span class="block mt-1">{bookBasis === "verified" ? "These entries have no saved examples in the selected books. They may still have confirmed references." : "These entries have no confirmed book reference. Some may appear in the text and still need review."}</span>
      {/if}
    {/if}
  </p>
{/if}

{#if error}
  <div class="alert alert-error mb-4" role="alert">
    {error}
    <button class="btn btn-sm" onclick={() => load()}>Retry</button>
  </div>
{/if}

<section class="surface divide-y divide-base-300">
  {#if !results && busy}
    <div class="p-8 text-center"><span class="loading loading-spinner"></span></div>
  {/if}
  {#if results?.items.length === 0}
    <div class="p-10 text-center opacity-70">No matching entries.</div>
  {/if}
  {#each results?.items ?? [] as word (word.id)}
    <a
      href={`/word/${word.id}`}
      onpointerdown={rememberPosition}
      class="block p-4 md:p-5 hover:bg-base-200/50 transition-colors"
      onclick={(event) => {
        if (!isPlainClick(event)) return;
        event.preventDefault();
        navigate(`/word/${word.id}`);
      }}
    >
      <div class="flex gap-3 items-center flex-wrap">
        <strong class="russian text-xl">{word.stressed_lemma ?? word.lemma}</strong>
        <span class="badge badge-ghost"
          >{metadata?.parts_of_speech.find((part) => part.code === word.pos)?.label ??
            word.pos}</span
        >
        {#if word.entry_type === 'abbreviation'}<span class="badge badge-outline">Abbreviation</span
          >{/if}
        {#if word.identity_kind}<span class="badge badge-outline">{word.identity_kind === 'geography' ? 'Place' : word.identity_kind === 'person' ? 'Person' : word.identity_kind === 'title' ? 'Title or brand' : 'Organization'}</span>{/if}
        {#if word.aspect}<span class="badge badge-outline">{word.aspect}</span>{/if}
        {#if $reviewMode}<span class="badge badge-warning">{word.human_status}</span>{/if}
      </div>
      <p class="text-sm opacity-75 mt-1">{word.gloss_preview || 'No sense recorded'}</p>
      <div class="flex gap-2 flex-wrap mt-2">
        {#each word.tags.slice(0, 5) as tag}
          <span class="badge badge-sm badge-outline">{tag.name}</span>
        {/each}
        {#if word.reference_status === 'unconfirmed' || word.reference_status === 'none'}
          <span class="text-xs opacity-70">{referenceStatuses[word.reference_status]}</span>
        {:else}
          <span class="text-xs opacity-50">{word.page_count} ref. pages</span>
        {/if}
      </div>
    </a>
  {/each}
</section>

{#if results && results.pages > 1}
  <div class="join flex justify-center mt-5">
    <button
      class="btn join-item"
      disabled={page <= 1}
      onclick={() => {
        page--;
        void load();
      }}
    >
      Previous
    </button>
    <button class="btn join-item btn-disabled">{page} / {results.pages}</button>
    <button
      class="btn join-item"
      disabled={page >= results.pages}
      onclick={() => {
        page++;
        void load();
      }}
    >
      Next
    </button>
  </div>
{/if}
{#if $editMode}
  <button class="btn btn-primary mt-6" onclick={() => navigate('/new')}>+ Add entry</button>
{/if}
