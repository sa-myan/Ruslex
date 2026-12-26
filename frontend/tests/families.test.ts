// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import Families from '../src/pages/Families.svelte';
import FamilyReview from '../src/pages/FamilyReview.svelte';
import FamilyPanel from '../src/components/FamilyPanel.svelte';
import { request, mutate } from '../src/lib/http';
import { user, setEditMode } from '../src/lib/session';
import type { Entry, FamilyDetail, User } from '../src/lib/types';
vi.mock('../src/lib/http', () => ({ request: vi.fn(), mutate: vi.fn() }));
const family: FamilyDetail = {
  id: 7,
  family_key: 'писать',
  label: 'писать',
  description: 'Writing family',
  revision: 'family-revision',
  members: [
    {
      id: 10,
      family_id: 7,
      lexeme_id: 1,
      lemma: 'записать',
      pos: 'VERB',
      aspect: 'perfective',
      branch: 'записать',
      prefix: 'за-',
      usage_note: 'Record or write down',
      origin: 'ai',
      model: 'fixture',
      reviewed: 0,
      revision: 'member-revision',
      senses: [{ id: 1, meaning: 'record' }],
    },
    {
      id: 11,
      family_id: 7,
      lexeme_id: 2,
      lemma: 'запись',
      pos: 'NOUN',
      aspect: null,
      branch: 'записать',
      prefix: 'за-',
      usage_note: 'A recording',
      origin: 'manual',
      model: '',
      reviewed: 1,
      revision: 'other-revision',
      senses: [{ id: 2, meaning: 'recording' }],
    },
  ],
  relations: [
    {
      id: 20,
      source_lexeme_id: 1,
      target_lexeme_id: 2,
      relation_type: 'derivation',
      source_lemma: 'записать',
      target_lemma: 'запись',
      origin: 'ai',
    },
  ],
};
let component: ReturnType<typeof mount>;
beforeEach(() => {
  document.body.innerHTML = '';
  sessionStorage.clear();
  history.replaceState({}, '', '/families');
  user.set(null);
  setEditMode(false);
  vi.mocked(request).mockReset();
  vi.mocked(mutate).mockReset();
  vi.mocked(request).mockResolvedValue(structuredClone(family));
});
afterEach(async () => {
  if (component) await unmount(component);
  user.set(null);
  setEditMode(false);
});
const editor = () => {
  user.set({ authenticated: true, can_edit: true, can_review: true } as User);
  setEditMode(true);
};
const button = (label: string) =>
  [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === label)!;
const field = (label: string) =>
  [...document.querySelectorAll('label')]
    .find((l) => l.textContent?.includes(label))!
    .querySelector('input,textarea,select') as HTMLInputElement;

it('shows prefix branches with verbs and nouns and switches to part-of-speech groups', async () => {
  component = mount(Families, { target: document.body, props: { familyId: 7 } });
  flushSync();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Record or write down'));
  expect([...document.querySelectorAll('h3')].some((h) => h.textContent === 'записать')).toBe(true);
  expect(document.querySelector('a[href="/word/2"]')?.textContent).toContain('запись');
  expect(document.body.textContent).toContain('AI suggestion');
  expect(document.body.textContent).toContain('derivation');
  expect(button('Edit family')).toBeUndefined();
  button('Parts of speech').click();
  flushSync();
  expect([...document.querySelectorAll('h3')].map((h) => h.textContent)).toEqual(
    expect.arrayContaining(['Verbs', 'Nouns']),
  );
});

it('edits a membership with its revision and keeps the word identity', async () => {
  editor();
  component = mount(Families, { target: document.body, props: { familyId: 7 } });
  flushSync();
  await vi.waitFor(() => expect(button('Add word')).toBeDefined());
  button('Edit membership').click();
  flushSync();
  expect(field('Prefix branch').value).toBe('записать');
  const note = field('Meaning and usage');
  note.value = 'My usage clarification';
  note.dispatchEvent(new Event('input', { bubbles: true }));
  document
    .querySelector('form')!
    .dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  await vi.waitFor(() =>
    expect(mutate).toHaveBeenCalledWith(
      '/api/families/7/members/10',
      'PUT',
      expect.objectContaining({
        lexeme_id: 1,
        revision: 'member-revision',
        usage_note: 'My usage clarification',
      }),
    ),
  );
});

it('keeps a failed edit visible with its draft intact', async () => {
  editor();
  vi.mocked(mutate).mockRejectedValue(new Error('Membership changed; reload before saving'));
  component = mount(Families, { target: document.body, props: { familyId: 7 } });
  flushSync();
  await vi.waitFor(() => expect(button('Edit membership')).toBeDefined());
  button('Edit membership').click();
  flushSync();
  const note = field('Meaning and usage');
  note.value = 'Keep this draft';
  note.dispatchEvent(new Event('input', { bubbles: true }));
  document
    .querySelector('form')!
    .dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  await vi.waitFor(() => expect(document.body.textContent).toContain('Membership changed'));
  expect(field('Meaning and usage').value).toBe('Keep this draft');
});

it('word pages link to families and show prefix usage', () => {
  component = mount(FamilyPanel, {
    target: document.body,
    props: {
      entry: {
        id: 1,
        entry_type: 'word',
        families: [
          {
            id: 10,
            family_id: 7,
            label: 'писать',
            branch: 'записать',
            prefix: 'за-',
            usage_note: 'Record or write down',
            origin: 'ai',
            reviewed: 0,
          },
        ],
      } as Entry,
    },
  });
  flushSync();
  expect(document.querySelector('a[href="/families/7"]')?.textContent).toBe('писать');
  expect(document.body.textContent).toContain('Record or write down');
});

it('highlights evidence and lets editors correct a suggestion before approval', async () => {
  editor();
  const proposal = {
    family_key: 'писать',
    label: 'писать',
    description: 'Writing family',
    branch: 'записать',
    prefix: 'за-',
    usage_note: 'Record',
    parent_id: null,
    reason: 'Shared modern root',
    confidence: 'medium',
  };
  vi.mocked(request)
    .mockResolvedValueOnce({
      total: 1,
      counts: { pending: 1 },
      item: {
        id: 40,
        lexeme_id: 1,
        lemma: 'записать',
        pos: 'VERB',
        status: 'pending',
        model: 'fixture',
        stale: false,
        reason: 'Check the branch',
        proposal,
        source: { word: { senses: [{ id: 1, meaning: 'record' }] }, candidates: [] },
        source_pages: [
          {
            page_id: 5,
            title: 'Fixture book',
            pdf_page: 1,
            surface: 'записал',
            context: 'Он записал рассказ.',
          },
        ],
      },
    })
    .mockResolvedValue({ total: 0, counts: {}, item: null });
  component = mount(FamilyReview, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(document.querySelector('mark')?.textContent).toBe('записал'));
  expect(document.querySelector('a[href*="/textbook-page/5"]')?.getAttribute('href')).toContain(
    'surface=',
  );
  const note = field('Meaning and usage');
  const approve = [...document.querySelectorAll('button')].find((b) => b.textContent?.includes('Approve'))!;
  setEditMode(false);
  flushSync();
  expect(approve.disabled).toBe(false);
  expect(note.matches(':disabled')).toBe(true);
  setEditMode(true);
  flushSync();
  note.value = 'Corrected usage';
  note.dispatchEvent(new Event('input', { bubbles: true }));
  setEditMode(false);
  flushSync();
  expect(approve.disabled).toBe(true);
  setEditMode(true);
  flushSync();
  approve.click();
  await vi.waitFor(() =>
    expect(mutate).toHaveBeenCalledWith('/api/family-review/40/decision', 'PATCH', {
      action: 'approve',
      proposal: { ...proposal, usage_note: 'Corrected usage' },
    }),
  );
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('No family suggestions remain'),
  );
});

it('offers retry when the family catalogue cannot load', async () => {
  vi.mocked(request)
    .mockRejectedValueOnce(new Error('Connection failed'))
    .mockResolvedValue({ items: [], page: 1, pages: 1, total: 0 });
  component = mount(Families, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Connection failed'));
  button('Retry').click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('No matching word families'));
});

it('filters singleton families by default and can include them before paginating', async () => {
  history.replaceState({}, '', '/families?page=2');
  vi.mocked(request).mockResolvedValue({ items: [], page: 1, pages: 1, total: 0 });
  component = mount(Families, { target: document.body });
  flushSync();
  await vi.waitFor(() =>
    expect(request).toHaveBeenLastCalledWith(
      '/api/families?q=&page=2&singletons=0',
      expect.anything(),
    ),
  );
  field('Show one-member families').click();
  await vi.waitFor(() =>
    expect(request).toHaveBeenLastCalledWith(
      '/api/families?q=&page=1&singletons=1',
      expect.anything(),
    ),
  );
});
