// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import RelationList from '../src/components/RelationList.svelte';
import { mutate, request } from '../src/lib/http';
import { user, setEditMode } from '../src/lib/session';
import type { Entry, User } from '../src/lib/types';

vi.mock('../src/lib/http', () => ({ request: vi.fn(), mutate: vi.fn() }));
const original = 'Impressive appearance versus achieving results.';
const entry = {
  id: 2,
  senses: [{ id: 20, meaning: 'effective', active: 1 }],
  relations: [
    {
      id: 40,
      source_lexeme_id: 1,
      target_lexeme_id: 2,
      relation_type: 'paronym',
      source_sense_id: 10,
      target_sense_id: 20,
      direction: 'incoming',
      other_id: 1,
      other_lemma: 'эффектный',
      other_pos: 'ADJF',
      other_sense_meaning: 'impressive',
      explanation: original,
      ai_explanation: original,
      notes: 'Private note',
    },
  ],
} as Entry;
let component: ReturnType<typeof mount>;
const mountList = (value = entry) => {
  component = mount(RelationList, {
    target: document.body,
    props: {
      entry: value,
      scope: 20,
      refresh: vi.fn(async () => true),
      onSaved: vi.fn(),
      onSaveStart: vi.fn(),
    },
  });
  flushSync();
};
beforeEach(() => {
  document.body.innerHTML = '';
  user.set(null);
  setEditMode(false);
  vi.mocked(request).mockReset();
  vi.mocked(mutate).mockReset();
  vi.mocked(request).mockResolvedValue({ senses: [{ id: 10, meaning: 'impressive' }] });
});
afterEach(async () => {
  if (component) await unmount(component);
  user.set(null);
  setEditMode(false);
});

it('shows the saved contrast and AI label while private notes stay in edit mode', () => {
  mountList();
  expect(document.body.textContent).toContain(`Difference in usage: ${original}`);
  expect(document.body.textContent).toContain('AI suggestion');
  expect(document.body.textContent).not.toContain('Private note');
  expect([...document.querySelectorAll('button')].some((b) => b.textContent === 'Edit')).toBe(
    false,
  );
});

it('lets an editor edit from the incoming side without changing the original AI explanation', async () => {
  user.set({ authenticated: true, can_edit: true } as User);
  setEditMode(true);
  mountList();
  [...document.querySelectorAll('button')].find((b) => b.textContent === 'Edit')!.click();
  await vi.waitFor(() => expect(document.querySelector('textarea')).not.toBeNull());
  await vi.waitFor(() => expect(vi.mocked(request)).toHaveBeenCalled());
  const field = [...document.querySelectorAll('label')]
    .find((l) => l.textContent?.includes('Difference in usage'))!
    .querySelector('textarea')!;
  expect(field.value).toBe(original);
  field.value = 'My clearer explanation';
  field.dispatchEvent(new Event('input', { bubbles: true }));
  document
    .querySelector('form')!
    .dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  await vi.waitFor(() =>
    expect(mutate).toHaveBeenCalledWith(
      '/api/lexemes/2/relations/40',
      'PUT',
      expect.objectContaining({
        explanation: 'My clearer explanation',
        source_sense_id: 20,
        target_sense_id: 10,
      }),
    ),
  );
  expect(vi.mocked(mutate).mock.calls[0][2]).not.toHaveProperty('ai_explanation');
});

it('keeps the AI original available after editing or clearing the contrast', () => {
  mountList({ ...entry, relations: [{ ...entry.relations[0], explanation: '' }] });
  expect(document.body.textContent).toContain('Original AI explanation');
  expect(document.querySelector('details')?.textContent).toContain(original);
  expect(document.body.textContent).not.toContain('AI suggestion');
});
