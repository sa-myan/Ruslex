// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import FastReview from '../src/pages/Review.svelte';
import PronunciationReview from '../src/pages/PronunciationReview.svelte';
import SenseCleanup from '../src/pages/SenseCleanup.svelte';
import ConstructionReview from '../src/pages/ConstructionReview.svelte';
import OcrReview from '../src/pages/OcrReview.svelte';
import { request } from '../src/lib/http';
import { user, setEditMode } from '../src/lib/session';

vi.mock('../src/lib/http', () => ({ request: vi.fn(), mutate: vi.fn() }));
const requestMock = vi.mocked(request);
const source = {
  page_id: 42,
  book_id: 1,
  title: 'Synthetic textbook',
  edition: '',
  pdf_page: 7,
  printed_page: 5,
  surface: 'читаю',
  context: 'Я ЧИТА́Ю книгу, но не перечитаю.',
};
const sense = {
  id: 11,
  lexeme_id: 1,
  meaning: 'read',
  description: '',
  active: 1,
  examples: [],
  patterns: [],
  tags: [],
};
const entry = {
  id: 1,
  lemma: 'читать',
  pos: 'VERB',
  entry_type: 'word',
  human_status: 'kept',
  notes: '',
  senses: [sense],
  sources: [source],
  pronunciations: [],
  word_forms: [],
  relations: [],
  components: [],
  occurs_in: [],
  external_links: [],
};
let component: ReturnType<typeof mount> | undefined;
beforeEach(() => {
  sessionStorage.clear();
  document.body.innerHTML = '';
  user.set({
    authenticated: true,
    username: 'test-reviewer',
    can_review: true,
    can_edit: true,
    can_query: false,
    is_staff: false,
    registration_open: false,
    csrf_token: '',
  });
  setEditMode(true);
  requestMock.mockReset();
});
afterEach(async () => {
  if (component) await unmount(component);
  component = undefined;
  user.set(null);
  setEditMode(false);
});

const cases = [
  ['vocabulary', FastReview, { word: entry, total: 1, sources: [source] }, 'word', '1', 'ЧИТА́Ю'],
  [
    'stress/yo',
    PronunciationReview,
    { entry, total: 1, options: [], note: '', deferred: false, ai_suggestion: null },
    'word',
    '1',
    'ЧИТА́Ю',
  ],
  [
    'meaning conflicts',
    SenseCleanup,
    {
      installed: true,
      total: 1,
      counts: { pending: 1 },
      item: {
        sense_id: 11,
        lexeme_id: 1,
        source_lexeme_id: null,
        source_sense_id: null,
        lemma: 'читать',
        pos: 'VERB',
        status: 'pending',
        notes: '',
        candidate: sense,
        existing_senses: [],
        mergeable_ids: [],
        sources: [source],
        suggested_action: '',
      },
    },
    'word',
    '1',
    'ЧИТА́Ю',
  ],
  [
    'OCR',
    OcrReview,
    {
      total: 1,
      counts: { needs_review: 1 },
      item: {
        id: 15,
        surface: source.surface,
        status: 'needs_review',
        reason: 'Synthetic case',
        book_title: source.title,
        book_edition: '',
        analyses: [],
        evidence: [source],
      },
    },
    'ocr_review',
    '15',
    'ЧИТА́Ю',
  ],
  [
    'constructions',
    ConstructionReview,
    {
      installed: true,
      total: 1,
      item: {
        id: 19,
        pattern: 'взять и X',
        meaning: 'sudden action',
        grammar: '',
        notes: '',
        human_status: 'unreviewed',
        examples: [],
        expressions: [],
        sources: [{ ...source, surface: 'взял и', context: 'Потом он взял и прочитал письмо.' }],
      },
    },
    'construction',
    '19',
    'взял и',
  ],
] as const;

describe('review textbook evidence', () => {
  it.each(cases)(
    '%s highlights the attested form and carries it to the full page',
    async (_name, Page, response, key, id, expected) => {
      requestMock.mockResolvedValue(response);
      component = mount(Page, { target: document.body });
      flushSync();
      await vi.waitFor(() => {
        const marks = [...document.querySelectorAll('mark')];
        expect(marks.map((mark) => mark.textContent)).toEqual([expected]);
        const link = [...document.querySelectorAll('a')].find((a) =>
          a.textContent?.includes('Full page'),
        )!;
        expect(link).toBeDefined();
        const url = new URL(link.href);
        expect(url.pathname).toBe('/textbook-page/42');
        expect(url.searchParams.get(key)).toBe(id);
        expect(url.searchParams.get('surface')).toBe(key === 'construction' ? 'взял и' : 'читаю');
      });
    },
  );
});

it('keeps pronunciation review and deferral available without manual editing', async () => {
  setEditMode(false);
  requestMock.mockResolvedValue({
    entry,
    total: 1,
    options: [],
    note: '',
    deferred: false,
    ai_suggestion: null,
  });
  component = mount(PronunciationReview, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Turn on Edit mode'));
  expect(document.body.textContent).toContain('Defer');
  setEditMode(true);
  flushSync();
  expect(document.body.textContent).not.toContain('Turn on Edit mode');
});
