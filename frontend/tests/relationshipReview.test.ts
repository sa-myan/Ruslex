// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import RelationshipReview from '../src/pages/RelationshipReview.svelte';
import { request, mutate } from '../src/lib/http';

vi.mock('../src/lib/http', () => ({ request: vi.fn(), mutate: vi.fn() }));
const requestMock = vi.mocked(request);
const item = {
  id: 15,
  source_lexeme_id: 1,
  target_lexeme_id: 2,
  source_lemma: 'читать',
  target_lemma: 'прочитать',
  source_meaning: 'read',
  target_meaning: 'read through',
  relation_type: 'aspect_pair',
  reason: 'Synthetic deferred proposal',
  notes: '',
  review_status: 'deferred',
  book_title: 'Fixture Book',
  book_edition: '',
  source_pages: [],
};
let component: ReturnType<typeof mount>;

beforeEach(() => {
  sessionStorage.clear();
  document.body.innerHTML = '';
  requestMock.mockReset();
  requestMock.mockImplementation(async (url) => {
    const deferred =
      new URL(url, 'https://ruslex.example').searchParams.get('queue') === 'deferred';
    return {
      installed: true,
      counts: { deferred: 5 },
      total: deferred ? 5 : 0,
      item: deferred ? item : null,
    };
  });
});
afterEach(async () => {
  if (component) await unmount(component);
});

describe('relationship review queue selection', () => {
  it('loads deferred proposals when Pending is empty', async () => {
    component = mount(RelationshipReview, { target: document.body });
    flushSync();
    await vi.waitFor(() => expect(document.body.textContent).toContain('No proposals remain'));
    const select = document.querySelector('select')!;
    select.value = 'deferred';
    select.dispatchEvent(new Event('change', { bubbles: true }));
    await vi.waitFor(() => {
      expect(requestMock.mock.calls.at(-1)?.[0]).toContain('queue=deferred&after=0');
      expect(document.body.textContent).toContain('Synthetic deferred proposal');
      expect(document.body.textContent).toContain('5 items');
    });
  });
});

it('offers a visible retry when loading fails, then displays the deferred items', async () => {
  sessionStorage.setItem('ruslex:visitor:rel-queue:false', JSON.stringify('deferred'));
  requestMock.mockRejectedValueOnce(new Error('Connection interrupted'));
  component = mount(RelationshipReview, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Connection interrupted'));
  const retry = [...document.querySelectorAll('button')].find((button) =>
    button.textContent?.includes('Retry'),
  );
  expect(retry).toBeDefined();
  retry!.click();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('Synthetic deferred proposal'),
  );
});

it('shows a textual loading state while the deferred request is pending', async () => {
  sessionStorage.setItem('ruslex:visitor:rel-queue:false', JSON.stringify('deferred'));
  requestMock.mockImplementation(
    (_url, options) =>
      new Promise((_resolve, reject) => {
        options?.signal?.addEventListener('abort', () =>
          reject(new DOMException('Aborted', 'AbortError')),
        );
      }),
  );
  component = mount(RelationshipReview, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Loading deferred proposals'));
});

it('does not silently treat a positive count and missing item as an empty queue', async () => {
  requestMock.mockResolvedValue({ installed: true, counts: { pending: 5 }, total: 5, item: null });
  component = mount(RelationshipReview, { target: document.body });
  flushSync();
  await vi.waitFor(() => {
    expect(document.body.textContent).toContain('could not be loaded');
    expect(document.body.textContent).not.toContain('No proposals remain');
  });
});

it('times out a stalled request and offers retry instead of remaining blank', async () => {
  vi.useFakeTimers();
  requestMock.mockImplementation(
    (_url, options) =>
      new Promise((_resolve, reject) => {
        options?.signal?.addEventListener('abort', () =>
          reject(new DOMException('Aborted', 'AbortError')),
        );
      }),
  );
  component = mount(RelationshipReview, { target: document.body });
  flushSync();
  await vi.advanceTimersByTimeAsync(30000);
  flushSync();
  expect(document.body.textContent).toContain('Loading took too long');
  expect(
    [...document.querySelectorAll('button')].some((button) =>
      button.textContent?.includes('Retry'),
    ),
  ).toBe(true);
  vi.useRealTimers();
});

it('restores the deferred paronym queue and cursor independently', async () => {
  sessionStorage.setItem('ruslex:visitor:rel-queue:true', JSON.stringify('deferred'));
  sessionStorage.setItem('ruslex:visitor:rel-after:true', JSON.stringify(100));
  component = mount(RelationshipReview, { target: document.body, props: { paronyms: true } });
  flushSync();
  await vi.waitFor(() => {
    expect(requestMock.mock.calls.at(-1)?.[0]).toBe(
      '/api/paronym-review/next?queue=deferred&after=100',
    );
    expect(document.body.textContent).toContain('Synthetic deferred proposal');
  });
});

it('ignores a late Pending response after switching to Deferred', async () => {
  let release: (value: unknown) => void = () => {};
  requestMock.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        release = resolve;
      }),
  );
  component = mount(RelationshipReview, { target: document.body });
  flushSync();
  const select = document.querySelector('select')!;
  select.value = 'deferred';
  select.dispatchEvent(new Event('change', { bubbles: true }));
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('Synthetic deferred proposal'),
  );
  release({ installed: true, counts: {}, total: 0, item: null });
  await Promise.resolve();
  flushSync();
  expect(document.body.textContent).toContain('Synthetic deferred proposal');
});

it.each([false, true])(
  'renders distinct forms of the same word on one source page (paronyms=%s)',
  async (paronyms) => {
    sessionStorage.setItem(`ruslex:visitor:rel-queue:${paronyms}`, JSON.stringify('deferred'));
    const source = {
      page_id: 42,
      pdf_page: 7,
      printed_page: 5,
      title: 'Synthetic textbook',
      lexeme_id: 1,
      lemma: 'читать',
    };
    requestMock.mockResolvedValue({
      installed: true,
      counts: { approved: 36, deferred: 5, rejected: 5 },
      total: 5,
      item: {
        ...item,
        stale: false,
        confidence: '',
        source_sense_id: 11,
        target_sense_id: 12,
        source_pages: [
          { ...source, surface: 'читаю', context: 'Я читаю первую книгу.' },
          { ...source, surface: 'читал', context: 'Вчера я читал другую книгу.' },
        ],
      },
    });
    component = mount(RelationshipReview, { target: document.body, props: { paronyms } });
    flushSync();
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain('5 items');
      expect(document.body.textContent).toContain('Я читаю первую книгу.');
      expect(document.body.textContent).toContain('Вчера я читал другую книгу.');
      expect(document.querySelectorAll('[aria-label="Review actions"] button')).toHaveLength(4);
      expect(document.querySelectorAll('mark')).toHaveLength(2);
      const sourceLinks = [...document.querySelectorAll('a')].filter((link) =>
        link.textContent?.includes('Full page'),
      );
      expect(sourceLinks).toHaveLength(2);
      expect(sourceLinks.map((link) => new URL(link.href).searchParams.get('surface'))).toEqual([
        'читаю',
        'читал',
      ]);
      expect(sourceLinks.every((link) => new URL(link.href).searchParams.get('word') === '1')).toBe(
        true,
      );
    });
  },
);

it('filters combined paronyms and requires a fresh choice after recovery', async () => {
  const row = {
    ...item,
    id: 31,
    original: 15,
    category: 'paronyms',
    relation_type: 'paronym',
    stale: true,
    source_sense_id: 41,
    target_sense_id: null,
    target_meaning: null,
    choices: [[{ id: 41, meaning: 'read' }], [{ id: 82, meaning: 'finish reading' }]],
    synonyms: [
      { id: 39, source_lexeme_id: 2, source_sense_id: 82, target_sense_id: 41, notes: 'A note' },
    ],
    revision: 'current',
  };
  requestMock.mockResolvedValue({ installed: true, total: 1, item: row, counts: {} });
  component = mount(RelationshipReview, { target: document.body, props: { unified: true } });
  await vi.waitFor(() => expect(document.body.textContent).toContain('Meaning unspecified'));
  function choose(index: number, value: number) {
    const el = document.querySelectorAll('select')[index];
    el.selectedIndex = value;
    el.dispatchEvent(new Event('change', { bubbles: true }));
    flushSync();
  }
  choose(1, 1);
  await vi.waitFor(() =>
    expect(requestMock.mock.calls.at(-1)?.[0]).toBe(
      '/api/link-review/next?queue=pending&after=0&kind=paronym',
    ),
  );
  const approve = () =>
    [...document.querySelectorAll('button')].find((b) => b.textContent?.includes('Approve'))!;
  await vi.waitFor(() => expect(approve()?.disabled).toBe(true));
  choose(2, 1);
  choose(3, 1);
  expect(document.body.textContent).toContain('A note');
  expect(approve().disabled).toBe(false);
  approve().click();
  await vi.waitFor(() =>
    expect(mutate).toHaveBeenCalledWith('/api/link-review/31/decision', 'PATCH', {
      action: 'approve',
      notes: '',
      scope: [41, 82],
      revision: 'current',
    }),
  );
});
