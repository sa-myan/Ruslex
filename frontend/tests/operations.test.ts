// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import Operations from '../src/pages/Operations.svelte';
import { request } from '../src/lib/http';

vi.mock('../src/lib/http', () => ({ request: vi.fn() }));
let component: ReturnType<typeof mount>;
const run = {
  id: '03',
  task: 'Word-family / prefix audit',
  workspace: 'audit',
  model: 'openai/primary',
  requested_model: 'openai/primary',
  active_model: 'antigravity/fallback',
  state: 'running',
  stage: 'word-families',
  completed: 760,
  total: 2904,
  updated_at: 1760000000,
  retry_at: null,
  events: [],
  next: null,
};

beforeEach(() => {
  document.body.innerHTML = '';
  vi.mocked(request).mockReset();
});
afterEach(async () => {
  if (component) await unmount(component);
});

it('keeps latest jobs visible after a failed refresh and groups earlier runs', async () => {
  vi.mocked(request).mockResolvedValueOnce({ runs: [run, { ...run, id: '01', state: 'failed' }] });
  component = mount(Operations, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(document.body.textContent).toContain('antigravity/fallback'));
  expect(document.body.textContent).toContain('Earlier runs (1)');
  expect(document.body.textContent).toContain('2,144 remaining');
  expect(document.body.textContent).toContain('Requested: openai/primary');
  vi.mocked(request).mockRejectedValueOnce(new Error('Connection lost'));
  document.querySelector('button')!.click();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('Showing the last successfully loaded status'),
  );
  expect(document.body.textContent).toContain('antigravity/fallback');
});

it('shows the disk warning and dated backup totals even without jobs', async () => {
  vi.mocked(request).mockResolvedValueOnce({
    runs: [],
    storage: {
      reserve: 512 * 2 ** 20,
      disk: { free: 0, total: 38 * 2 ** 30, inodes: 3000, low: true },
      backups: {
        enabled: false,
        free: 0,
        count: 60,
        size: 12 * 2 ** 30,
        eligible: 18,
        eligible_bytes: 3 * 2 ** 30,
        updated_at: 1760000000,
      },
    },
  });
  component = mount(Operations, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(document.body.textContent).toContain('0 B free of 38.0 GiB'));
  expect(document.body.textContent).toContain('Auto-rotation off');
  expect(document.body.textContent).toContain('18 eligible for cleanup · 3.0 GiB');
  expect(document.querySelector('[role="alert"]')?.textContent).toContain(
    './manage.sh storage plan',
  );
});
