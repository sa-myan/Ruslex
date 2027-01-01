// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import RelationshipReview from '../src/pages/RelationshipReview.svelte';
import FamilyReview from '../src/pages/FamilyReview.svelte';
import { request, mutate } from '../src/lib/http';
import { writeState } from '../src/lib/pageState';

vi.mock('../src/lib/http', () => ({ request: vi.fn(), mutate: vi.fn() }));
let view: ReturnType<typeof mount>;
const pair = { id: 47, source: 'слушать', target: 'слышать', kind: 'paronym', status: 'rejected' };
const other = { ...pair, id: 91, status: 'approved' };
const item = {
  id: 47,
  source_lemma: pair.source,
  target_lemma: pair.target,
  source_lexeme_id: 17,
  target_lexeme_id: 7031,
  source_meaning: 'to listen to',
  target_meaning: null,
  relation_type: 'paronym',
  review_status: 'rejected',
  reason: 'Check this meaning',
  book_title: 'Test book',
  notes: 'Saved note',
  source_pages: [],
};
const text = () => document.body.textContent;
const button = (label: string) =>
  [...document.querySelectorAll('button')].find((b) => b.textContent?.includes(label));
function click(label: string) {
  const b = button(label);
  expect(b).toBeTruthy();
  b!.click();
  flushSync();
}
function change(selector: string, value: string) {
  const field = document.querySelector<HTMLInputElement | HTMLSelectElement>(selector)!;
  field.value = value;
  field.dispatchEvent(new Event(field.tagName === 'INPUT' ? 'input' : 'change', { bubbles: true }));
  flushSync();
}
afterEach(async () => {
  await unmount(view);
  sessionStorage.clear();
  vi.resetAllMocks();
});

it('finds a specific rejected relationship and reopens it for deferral after undo', async () => {
  vi.mocked(request)
    .mockResolvedValueOnce({ installed: true, total: 0, item: null })
    .mockResolvedValueOnce([
      pair,
      other,
      { ...other, id: 36, source: 'работать', target: 'работа' },
    ])
    .mockResolvedValueOnce({ item })
    .mockResolvedValueOnce({
      installed: true,
      total: 1,
      item: { ...item, review_status: 'pending' },
    });
  vi.mocked(mutate).mockResolvedValueOnce({ id: 47, status: 'pending' });
  view = mount(RelationshipReview, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(text()).toContain('No proposals'));
  change('select', 'done');
  await vi.waitFor(() => expect(text()).toContain('#91'));
  expect(text()).not.toContain('Saved note');
  expect(button('Undo decision')).toBeUndefined();
  expect(button('Next')).toBeUndefined();
  change('input[type=search]', 'СЛЫ́ШАТЬ');
  expect(text()).not.toContain('работа');
  expect(text()).toContain('#47');
  change('[aria-label="Decision status"]', 'rejected');
  expect(text()).not.toContain('#91');
  expect(request).toHaveBeenCalledTimes(2);
  click('#47');
  await vi.waitFor(() => expect(text()).toContain('to listen to'));
  expect(text()).toContain('Saved note');
  expect(request).toHaveBeenLastCalledWith(
    '/api/relationship-review/history/47',
    expect.anything(),
  );
  expect(mutate).not.toHaveBeenCalled();
  click('Undo decision');
  await vi.waitFor(() => expect(button('Defer')).toBeTruthy());
  expect(mutate).toHaveBeenCalledWith('/api/relationship-review/47/decision', 'PATCH', {
    action: 'undo',
    expected_status: 'rejected',
  });
  expect(request).toHaveBeenLastCalledWith(
    '/api/relationship-review/next?queue=all&after=46',
    expect.anything(),
  );
  expect(text()).toContain('Decision undone.');
});

it('ignores late detail responses, closes on a second tap and never shows a different decision', async () => {
  writeState('rel-queue:true', 'done');
  let resolve!: (data: unknown) => void;
  vi.mocked(request)
    .mockResolvedValueOnce([pair, other])
    .mockImplementationOnce(
      () =>
        new Promise((r) => {
          resolve = r;
        }),
    )
    .mockResolvedValueOnce({
      item: { ...item, id: 91, review_status: 'approved', notes: 'Second note' },
    })
    .mockResolvedValueOnce({ item });
  view = mount(RelationshipReview, { target: document.body, props: { paronyms: true } });
  flushSync();
  await vi.waitFor(() => expect(button('#47')).toBeTruthy());
  expect(request).toHaveBeenCalledWith('/api/paronym-review/history', expect.anything());
  click('#47');
  click('#91');
  await vi.waitFor(() => expect(text()).toContain('Second note'));
  resolve({ item });
  await Promise.resolve();
  flushSync();
  expect(text()).not.toContain('Saved note');
  click('#91');
  expect(button('Undo decision')).toBeUndefined();
  click('#91');
  await vi.waitFor(() => expect(text()).toContain('decision changed'));
  expect(button('Undo decision')).toBeUndefined();
  expect(mutate).not.toHaveBeenCalled();
});

it('searches all family decisions beyond the first screen and loads one assignment', async () => {
  writeState('family-queue', 'done');
  vi.mocked(request)
    .mockResolvedValueOnce([
      ...Array.from({ length: 50 }, (_, i) => ({
        id: i + 1,
        source: 'пример',
        status: 'approved',
      })),
      { id: 100, status: 'auto_applied', source: 'ёлка' },
    ])
    .mockResolvedValueOnce({
      item: {
        id: 100,
        lemma: 'ёлка',
        lexeme_id: 55,
        status: 'auto_applied',
        proposal: { label: 'ель' },
        source: { word: { senses: [] } },
        source_pages: [],
        reason: 'Check branch',
      },
    });
  view = mount(FamilyReview, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(button('Show more')).toBeTruthy());
  expect(button('ёлка')).toBeUndefined();
  change('input[type=search]', 'елка');
  expect(text()).toContain('Automatic');
  click('ёлка');
  await vi.waitFor(() => expect(text()).toContain('Check branch'));
  expect(request).toHaveBeenLastCalledWith('/api/family-review/history/100', expect.anything());
  expect(button('Undo decision')).toBeTruthy();
});
