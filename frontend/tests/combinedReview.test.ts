// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { request, mutate } from '../src/lib/http';
import AIReview from '../src/pages/AIReview.svelte';

vi.mock('../src/lib/http', () => ({ request: vi.fn(), mutate: vi.fn() }));
let view: ReturnType<typeof mount>;
const endpoint = '/api/review/ai-batch';
const audits = ['relationships', ...Array(3).fill('paronyms'), ...Array(5).fill('families')].map(
  (category, i) => ({
    name: 'm1_astra_' + category + '_0' + (i + 1),
    model: 'astra',
    category,
    count: 3,
  }),
);
const rows = Array.from({ length: 27 }, (_, i) => {
  const audit = audits[Math.floor(i / 3)];
  return {
    audit: audit.name,
    category: audit.category,
    id: i,
    key: audit.name + ':' + i,
    model: audit.model,
    label: 'предложение ' + i,
    reason: 'Independent opinion',
    confidence: 'high',
    action: i === 1 ? 'abstain' : i === 26 ? 'reject' : 'approve',
    eligible: i !== 1,
    issue: i === 1 ? 'Model abstained' : i === 2 ? 'Stale evidence' : '',
    proposal: { kind: 'related', verified: true, reason: 'Proposed link' },
  };
});
function button(label: string) {
  const el = Array.from(document.querySelectorAll('button')).find(
    (b) => b.textContent?.trim() === label,
  );
  if (!el) throw Error('No button ' + label);
  return el;
}
function click(el: HTMLElement | string) {
  (typeof el === 'string' ? button(el) : el).click();
  flushSync();
}
function input(label: string, value: string) {
  const el = document.querySelector<HTMLInputElement>('input[aria-label="' + label + '"]')!;
  el.value = value;
  el.dispatchEvent(new Event('input', { bubbles: true }));
  flushSync();
}
function checkbox(i: number) {
  return document.querySelector<HTMLInputElement>('input[aria-label="Select ' + rows[i].key + '"]');
}
afterEach(async () => {
  await unmount(view);
  vi.resetAllMocks();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
async function start() {
  vi.mocked(request)
    .mockResolvedValueOnce({ batch: null })
    .mockResolvedValueOnce([...audits, { ...audits[0], name: 'other' }]);
  view = mount(AIReview, { target: document.body });
  flushSync();
  const tools = document.querySelector('details')!;
  expect(tools.open).toBe(false);
  tools.querySelector('summary')!.click();
  expect(tools.open).toBe(true);
  click('Combine audits');
  await vi.waitFor(() => expect(button('Run preflight').disabled).toBe(true));
  await vi.waitFor(() => expect(button('Select m1_astra (9)').disabled).toBe(false));
  click('Select m1_astra (9)');
  expect(document.body.textContent).toContain('9 audits · 27 decisions');
  click('Run preflight');
}
it('requires a separately rehearsed selection across pages and exact confirmation', async () => {
  vi.mocked(mutate)
    .mockResolvedValueOnce({ rows, ticket: 'all' })
    .mockResolvedValueOnce({ rows: [rows[0], rows[26]], ticket: 'subset' })
    .mockResolvedValueOnce({
      applied: [rows[0].key, rows[26].key],
      remaining: { families: 30 },
      backup: 'snapshot.db',
    });
  await start();
  await vi.waitFor(() => expect(checkbox(0)).toBeTruthy());
  expect(mutate).toHaveBeenCalledWith(endpoint + '/preview', 'POST', {
    names: audits.map((a) => a.name),
  });
  expect(button('Review selection (0)').disabled).toBe(true);
  expect(checkbox(1)).toBeNull();
  expect(checkbox(2)).toBeNull();
  expect(document.body.textContent).toContain('Proposed link');
  expect(document.body.textContent).toContain('Independent opinion');
  click(checkbox(0)!);
  click('Next →');
  click(checkbox(26)!);
  click('Abstentions (1)');
  expect(document.querySelectorAll('article')).toHaveLength(1);
  click('Reset filters');
  expect(checkbox(0)?.checked).toBe(true);
  click('Review selection (2)');
  await vi.waitFor(() => expect(button('Back up and apply').disabled).toBe(true));
  expect(mutate).toHaveBeenLastCalledWith(endpoint + '/preview', 'POST', {
    ticket: 'all',
    keys: [rows[0].key, rows[26].key],
  });
  input('Confirm reviewed decisions', 'APPLY 1');
  expect(button('Back up and apply').disabled).toBe(true);
  input('Confirm reviewed decisions', 'APPLY 2');
  expect(mutate).toHaveBeenCalledTimes(2);
  click('Back up and apply');
  await vi.waitFor(() => expect(document.body.textContent).toContain('families · 30'));
  expect(mutate).toHaveBeenLastCalledWith(endpoint + '/apply', 'POST', {
    ticket: 'subset',
    confirmation: 'APPLY 2',
  });
  expect(document.body.textContent).toContain('25 outside selection');
});
it('exports every decision, omitting the signed ticket and making no extra request', async () => {
  vi.mocked(mutate).mockResolvedValueOnce({ rows, ticket: 'private-ticket' });
  await start();
  await vi.waitFor(() => expect(checkbox(0)).toBeTruthy());
  const createObjectURL = vi.fn().mockReturnValue('blob:report');
  vi.stubGlobal('URL', { createObjectURL, revokeObjectURL: vi.fn() });
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  click('Rejections (1)');
  click('Download review JSON');
  const reader = new FileReader();
  const content = await new Promise<string>((resolve) => {
    reader.onload = () => resolve(String(reader.result));
    reader.readAsText(createObjectURL.mock.calls[0][0]);
  });
  expect(JSON.parse(content).decisions).toEqual(rows);
  expect(content).not.toContain('private-ticket');
  expect(mutate).toHaveBeenCalledTimes(1);
});
it('keeps a single family audit behind the same preflight after an error', async () => {
  vi.mocked(request)
    .mockResolvedValueOnce({ batch: null })
    .mockResolvedValueOnce(audits[8])
    .mockResolvedValueOnce(audits);
  vi.mocked(mutate).mockRejectedValueOnce(Error('Audit changed'));
  view = mount(AIReview, { target: document.body });
  flushSync();
  input('Audit name', audits[8].name);
  click('Load audit');
  await vi.waitFor(() => expect(button('Run preflight').disabled).toBe(false));
  click('Run preflight');
  await vi.waitFor(() => expect(document.body.textContent).toContain('Audit changed'));
  expect(mutate).toHaveBeenCalledWith(endpoint + '/preview', 'POST', { names: [audits[8].name] });
  expect(document.body.textContent).not.toContain('Back up and apply');
});

it('requires a source page and typed spelling before offering to save', async () => {
  vi.mocked(request).mockResolvedValueOnce({ batch: null });
  vi.mocked(mutate).mockResolvedValueOnce({
    items: [
      {
        kind: 'rename',
        id: 77,
        old: 'учёбник',
        new: 'учебник',
        ticket: 'proof',
        pages: [{ id: 91, title: 'Book', pdf: 12, surface: 'учебник', excerpt: 'Мой учебник.' }],
      },
    ],
  });
  view = mount(AIReview, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(button('Source corrections').disabled).toBe(false));
  click('Source corrections');
  await vi.waitFor(() => expect(button('Inspect correction')).toBeTruthy());
  const createObjectURL = vi.fn().mockReturnValue('blob:evidence');
  vi.stubGlobal('URL', { createObjectURL, revokeObjectURL: vi.fn() });
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  click('Download source checks');
  const reader = new FileReader();
  const text = await new Promise<string>((resolve) => {
    reader.onload = () => resolve(String(reader.result));
    reader.readAsText(createObjectURL.mock.calls[0][0]);
  });
  expect(text).toContain('Мой учебник.');
  expect(text).not.toContain('proof');
  click('Inspect correction');
  const save = button('Back up and save correction');
  input('Confirm correction', 'учебник');
  expect(save.disabled).toBe(true);
  click(document.querySelector<HTMLInputElement>('input[type=radio]')!);
  expect(save.disabled).toBe(false);
  input('Confirm correction', 'учёбник');
  expect(save.disabled).toBe(true);
  click('Cancel');
  expect(mutate).toHaveBeenCalledTimes(1);
  expect(mutate).toHaveBeenCalledWith(endpoint + '/corrections', 'POST', {});
});

it('loading a shortlist replaces the selection locally and skips changed or blocked rows', async () => {
  const stamped = rows.map((row) => ({ ...row, vote_hash: 'a'.repeat(64) }));
  vi.mocked(mutate).mockResolvedValueOnce({ rows: stamped, ticket: 'preview' });
  await start();
  await vi.waitFor(() => expect(checkbox(0)).toBeTruthy());
  click(checkbox(3)!);
  const picker = document.querySelector<HTMLInputElement>('input[type=file]')!;
  Object.defineProperty(picker, 'files', {
    value: [
      {
        size: 512,
        text: async () =>
          JSON.stringify({
            format: 'ruslex-approvals-v1',
            approvals: [0, 1, 2, 3].map((i) => ({
              key: rows[i].key,
              vote_hash: (i === 3 ? 'b' : 'a').repeat(64),
            })),
          }),
      },
    ],
  });
  picker.dispatchEvent(new Event('change', { bubbles: true }));
  await vi.waitFor(() => expect(document.body.textContent).toContain('3 unavailable'));
  expect(button('Download standalone approvals (1)')).toBeTruthy();
  expect(checkbox(0)?.checked).toBe(true);
  expect(checkbox(3)).toBeNull();
  expect(mutate).toHaveBeenCalledTimes(1);
});
