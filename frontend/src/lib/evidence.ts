// Only use a contextual reading when the entire original phrase matches.
export function applyReadingPhrases(text: string, spellings: Record<string, string>): string {
  const boundary = /[\p{L}\p{N}\p{M}_‑-]/u;
  for (const [phrase, reading] of Object.entries(spellings)) {
    if (!/[\s‑\u00ad-]/u.test(phrase)) continue;
    text = text.replaceAll(phrase, (match, offset, source) =>
      boundary.test(source[offset - 1] ?? '') || boundary.test(source[offset + match.length] ?? '')
        ? match
        : reading,
    );
  }
  return text;
}

// Mirror lexicon_core.russian_text. Keep offsets for matching raw witnesses.
export function russianReading(
  text: string,
  keepStress = true,
  spellings?: Record<string, string>,
): string {
  if (keepStress && spellings) text = applyReadingPhrases(text, spellings);
  const accented = 'ÁÉÍÓáéíóAEIOaeio';
  const russian = 'АЕИОаеиоАЕИОаеио';
  const visual = 'ABCEHKMOPTXaceopxy';
  const cyrillic = 'АВСЕНКМОРТХасеорху';
  return text.replace(/[\p{L}\p{M}\p{N}_]+/gu, (token) => {
    const count = token.match(/[А-Яа-яЁё]/gu)?.length ?? 0;
    if (!count) return token;
    if (spellings && Object.hasOwn(spellings, token)) {
      const reading = spellings[token];
      if (keepStress || reading.length === token.length) return reading;
      const bare = reading.replace(/[\u0300\u0301]/gu, '');
      return bare.length === token.length ? bare : token;
    }
    // Latin ý can be either ы or у. Only a supplied reading can resolve it.
    if (!/\p{Script=Latin}/u.test(token) || /[ýÝ]|[yY]\u0301/u.test(token)) return token;

    if (token.includes('_')) {
      const parts = token.split('_');
      if (!/[ÁÉÍÓÝáéíóý\u0301]/u.test(token) || !parts.every((p) => /[А-Яа-яЁё]/u.test(p)))
        return token;
      const fixed = parts.map((part) => russianReading(part, keepStress));
      return fixed.every((part) => /^[А-Яа-яЁёѢѣ\u0300\u0301\u0308\u0306]+$/u.test(part))
        ? fixed.join(' ')
        : token;
    }
    if (token === 'вo' || token === 'Вo') return token[0] + 'о';
    let fixed = token.replace(
      /[ÁÉÍÓáéíó]|[AEIOaeio](?=\u0301)/gu,
      (c) => russian[accented.indexOf(c)] + (keepStress && accented.indexOf(c) < 8 ? '\u0301' : ''),
    );
    if (count >= 2 && fixed.match(/\p{Script=Latin}/gu)?.length === 1) {
      fixed = fixed.replace(/[ABCEHKMOPTXaceopxy]/u, (c) => cyrillic[visual.indexOf(c)]);
    }
    return /^[А-Яа-яЁёѢѣ\u0300\u0301\u0308\u0306]+$/u.test(fixed) ? fixed : token;
  });
}

export function foldEvidence(value: string): string {
  return russianReading(value, false)
    .normalize('NFC')
    .replace(/[\u0301\u0300]/g, '')
    .replace(/\s+/g, ' ')
    .toLocaleLowerCase('ru');
}
export function evidenceHref(pageId: number, wordId: number, surface = ''): string {
  return `/textbook-page/${pageId}?${new URLSearchParams({ word: String(wordId), surface })}`;
}
export function reviewEvidenceHref(
  pageId: number,
  kind: 'ocr' | 'construction',
  reviewId: number,
  surface: string,
): string {
  const key = kind === 'ocr' ? 'ocr_review' : 'construction';
  return `/textbook-page/${pageId}?${new URLSearchParams({ [key]: String(reviewId), surface })}`;
}
export function evidenceSegments(text: string, surface: string): { text: string; hit: boolean }[] {
  if (!surface) return [{ text, hit: false }];
  const target = foldEvidence(surface).trim();
  const positions: number[] = [];
  // Map normalized positions to original character boundaries, retaining accents.
  const repaired = russianReading(text, false);
  let normalized = '';
  for (let i = 0; i < text.length;) {
    const start = i;
    let char = repaired[i++];
    while (i < text.length && /[\u0301\u0300]/.test(text[i])) char += text[i++];
    const value = foldEvidence(char);
    for (const c of value) {
      if (c === ' ' && normalized.endsWith(' ')) continue;
      normalized += c;
      positions.push(start);
    }
  }
  positions.push(text.length);
  const result: { text: string; hit: boolean }[] = [];
  let last = 0,
    cursor = 0;
  while (target && cursor <= normalized.length) {
    const index = normalized.indexOf(target, cursor);
    if (index < 0) break;
    cursor = index + target.length;
    if (
      /[\p{L}\p{N}_-]/u.test(normalized[index - 1] ?? '') ||
      /[\p{L}\p{N}_-]/u.test(normalized[cursor] ?? '')
    )
      continue;
    const start = positions[index],
      end = positions[cursor];
    if (start > last) result.push({ text: text.slice(last, start), hit: false });
    result.push({ text: text.slice(start, end), hit: true });
    last = end;
  }
  if (last < text.length) result.push({ text: text.slice(last), hit: false });
  return result.length ? result : [{ text, hit: false }];
}
/** Mark DOM text, never interpret OCR or URL values as HTML. */
export function markEvidence(root: HTMLElement, surface: string, context = ''): boolean {
  root
    .querySelectorAll('mark[data-evidence]')
    .forEach((mark) => mark.replaceWith(...Array.from(mark.childNodes)));
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes: Text[] = [];
  let current: Node | null;
  while ((current = walker.nextNode())) {
    if (!current.parentElement?.closest('script,style,math,code,pre')) nodes.push(current as Text);
  }
  const all = nodes.map((n) => n.data).join('');
  const hits = evidenceSegments(all, surface);
  const ranges: { start: number; end: number }[] = [];
  let offset = 0;
  for (const part of hits) {
    if (part.hit) ranges.push({ start: offset, end: offset + part.text.length });
    offset += part.text.length;
  }
  if (!ranges.length) return false;
  // Prefer the match sharing the most surrounding words with the saved excerpt.
  const words = foldEvidence(context).match(/[а-яё]{3,}/g) ?? [];
  ranges.sort((a, b) => score(b) - score(a));
  function score(range: { start: number; end: number }): number {
    const near = foldEvidence(all.slice(Math.max(0, range.start - 100), range.end + 100));
    return words.filter((w) => near.includes(w)).length;
  }
  const chosen = ranges[0];
  // If the saved surroundings disappeared, do not jump to a different use of
  // the same spelling just because it is still somewhere on the page.
  const targetWords = new Set(foldEvidence(surface).match(/[а-яё]{3,}/g) ?? []);
  const clues = [...new Set(words.filter((word) => !targetWords.has(word)))];
  const surrounding = foldEvidence(all.slice(Math.max(0, chosen.start - 100), chosen.end + 100));
  if (clues.filter((word) => surrounding.includes(word)).length < Math.min(2, clues.length))
    return false;
  let start = 0;
  let first: HTMLElement | undefined;
  for (const node of nodes) {
    const end = start + node.length,
      lo = Math.max(start, chosen.start),
      hi = Math.min(end, chosen.end);
    if (hi > lo) {
      const mark = document.createElement('mark');
      mark.dataset.evidence = 'true';
      mark.textContent = node.data.slice(lo - start, hi - start);
      const after = document.createTextNode(node.data.slice(hi - start));
      node.data = node.data.slice(0, lo - start);
      node.after(mark, after);
      first ??= mark;
    }
    start = end;
  }
  first?.scrollIntoView({ block: 'center', behavior: 'auto' });
  return true;
}

export function cleanEvidence(value: string): string {
  return russianReading(value)
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/(^|\s)#{1,6}\s+/g, '$1')
    .replace(/\*\*|__|`/g, '')
    .replace(/\|\s*:?-+:?\s*/g, ' ')
    .replace(/\|/g, ' · ')
    .replace(/\s+/g, ' ')
    .trim();
}
