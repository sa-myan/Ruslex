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

it('shows A, B and C independently, includes a source link and separates the vote from any hold', async () => {
  vi.mocked(request).mockResolvedValue({
    available: true,
    mode: 'pilot',
    total: 1,
    matches: 1,
    held: 1,
    ready: 0,
    revision: '123456789abc',
    model: 'astra',
    calls: 4,
    reused: 0,
    preferences: { C: 1 },
    strategy: 'best',
    compared: 1,
    rows: [
      {
        id: 200,
        lemma: 'объект',
        before: [{ id: 3, meaning: 'subject', patterns: [], readings: [], tags: [] }],
        action: 'clarify',
        selection: 'hold',
        hold: 'An editor has reviewed this word.',
        examples: 0,
        links: 1,
        groups: [{ ids: [3], meaning: 'target', alternatives: [], usage: [] }],
        passages: 2,
        fresh: {
          confidence: 'high',
          reason: 'The context identifies the target.',
          senses: [
            {
              meaning: 'focus of study',
              description: '',
              tags: {},
              patterns: [],
              examples: [
                {
                  russian: 'Это объект исследования.',
                  english: 'This is the subject of the study.',
                },
              ],
              evidence: { page: 235, book: 1, pdf: 13 },
            },
          ],
        },
        judgment: {
          prefer: 'C',
          confidence: 'high',
          reason: 'The fresh reading clarifies the target.',
          issues: [],
        },
      },
    ],
  });
  const view = mount(SenseComparison, { target: document.body });
  try {
    flushSync();
    await vi.waitFor(() => expect(document.body.textContent).toContain('C · Fresh'));
    for (const part of [
      'A · Current',
      'B · Revised',
      'focus of study',
      'Это объект исследования.',
      'An editor has reviewed this word.',
      'The fresh reading clarifies the target.',
    ])
      expect(document.body.textContent).toContain(part);
    expect(document.querySelector('a[href="/textbook-page/235"]')).toBeTruthy();
    expect(document.querySelectorAll('button')).toHaveLength(1);
  } finally {
    await unmount(view);
  }
});

it('compares current and book-backed entries without a revision column', async () => {
  vi.mocked(request).mockResolvedValue({
    available: true, mode: 'pilot', strategy: 'corpus', total: 1, matches: 1,
    ready: 1, held: 0, revision: '123456789abc', model: 'astra', calls: 3, reused: 0,
    preferences: { A: 1 }, added_senses: 1, unchanged: 0,
    rows: [{id: 1228, lemma: 'надо', pos: 'PRED', selection: 'C', action: 'add',
      before: [{id: 1, meaning: 'have to', patterns: [], readings: []}], passages: 14,
      fresh: {senses: [{meaning: 'need something', examples: [], patterns: [], tags: {},
        evidence: {page: 11, book: 1, pdf: 7}}]}, judgment: {prefer: 'A',reason: 'More detail.',confidence: 'high',issues: []}
    }]
  });
  const view = mount(SenseComparison, {target: document.body});
  try {
    flushSync();
    await vi.waitFor(() => expect(document.body.textContent).toContain('need something'));
    expect(document.body.textContent).toContain('have to');
    expect(document.body.textContent).not.toContain('B · Revised');
    expect(document.body.textContent).toContain('14 passages');
    expect(document.body.textContent).toContain('Model vote · A');
  } finally { await unmount(view); }
});

it('separates partial previews from complete votes and reports unresolved passages', async () => {
  vi.mocked(request).mockResolvedValue({
    available: true, mode: 'pilot', strategy: 'corpus', total: 1, matches: 1,
    ready: 0, held: 1, revision: '123456789abc', model: 'astra', calls: 8, reused: 0,
    preferences: {}, compared: 0, partial_cards: 1, partial_comparisons: 1,
    verified_windows: 37, new_windows: 49, added_senses: 0, unchanged: 0,
    rows: [{id: 1228, lemma: 'надо', pos: 'PRED', selection: 'hold', action: 'review',
      before: [], passages: 49, verified_windows: 37, new_passages: 49,
      partial: true, hold: 'Unclear context.',
      unresolved: [{first: 25, size: 12, reason: 'Unclear context.'}],
      fresh: {senses: [{meaning: 'need to', examples: [], patterns: [], tags: {},
        evidence: {page: 11, book: 1, pdf: 7}}]},
      judgment: {prefer: 'C', reason: 'Partial evidence.', confidence: 'high', issues: []}
    }]
  });
  const view = mount(SenseComparison, {target: document.body});
  try {
    flushSync();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Partial preview'));
    for (const part of ['37 of 49 new passages verified', 'Passages 25–36', 'held from publication',
      'Partial comparison · C', '0 complete comparisons', 'need to'])
      expect(document.body.textContent).toContain(part);
    expect(document.querySelector('article')!.textContent).not.toContain('Model vote');
  } finally { await unmount(view); }
});

it('presents the organized reading by case with verb patterns kept under a disclosure', async () => {
  function block(section: string, number: number, meaning: string, phrase: string) {
    const examples = [{ russian: phrase, english: 'Practice.' }];
    return { section, ids: [], usage: [], meaning, patterns: [], examples,
      uses: [{number, meaning, examples, patterns: [], evidence: {page: number, book: 2, pdf: number}}] };
  }
  vi.mocked(request).mockResolvedValue({
    available: true, mode: 'pilot', strategy: 'corpus', total: 1, matches: 1, ready: 1,
    held: 0, revision: '123456789abc', model: 'astra', calls: 3, reused: 0,
    preferences: {}, added_uses: 3, added_senses: 2, reference_uses: 1, unchanged: 0,
    rows: [{id: 24, lemma: 'на', pos: 'PREP', selection: 'C', action: 'add',
      before: [], passages: 3, fresh: {stress: '', reason: ''},
      reading: [block('prepositional', 2, 'location', 'На столе.'),
        block('accusative', 3, 'destination', 'На работу.'),
        block('verbs', 1, 'look at', 'Смотреть на море.')]
    }]
  });
  const view = mount(SenseComparison, {target: document.body});
  try {
    flushSync();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Prepositional'));
    for (const part of ['Accusative', '1. location', '1. destination', 'Verb patterns', '3 new uses', '2 new meanings'])
      expect(document.body.textContent).toContain(part);
    const details = [...document.querySelectorAll('details')].find((d) => d.querySelector('summary')?.textContent?.includes('Verb patterns'))!;
    expect(details.open).toBe(false);
    details.querySelector('summary')!.click();
    expect(details.open).toBe(true);
    expect(details.textContent).toContain('Смотреть на море.');
    expect(details.querySelector('a[href="/textbook-page/1"]')).toBeTruthy();
  } finally { await unmount(view); }
});

it('separates case government, linked terms, formulas and abbreviation grammar', async () => {
  const group = {section: 'main', meaning: 'power', ids: [], usage: [], government: [],
    patterns: [], examples: [], uses: [], items: [
      {text: 'мощность дозы', kind: 'terms', use: 1, target: 34},
      {text: 'мощность облучения', kind: 'terms', use: 1},
      {text: 'мощность + чего', kind: 'frames', use: 1}
    ]};
  const row = {id: 1, lemma: 'мощность', pos: 'NOUN', selection: 'C', action: 'add',
    before: [], passages: 6, fresh: {stress: '', reason: ''}, reading: [group]};
  vi.mocked(request).mockResolvedValue({
    available: true, mode: 'pilot', strategy: 'corpus', total: 3, matches: 3, ready: 3,
    held: 0, revision: '123456789abc', model: 'astra', calls: 3, reused: 0,
    preferences: {}, added_uses: 4, added_senses: 3, reference_uses: 1, unchanged: 0,
    rows: [row, {...row, id: 2, lemma: 'яоо', display_lemma: 'ЯОО',
      reading_type: 'abbreviation', entry_type: 'word', reading: [{...group, items: [],
        abbreviation: {gender: 'masculine', declension: 'indeclinable', target: 84, expansion: 'ядерно опасный объект'}}]},
      {...row, id: 3, lemma: 'слушать', pos: 'VERB', reading: [
        {...group, meaning: 'listen', government: ['слушать кого/что (вин.)'], items: []},
        {...group, meaning: 'Go ahead', section: 'expressions', items: [{text: 'Слушаю вас!', kind: 'expressions', use: 2, target: 52}]}]}]
  });
  const view = mount(SenseComparison, {target: document.body});
  try {
    flushSync();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Technical terms'));
    for (const part of ['слушать кого/что (вин.)','Fixed expressions','Abbreviation','ЯОО','Stored as word']) {
      expect(document.body.textContent).toContain(part);
    }
    expect(document.body.textContent).toContain('masculine · indeclinable');
    expect(document.body.textContent).not.toContain('2. Go ahead');
    for (const id of [34,84,52]) expect(document.querySelector('a[href="/word/'+id+'"]')).toBeTruthy();
    expect([...document.querySelectorAll('a')].some(a => a.textContent?.includes('мощность облучения'))).toBe(false);
  } finally { await unmount(view); }
});

it('previews expression additions separately from held meanings and links to real components only', async () => {
  vi.mocked(request).mockResolvedValue({
    available: true, mode: 'full', strategy: 'corpus', total: 1, matches: 1,
    ready: 1, held: 0, revision: '123456789abc', model: 'astra', calls: 4, reused: 0,
    preferences: {}, added_uses: 1, added_senses: 1, reference_uses: 0, unchanged: 0,
    expression_completion: {created: 1, updated: 0, links: 2, references: 1,
      held: 1, issues: [['друг друга','uncertain identification']]},
    rows: [{id: 333, lemma: 'мощность дозы', pos: 'NOUN', selection: 'C', action: 'add',
      before: [], completion: {action: 'create', components: [1, 2], words: ['мощность','доза'], pages: [4]},
      passages: 1, fresh: {stress: '', reason: '', senses: []}}]
  });
  const view = mount(SenseComparison, {target: document.body});
  try {
    flushSync();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Expression completion'));
    expect(document.body.textContent).toContain('New expression');
    expect(document.body.textContent).toContain('uncertain identification');
    expect(document.querySelector('a[href="/word/333"]')).toBeFalsy();
    expect(document.querySelector('a[href="/word/2"]')).toBeTruthy();
    [...document.querySelectorAll('button')].find(b => b.textContent?.includes('Inspect expression changes'))!.click();
    await vi.waitFor(() => expect(vi.mocked(request).mock.calls.at(-1)?.[0]).toContain('filter=expressions'));
  } finally { await unmount(view); }
});
