import { describe, expect, it } from 'vitest';
import {
  russianReading,
  cleanEvidence,
  evidenceHref,
  evidenceSegments,
  foldEvidence,
} from '../src/lib/evidence';

describe('lexeme evidence navigation', () => {
  it('highlights an inflected attested form despite stress and case, without stem substring matches', () => {
    const parts = evidenceSegments('Том · тома · по́том · ТО́М', 'том');
    expect(parts.filter((p) => p.hit).map((p) => p.text)).toEqual(['Том', 'ТО́М']);
    expect(parts.map((p) => p.text).join('')).toBe('Том · тома · по́том · ТО́М');
  });
  it('keeps ё distinct and preserves й when folding accents', () => {
    expect(foldEvidence('ТВО́Й · всё')).toBe('твой · всё');
    expect(
      evidenceSegments('все · всё', 'всё')
        .filter((p) => p.hit)
        .map((p) => p.text),
    ).toEqual(['всё']);
  });
  it('treats HTML and regex-looking input as literal text', () => {
    const source = '<img src=x onerror=alert(1)> Том';
    expect(
      evidenceSegments(source, 'Том')
        .map((p) => p.text)
        .join(''),
    ).toBe(source);
    expect(evidenceSegments('abc', '.*').some((p) => p.hit)).toBe(false);
  });
  it('passes stable entry and surface identifiers to the protected page, without an HTML payload', () => {
    const link = evidenceHref(14, 7, 'чита́ю');
    expect(link.split('?')[0]).toBe('/textbook-page/14');
    const params = new URLSearchParams(link.split('?')[1]);
    expect(params.get('word')).toBe('7');
    expect(params.get('surface')).toBe('чита́ю');
  });
  it('makes raw OCR Markdown excerpts readable without changing Cyrillic words', () => {
    expect(cleanEvidence('## **Сло́во** | --- | [книга](page)')).toContain('Сло́во');
    expect(cleanEvidence('## **Сло́во** | --- | [книга](page)')).not.toContain('---');
  });
});

it('matches a phrase across OCR line breaks and preserves its original spacing', () => {
  const parts = evidenceSegments('Он ВЗЯ́Л\n  и прочитал письмо.', 'взял и');
  expect(parts.filter((part) => part.hit).map((part) => part.text)).toEqual(['ВЗЯ́Л\n  и']);
  expect(parts.map((part) => part.text).join('')).toBe('Он ВЗЯ́Л\n  и прочитал письмо.');
});

it('highlights mixed OCR stress without editing original Russian or folding Latin text', () => {
  const source = 'Водá вода́ водá agua café';
  const parts = evidenceSegments(source, 'вода');
  expect(parts.filter((p) => p.hit).map((p) => p.text)).toEqual(['Водá', 'вода́', 'водá']);
  expect(parts.map((p) => p.text).join('')).toBe(source);
  expect(foldEvidence('Áнна Антóн é café')).toBe('анна антон é café');
});

it('corrects the short preposition and stressed и without transliterating technical labels', () => {
  expect(cleanEvidence('билет вo что? (вин.) спасíбо спасíбо Bo xв Sí')).toBe(
    'билет во что? (вин.) спаси́бо спаси́бо Bo xв Sí',
  );
  expect(foldEvidence('Вo что? спасíбо')).toBe('во что? спасибо');
});

it('reads underscored stress groups and preserves raw highlights and old orthography', () => {
  const raw = 'наш_журнáл нáша_гостíница прилѣтáетъ';
  expect(cleanEvidence(raw)).toBe('наш журна́л на́ша гости́ница прилѣта́етъ');
  expect(evidenceSegments(raw, 'наша гостиница').filter((part) => part.hit)).toEqual([
    { text: 'нáша_гостíница', hit: true },
  ]);
  expect(foldEvidence('ABC_шкóла большúм')).toBe('abc_шкóла большúм');
});

it('keeps proof text separate from dictionary-backed OCR readings', () => {
  const raw = 'клубни́ку со взбíтыми слíвками';
  expect(cleanEvidence(raw)).toBe('клубни́ку со взби́тыми сли́вками');
  expect(russianReading('Віктора рýба слýшать', true, { Віктора: 'Виктора', рýба: 'ры́ба' })).toBe(
    'Виктора ры́ба слýшать',
  );
  expect(russianReading('слýшать')).toBe('слýшать');
  expect(russianReading('рýба', false, { рýба: 'ры́ба' })).toBe('рыба');
  expect(raw).toContain('взбíтыми');
});
