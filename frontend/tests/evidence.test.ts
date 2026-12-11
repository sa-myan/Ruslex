import { describe, expect, it } from 'vitest';
import { cleanEvidence, evidenceHref, evidenceSegments, foldEvidence } from '../src/lib/evidence';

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
