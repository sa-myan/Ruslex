// @vitest-environment jsdom
import { expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import SenseComparison from '../src/pages/SenseComparison.svelte';
import { request } from '../src/lib/http';

vi.mock('../src/lib/http', () => ({ request: vi.fn() }));

it('compares saved suggestions with a learner view without offering to apply them', async () => {
  const before = ['Russian–Chinese', 'Russo-Chinese'].map((meaning, i) => ({
    id: -1 - i,
    meaning,
    patterns: [],
    readings: [],
  }));
  vi.mocked(request).mockResolvedValue({
    available: true,
    mode: 'pilot',
    total: 1,
    matches: 1,
    held: 1,
    ready: 0,
    revision: '123456789abc',
    model: 'astra',
    calls: 0,
    reused: 1,
    rows: [
      {
        id: 643,
        lemma: 'русско-китайский',
        before,
        saved_model: 'astra',
        action: 'group',
        hold: 'Pending recovery',
        links: 0,
        examples: 0,
        groups: [
          {
            ids: [-1, -2],
            meaning: 'Russian and Chinese',
            alternatives: [],
            usage: ['Russian into Chinese in this dictionary.'],
          },
        ],
      },
    ],
  });
  const view = mount(SenseComparison, { target: document.body });
  try {
    flushSync();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Saved suggestion'));
    const text = document.body.textContent;
    for (const part of ['Russo-Chinese', 'Russian into Chinese', 'From #1, #2', 'Pending recovery'])
      expect(text).toContain(part);
    expect(document.querySelectorAll('button')).toHaveLength(1);
    const select = document.querySelector('select')!;
    select.value = 'held';
    select.dispatchEvent(new Event('change', { bubbles: true }));
    expect(vi.mocked(request).mock.calls.at(-1)?.[0]).toContain('filter=held');
  } finally {
    await unmount(view);
  }
});
