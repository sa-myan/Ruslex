// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { request, mutate } from '../src/lib/http';
import BacklogReview from '../src/pages/BacklogReview.svelte';

vi.mock('../src/lib/http', () => ({ request: vi.fn(), mutate: vi.fn() }));
const endpoint = '/api/review/backlog';
const change = {
  key: 'families:1',
  category: 'families',
  label: 'письмо',
  family: 'писать',
  kind: 'Consolidate identical placements',
  count: 2,
  words: [{ id: 1, lemma: 'письмо' }],
  reason: 'Same placement',
  effect: '',
};
const batch = {
  id: 'e330cbb1cf3268930cce4246',
  status: 'review',
  count: 3,
  total: 8,
  model: 'fixture/astra',
  updated: 1700000000,
  ticket: 'signed',
  changes: [
    change,
    {
      ...change,
      key: 'families:2',
      kind: 'Reject proposal',
      count: 1,
      label: 'город',
      family: 'другой',
    },
  ],
};
let view: ReturnType<typeof mount>;
function click(label: string) {
  const button = [...document.querySelectorAll('button')].find(
    (b) => b.textContent?.trim() === label,
  );
  expect(button).toBeTruthy();
  button!.click();
  flushSync();
}
function start(props = {}) {
  view = mount(BacklogReview, { target: document.body, props });
  flushSync();
}
afterEach(async () => {
  await unmount(view);
  vi.resetAllMocks();
});

it('opens the CLI batch, filters the preview and saves the exact count only on confirmation', async () => {
  vi.mocked(request).mockResolvedValueOnce({ batch });
  vi.mocked(mutate).mockResolvedValueOnce({
    batch: { ...batch, status: 'complete', backup: 'before.db', applied: 3 },
  });
  const refresh = vi.fn();
  start({ refresh });
  await vi.waitFor(() => expect(document.body.textContent).toContain('3 of 8'));
  expect(request).toHaveBeenCalledWith(endpoint);
  click('Inspect decisions');
  expect(document.body.textContent).toContain('город');
  const input = document.querySelector<HTMLInputElement>('input[type=search]')!;
  input.value = 'ПИСЬМО';
  input.dispatchEvent(new Event('input', { bubbles: true }));
  flushSync();
  expect(document.body.textContent).not.toContain('город');
  expect(document.querySelector('a')?.href).toContain('/word/1');
  click('Apply 3 decisions');
  click('Cancel');
  expect(mutate).not.toHaveBeenCalled();
  click('Apply 3 decisions');
  click('Confirm and save 3');
  expect(mutate).toHaveBeenCalledWith(endpoint, 'POST', {
    action: 'apply',
    ticket: 'signed',
    count: 3,
  });
  await vi.waitFor(() => expect(document.body.textContent).toContain('before.db'));
  expect(document.body.textContent).not.toContain('Apply 3 decisions');
  expect(mutate).toHaveBeenCalledTimes(1);
  expect(refresh).toHaveBeenCalledTimes(1);
});

it('shows current manual counts separately from the saved receipt and opens a queue', async () => {
  const open = vi.fn();
  vi.mocked(request).mockResolvedValueOnce({
    batch: { ...batch, status: 'complete', backup: 'before.db', applied: 3 },
  });
  start({
    open,
    queues: [
      { id: 'families', label: 'Word families', pending: 1, deferred: 1 },
      { id: 'paronyms', label: 'Paronyms', pending: 1, deferred: 0 },
      { id: 'lexemes', label: 'Vocabulary', pending: 60, deferred: 0 },
    ],
  });
  await vi.waitFor(() => expect(document.body.textContent).toContain('3 decisions saved'));
  expect(document.body.textContent).toContain('3 pending or deferred');
  expect(document.body.textContent).not.toContain('Vocabulary');
  expect(document.querySelector('details')?.open).toBe(false);
  document.querySelector('button')!.click();
  expect(open).toHaveBeenCalledWith('families');
  expect(mutate).not.toHaveBeenCalled();
});

it('only reads existing batches and blocks retries after a stale save', async () => {
  vi.mocked(request).mockResolvedValueOnce({ batch: null }).mockResolvedValueOnce({ batch });
  vi.mocked(mutate).mockRejectedValueOnce(new Error('Evidence changed'));
  start();
  await vi.waitFor(() => expect(document.body.textContent).toContain('No batch prepared'));
  expect(document.querySelectorAll('button')).toHaveLength(1);
  click('Reload');
  await vi.waitFor(() => expect(document.body.textContent).toContain('3 of 8'));
  expect(mutate).not.toHaveBeenCalled();
  click('Apply 3 decisions');
  click('Confirm and save 3');
  await vi.waitFor(() => expect(document.body.textContent).toContain('Evidence changed'));
  expect(document.body.textContent).not.toContain('Apply 3 decisions');
  expect(mutate).toHaveBeenCalledTimes(1);
});

it.each(['running', 'failed'])('cannot apply a %s batch', async (status) => {
  vi.mocked(request).mockResolvedValueOnce({ batch: { id: batch.id, status } });
  start();
  await vi.waitFor(() => expect(document.body.textContent).toContain('terminal'));
  expect(document.querySelectorAll('button')).toHaveLength(1);
  expect(mutate).not.toHaveBeenCalled();
});
