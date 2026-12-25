// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { mount, unmount } from 'svelte';
import Search from '../src/pages/Search.svelte';
import { request } from '../src/lib/http';

vi.mock('../src/lib/http', () => ({ request: vi.fn() }));
vi.mock('../src/lib/navigation', () => ({
  isPlainClick: vi.fn(),
  navigate: vi.fn(),
  rememberPosition: vi.fn(),
  restorePosition: vi.fn(),
}));

let component: ReturnType<typeof mount>;

beforeEach(() => {
  document.body.innerHTML = '';
  history.replaceState({}, '', '/');
  vi.mocked(request).mockImplementation(async (path) => {
    if (path === '/api/books') {
      return [
        { id: 1, title: 'Book 1', edition: '' },
        { id: 2, title: 'Book 2', edition: 'Second edition' },
        { id: 3, title: 'Book 3', edition: '' },
      ];
    }
    if (path === '/api/tags') return [];
    if (path === '/api/meta') return { parts_of_speech: [] };
    return { items: [], total: 0, pages: 1 };
  });
});

afterEach(async () => {
  await unmount(component);
  vi.mocked(request).mockReset();
});

function field(label: string) {
  const node = [...document.querySelectorAll('select, input')].find(
    (element) =>
      element.getAttribute('aria-label') === label ||
      element.closest('label')?.querySelector('span')?.textContent?.trim() === label,
  );
  expect(node).toBeDefined();
  return node as HTMLSelectElement | HTMLInputElement;
}

function change(label: string, value: string, event = 'change') {
  const node = field(label);
  node.value = value;
  node.dispatchEvent(new Event(event, { bubbles: true }));
}

function waitForBookFilter(expected: Record<string, string[]>) {
  return vi.waitFor(() => {
    const params = new URLSearchParams(window.location.search);
    for (const [key, values] of Object.entries(expected))
      expect(params.getAll(key)).toEqual(values);
  });
}

it('restores legacy links and can subtract one book with the existing page range', async () => {
  history.replaceState({}, '', '/?book_id=2&pdf_page=10&page=2');
  component = mount(Search, { target: document.body });
  await waitForBookFilter({ include_book_id: ['2'], pdf_page_min: ['10'], pdf_page_max: ['10'] });
  await vi.waitFor(() => expect(field('Book 2 · Second edition').value).toBe('include'));
  change('Book 1', 'exclude');
  await waitForBookFilter({ include_book_id: ['2'], exclude_book_id: ['1'], page: ['1'] });
  expect(document.body.textContent).toContain('Excluding entries associated with Book 1');
});

it('waits for a page range book when matching multiple books', async () => {
  history.replaceState({}, '', '/?include_book_id=2&include_book_id=3&book_match=one');
  component = mount(Search, { target: document.body });
  await waitForBookFilter({ include_book_id: ['2', '3'], book_match: ['one'] });
  await vi.waitFor(() => expect(field('Match included books').value).toBe('one'));
  const searches = () =>
    vi.mocked(request).mock.calls.filter(([path]) => path.startsWith('/api/lexemes?')).length;
  const before = searches();
  change('From page', '20', 'input');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('Choose a book for the page range.'),
  );
  expect(searches()).toBe(before);
  change('Page range book', '3');
  await waitForBookFilter({ page_book_id: ['3'], book_match: ['one'], pdf_page_min: ['20'] });
});

it('keeps the strict evidence basis separate and persists it in the URL', async () => {
  history.replaceState({}, '', '/?exclude_book_id=1&exclude_book_id=2&exclude_book_id=3');
  component = mount(Search, { target: document.body });
  await vi.waitFor(() => expect(field('Book reference basis').value).toBe('recorded'));
  change('Book reference basis', 'verified');
  await waitForBookFilter({ exclude_book_id: ['1', '2', '3'], book_basis: ['verified'] });
  change('Book reference basis', 'recorded');
  await waitForBookFilter({ book_basis: [] });
});

it('separates no recorded source from unconfirmed source and preserves book exclusions', async () => {
  history.replaceState({}, '', '/?exclude_book_id=1&reference_status=none&page=2');
  component = mount(Search, { target: document.body });
  await vi.waitFor(() => expect(field('Book reference status').value).toBe('none'));
  await waitForBookFilter({ reference_status: ['none'], exclude_book_id: ['1'] });
  change('Book reference status', 'unconfirmed');
  await waitForBookFilter({ reference_status: ['unconfirmed'], exclude_book_id: ['1'], page: ['1'] });
  change('Book reference status', '');
  await waitForBookFilter({ reference_status: [], exclude_book_id: ['1'] });
});

it('can hide pending matches in excluded books and inspect the last scan', async () => {
  history.replaceState({}, '', '/?exclude_book_id=1&reference_status=pending');
  component = mount(Search, { target: document.body });
  await vi.waitFor(() => expect(field('Book reference status').value).toBe('pending'));
  const box = [...document.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')].find(
    (input) => input.closest('label')?.textContent?.includes('Also exclude pending'),
  );
  box!.click();
  await waitForBookFilter({ exclude_pending: ['1'], exclude_book_id: ['1'] });
  change('Book reference status', 'no_hits');
  await waitForBookFilter({ reference_status: ['no_hits'] });
  change('Book 1', 'ignore');
  await waitForBookFilter({ exclude_pending: [], exclude_book_id: [] });
});

it('explains excluding every book and keeps the titles filter in the URL', async () => {
  history.replaceState({}, '', '/?exclude_book_id=1&exclude_book_id=2&exclude_book_id=3');
  component = mount(Search, { target: document.body });
  await vi.waitFor(() => expect(document.body.textContent).toContain('no confirmed book reference'));
  change('Names and vocabulary', 'title');
  await waitForBookFilter({ identity: ['title'], exclude_book_id: ['1', '2', '3'] });
  change('Book 1', 'ignore');
  await vi.waitFor(() => expect(document.body.textContent).not.toContain('no confirmed book reference'));
});

it('restores Not from a book without a fake book ID, combines with status and clears it', async () => {
  history.replaceState({}, '', '/?not_from_book=include&page=2');
  component = mount(Search, { target: document.body });
  await vi.waitFor(() => expect(field('Not from a book').value).toBe('include'));
  expect(document.body.textContent).toContain('Showing entries with no confirmed book reference');
  change('Book reference status', 'unconfirmed');
  await waitForBookFilter({
    not_from_book: ['include'],
    include_book_id: [],
    reference_status: ['unconfirmed'],
    page: ['1'],
  });
  change('Book reference status', '');
  change('Not from a book', 'exclude');
  await waitForBookFilter({ not_from_book: ['exclude'], reference_status: [] });
  expect(document.body.textContent).toContain('Only entries with a confirmed book reference');
  const clear = [...document.querySelectorAll('button')].find(
    (button) => button.textContent?.trim() === 'Clear books',
  );
  clear!.click();
  await waitForBookFilter({ not_from_book: [] });
});

it('combines the virtual book with a real book while keeping page ranges real', async () => {
  history.replaceState({}, '', '/?include_book_id=1&not_from_book=include&book_match=all');
  component = mount(Search, { target: document.body });
  await vi.waitFor(() => expect(field('Match included books').value).toBe('all'));
  expect(document.body.textContent).toContain('No entry can belong to a book');
  change('Match included books', 'one');
  change('From page', '5', 'input');
  await waitForBookFilter({
    include_book_id: ['1'],
    not_from_book: ['include'],
    book_match: ['one'],
    pdf_page_min: ['5'],
  });
  expect(document.body.textContent).not.toContain('Choose a book for the page range');
  change('Book 2 · Second edition', 'include');
  await vi.waitFor(() => expect(document.body.textContent).toContain('Choose a book for the page range'));
  expect([...(field('Page range book') as HTMLSelectElement).options].map((o) => o.value)).toEqual([
    '', '1', '2',
  ]);
});
