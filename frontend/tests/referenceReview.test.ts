// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { mount, unmount } from 'svelte';
import ReferenceReview from '../src/pages/ReferenceReview.svelte';
import { request, mutate } from '../src/lib/http';

vi.mock('../src/lib/http', () => ({ request: vi.fn(), mutate: vi.fn() }));

const item = {
  id: 41,
  lexeme_id: 10,
  lemma: 'деньги',
  pos: 'NOUN',
  surface: 'денег',
  meanings: [{ meaning: 'money' }],
  title: 'First',
  page_id: 29,
  printed_page: 7,
  pdf_page: 9,
  cursor: 40,
  alternatives: 2,
  reason: 'saved form',
  prior: ['Needs context'],
  status: 'pending',
  snapshot: 'revision',
  stale: false,
  passages: ['У меня нет де́нег.', 'У вас нет денег? <img src=invalid>'],
};
let component: ReturnType<typeof mount>;
function button(label: string) {
  return Array.from(document.querySelectorAll('button')).find((el) =>
    el.textContent?.includes(label),
  )!;
}
beforeEach(() => {
  sessionStorage.clear();
  document.body.innerHTML = '';
  vi.mocked(request).mockResolvedValue({ item, counts: { pending: 1 } });
  vi.mocked(mutate).mockResolvedValue({});
});
afterEach(async () => {
  await unmount(component);
  vi.resetAllMocks();
});
it('highlights verbatim Russian and submits just a selected witness index and revision', async () => {
  component = mount(ReferenceReview, { target: document.body });
  await vi.waitFor(() => expect(document.querySelector('mark')?.textContent).toBe('де́нег'));
  expect(document.querySelector('img')).toBeNull();
  expect(document.querySelector('a[href="/textbook-page/29"]')).toBeTruthy();
  expect(document.body.textContent).toContain('Needs context');
  document.querySelectorAll('input')[1].click();
  vi.mocked(request).mockResolvedValue({ item: null, counts: {} });
  button('Approve reference').click();
  await vi.waitFor(() =>
    expect(mutate).toHaveBeenCalledWith('/api/reference-review/41/decision', 'PATCH', {
      action: 'approve',
      passage: 1,
      snapshot: 'revision',
      status: 'pending',
    }),
  );
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('No pending book references remain'),
  );
});
it('browses alternatives and disables decisions for stale text', async () => {
  component = mount(ReferenceReview, { target: document.body });
  await vi.waitFor(() => expect(button('Next')).toBeTruthy());
  vi.mocked(request).mockResolvedValue({ item: { ...item, stale: true }, counts: { pending: 1 } });
  button('Next').click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Candidate 2 of 2'));
  expect(vi.mocked(request).mock.calls.at(-1)?.[0]).toContain('offset=1');
  expect(button('Approve reference').disabled).toBe(true);
  expect(button('Reject form').disabled).toBe(true);
  expect(mutate).not.toHaveBeenCalled();
});

it('shows the OCR reading and keeps the exact source available', async () => {
  vi.mocked(request).mockResolvedValue({
    item: {
      ...item,
      surface: 'фильмы',
      passages: ['Вот фúльмы.'],
      ocr_spellings: { фúльмы: 'фи́льмы' },
    },
    counts: { pending: 1 },
  });
  component = mount(ReferenceReview, { target: document.body });
  await vi.waitFor(() => expect(document.querySelector('mark')?.textContent).toBe('фи́льмы'));
  expect(document.querySelector('details p')?.textContent).toBe('Вот фúльмы.');
});
