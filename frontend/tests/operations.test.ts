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
