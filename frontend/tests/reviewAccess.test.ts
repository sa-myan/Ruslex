// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import App from '../src/App.svelte';
import { mutate, request } from '../src/lib/http';
import { navigate } from '../src/lib/navigation';
import { canReview, editMode, refreshUser, setEditMode, user } from '../src/lib/session';
import type { User } from '../src/lib/types';

vi.mock('../src/lib/http', () => ({ request: vi.fn(), mutate: vi.fn() }));
vi.mock('../src/lib/theme', async () => ({
  theme: (await import('svelte/store')).readable('light'),
  toggleTheme: vi.fn(),
}));

let component: ReturnType<typeof mount> | undefined;
const editor: User = {
  authenticated: true,
  username: 'editor',
  can_edit: true,
  can_review: true,
  can_query: false,
  csrf_token: '',
  is_staff: false,
  registration_open: false,
};
const reviewer = { ...editor, username: 'reviewer', can_edit: false };
const text = () => document.querySelector('main')?.textContent ?? '';
const button = (label: string) =>
  [...document.querySelectorAll('main button')].find((b) =>
    b.textContent?.trim().startsWith(label),
  );
const toggle = () => document.querySelector<HTMLInputElement>('aside input[type=checkbox]');
const link = (href: string) => document.querySelector('aside a[href="' + href + '"]');
const word = {
  id: 1,
  lemma: 'читать',
  pos: 'VERB',
  human_status: 'kept',
  entry_type: 'word',
  senses: [],
  sources: [],
  pronunciations: [],
  word_forms: [],
  relations: [],
  components: [],
  occurs_in: [],
  external_links: [],
  notes: '',
};

async function open(path: string, account: User) {
  vi.mocked(request).mockImplementation(async (url) => {
    if (url === '/api/auth/me') return account;
    if (url === '/api/review/backlog') return { batch: null };
    if (url === '/api/review/ai/fixture')
      return {
        name: 'fixture',
        revision: 'rev',
        category: 'ocr',
        model: 'test',
        rows: [
          {
            id: 1,
            eligible: true,
            action: 'admit',
            label: 'читаю',
            words: [],
            reason: 'clear',
            confidence: 'high',
          },
        ],
      };
    if (url === '/api/meta') return { parts_of_speech: [], aspects: [], animacy: [] };
    if (url === '/api/tags') return [];
    if (url === '/api/lexemes/1') return word;
    if (url.startsWith('/api/review/next?')) return { word, sources: [], total: 1 };
    if (url.startsWith('/api/content-review?')) return { item: null };
    if (url.startsWith('/api/family-review/next?')) return { item: null, total: 0, counts: {} };
    if (url.startsWith('/api/ocr-review/next?'))
      return {
        total: 1,
        item: {
          id: 10,
          status: 'needs_review',
          surface: 'читаю',
          analyses: [{ lemma: 'читать', pos: 'VERB' }],
          evidence: [],
        },
      };
    if (url === '/api/review/inbox')
      return {
        pending: 1,
        deferred: 0,
        categories: [
          { id: 'lexemes', label: 'Vocabulary', pending: 1, deferred: 0, available: true },
          ...(account.can_edit
            ? [{ id: 'ocr', label: 'OCR', pending: 1, deferred: 0, available: true }]
            : []),
        ],
      };
    throw new Error('Unexpected endpoint ' + url);
  });
  navigate(path);
  component = mount(App, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(document.querySelector('main h2')).toBeTruthy());
}
beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({
    matches: true,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  vi.stubGlobal('scrollTo', vi.fn());
  sessionStorage.clear();
  document.body.innerHTML = '';
  vi.clearAllMocks();
});
afterEach(async () => {
  if (component) await unmount(component);
  component = undefined;
  user.set(null);
  setEditMode(false);
  vi.unstubAllGlobals();
});

it('allows review decisions without a switch and denies editor deep links to reviewers', async () => {
  await open('/review-inbox', reviewer);
  expect(link('/content-review')).toBeTruthy();
  expect(toggle()).toBeNull();
  expect(link('/new')).toBeNull();
  expect(button('AI second pass')).toBeUndefined();
  button('Vocabulary')!.click();
  await vi.waitFor(() => expect(button('Approve')).toBeTruthy());
  const confirmation = vi.spyOn(window, 'confirm').mockReturnValue(false);
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'r' }));
  expect(confirmation).toHaveBeenCalled();
  expect(mutate).not.toHaveBeenCalled();
  confirmation.mockRestore();
  button('Approve')!.click();
  expect(mutate).toHaveBeenCalledWith('/api/lexemes/1', 'PATCH', { human_status: 'kept' });
  for (const path of ['/family-review', '/new']) {
    navigate(path);
    flushSync();
    expect(text()).toContain('Permission required');
    expect(button('Enable Edit mode')).toBeUndefined();
  }
});

it('ignores the old combined switch, protects /new and keeps review routes open', async () => {
  sessionStorage.setItem('work-mode', 'true');
  await open('/new', editor);
  expect(toggle()?.checked).toBe(false);
  expect(link('/new')).toBeNull();
  expect(link('/review-inbox')).toBeTruthy();
  expect(document.querySelector('main form')).toBeNull();
  button('Enable Edit mode')!.click();
  flushSync();
  expect(text()).toContain('Add a dictionary entry');
  expect(link('/new')).toBeTruthy();
  toggle()!.click();
  flushSync();
  expect(document.querySelector('main form')).toBeNull();
  navigate('/family-review');
  await vi.waitFor(() => expect(text()).toContain('No family suggestions'));
  expect(mutate).not.toHaveBeenCalled();
});

it('exposes review status independently of editing existing entries', async () => {
  await open('/word/1', editor);
  expect(button('followup')).toBeTruthy();
  expect(button('Edit entry')).toBeUndefined();
  expect(button('+ Add meaning')).toBeUndefined();
  toggle()!.click();
  flushSync();
  expect(button('Edit entry')).toBeTruthy();
  expect(button('+ Add meaning')).toBeTruthy();
  toggle()!.click();
  flushSync();
  expect(button('Edit entry')).toBeUndefined();
  expect(button('followup')).toBeTruthy();
});

it('keeps the OCR queue open but blocks admissions and shortcuts without edit mode', async () => {
  await open('/review-inbox', editor);
  expect(button('AI second pass')).toBeTruthy();
  button('OCR')!.click();
  await vi.waitFor(() => expect(button('Admit form')).toBeTruthy());
  const choice = document.querySelectorAll('main select')[1];
  choice.value = '0';
  choice.dispatchEvent(new Event('change', { bubbles: true }));
  flushSync();
  expect(button('Admit form')?.disabled).toBe(true);
  expect(button('Exclude OCR')?.disabled).toBe(false);
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'a' }));
  expect(mutate).not.toHaveBeenCalled();
  toggle()!.click();
  flushSync();
  expect(button('Admit form')?.disabled).toBe(false);
  expect(document.querySelectorAll('main select')[1]).toBe(choice);
});

it('does not expose review links or edit access to visitors', async () => {
  await open('/content-review', {
    ...reviewer,
    username: null,
    authenticated: false,
    can_review: false,
  });
  expect(text()).toContain('Sign in to continue');
  expect(toggle()).toBeNull();
  expect(link('/review-inbox')).toBeNull();
  expect(link('/content-review')).toBeNull();
});

it('restores editing only for the same editor and clears it on permission loss', async () => {
  vi.mocked(request).mockResolvedValue(editor);
  await refreshUser();
  setEditMode(true);
  await refreshUser();
  expect(get(editMode)).toBe(true);
  vi.mocked(request).mockResolvedValue({ ...editor, username: 'another' });
  await refreshUser();
  expect(get(editMode)).toBe(false);
  setEditMode(true);
  vi.mocked(request).mockResolvedValue({ ...reviewer, username: 'another' });
  await refreshUser();
  expect(get(editMode)).toBe(false);
  expect(get(canReview)).toBe(true);
  setEditMode(true);
  expect(get(editMode)).toBe(false);
});

it('returns from a saved batch to the current manual family queue without starting processing', async () => {
  await open('/review-inbox', editor);
  const original = vi.mocked(request).getMockImplementation()!;
  vi.mocked(request).mockImplementation(async (url) => {
    if (url === '/api/review/backlog')
      return {
        batch: {
          id: 'fixture',
          status: 'complete',
          count: 239,
          applied: 239,
          total: 767,
          backup: 'test.db',
          model: 'fixture',
          updated: 1700000000,
        },
      };
    if (url === '/api/review/inbox')
      return {
        pending: 18,
        deferred: 2,
        categories: [
          { id: 'families', label: 'Word families', pending: 18, deferred: 2, available: true },
        ],
      };
    return original(url);
  });
  button('AI second pass')!.click();
  await vi.waitFor(() => expect(text()).toContain('239 decisions saved'));
  expect(text()).toContain('20 pending or deferred');
  expect(text()).not.toContain('528');
  button('Word families')!.click();
  await vi.waitFor(() => expect(text()).toContain('Word family review'));
  expect(mutate).not.toHaveBeenCalled();
});

it('allows reading an OCR second pass but requires editing to apply admissions', async () => {
  await open('/review-inbox', editor);
  button('AI second pass')!.click();
  flushSync();
  document.querySelector<HTMLElement>('main details summary')!.click();
  const field = document.querySelector<HTMLInputElement>('main input[aria-label="Audit name"]')!;
  field.value = 'fixture';
  field.dispatchEvent(new Event('input', { bubbles: true }));
  button('Load audit')!.click();
  await vi.waitFor(() => expect(button('Select eligible')).toBeTruthy());
  button('Select eligible')!.click();
  flushSync();
  expect(button('Apply selected')?.disabled).toBe(true);
  toggle()!.click();
  flushSync();
  expect(button('Apply selected')?.disabled).toBe(false);
  toggle()!.click();
  flushSync();
  expect(button('Apply selected')?.disabled).toBe(true);
  expect(mutate).not.toHaveBeenCalled();
});
