// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { request, mutate } from '../src/lib/http';
import IntelligentReview from '../src/pages/IntelligentReview.svelte';
vi.mock('../src/lib/http', () => ({ request: vi.fn(), mutate: vi.fn() }));
let view: ReturnType<typeof mount>;
const url = '/api/intelligent-review';
const config = { model: 'fixture/astra', categories: ['relationships', 'families', 'paronyms'] };
const draft = {
  key: 'families:2',
  category: 'families',
  tier: 'ready',
  label: 'читать',
  selectable: true,
  operation: 'approve',
  previous: [],
  evidence: {},
  proposal: {},
};
const job = {
  id: 'aabb',
  updated: 1,
  created: 1,
  status: 'review',
  phase: 'plan',
  revision: 'abc',
  count: 1,
  remaining: 1,
  config,
  confirmation: 'APPLY 1',
  summary: { total: 2, reused: 1, ready: 1, uncertain: 1, human: 0, grouped: 0 },
  report: {
    rows: [
      draft,
      {
        ...draft,
        key: 'families:3',
        label: 'писать',
        tier: 'uncertain',
        selectable: false,
        operation: 'abstain',
        manual: ['approve', 'reject'],
      },
    ],
    selected: [draft.key],
    corrections: [],
  },
};
function button(label: string) {
  return [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === label)!;
}
async function open() {
  vi.mocked(request).mockImplementation(async (path) =>
    path === url ? { online: true, jobs: [job] } : job,
  );
  vi.mocked(mutate).mockResolvedValue(job);
  view = mount(IntelligentReview, { target: document.body });
  await vi.waitFor(() => expect(document.querySelectorAll('option').length).toBeGreaterThan(1));
  button('Run intelligent review').click();
  await vi.waitFor(() => expect(button('Back up and apply')).toBeTruthy());
}
afterEach(async () => {
  await unmount(view);
  vi.resetAllMocks();
});
it('starts offline and gates application on the exact staged revision and count', async () => {
  await open();
  expect(mutate).toHaveBeenCalledWith(
    url,
    'POST',
    expect.objectContaining({ escalate: false, action: 'start' }),
  );
  expect(button('Back up and apply').disabled).toBe(true);
  const input = document.querySelector<HTMLInputElement>('input[aria-label="Confirm review"]')!;
  for (const text of ['APPLY 2', 'APPLY 1']) {
    input.value = text;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    flushSync();
    expect(button('Back up and apply').disabled).toBe(text !== 'APPLY 1');
  }
  button('Back up and apply').click();
  expect(mutate).toHaveBeenLastCalledWith(url + '/aabb', 'POST', {
    action: 'approve',
    revision: 'abc',
    confirmation: 'APPLY 1',
  });
});
it('requires rehearsal after adding an editor decision across filters', async () => {
  await open();
  button('Uncertain').click();
  flushSync();
  const el = document.querySelector<HTMLSelectElement>('[aria-label="Decision for families:3"]')!;
  el.value = 'reject';
  el.dispatchEvent(new Event('change', { bubbles: true }));
  flushSync();
  expect(button('Back up and apply')).toBeUndefined();
  button('Rehearse selection').click();
  expect(mutate).toHaveBeenLastCalledWith(url + '/aabb', 'POST', {
    action: 'select',
    keys: [draft.key, 'families:3'],
    revision: 'abc',
    edits: { 'families:3': 'reject' },
  });
});
it('asks for an additional model opinion as a separate run only on request', async () => {
  await open();
  expect(mutate).toHaveBeenCalledTimes(1);
  button('Start paid review').click();
  expect(mutate).toHaveBeenLastCalledWith(
    url,
    'POST',
    expect.objectContaining({
      action: 'start',
      escalate: true,
      all_queues: false,
      model: config.model,
    }),
  );
});
