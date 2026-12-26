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
function start() {
  view = mount(BacklogReview, { target: document.body });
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
  start();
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
});

it('prepares from saved data only and blocks retries on a stale preview', async () => {
  vi.mocked(request).mockResolvedValueOnce({ batch: null });
  vi.mocked(mutate)
    .mockResolvedValueOnce({ batch })
    .mockRejectedValueOnce(new Error('Evidence changed'));
  start();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Check saved AI results'));
  click('Prepare from saved results');
  expect(mutate).toHaveBeenCalledWith(endpoint, 'POST', { action: 'preview' });
  await vi.waitFor(() => expect(document.body.textContent).toContain('3 of 8'));
  click('Apply 3 decisions');
  click('Confirm and save 3');
  await vi.waitFor(() => expect(document.body.textContent).toContain('Evidence changed'));
  click('Apply 3 decisions');
  expect(document.body.textContent).not.toContain('Confirm and save');
  expect(mutate).toHaveBeenCalledTimes(2);
});
