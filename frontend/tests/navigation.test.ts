import { beforeAll, describe, expect, it, vi } from 'vitest';
let navigation: typeof import('../src/lib/navigation');
beforeAll(async () => {
  vi.stubGlobal('window', {
    location: { pathname: '/', search: '', origin: 'https://ruslex.example' },
    addEventListener: vi.fn(),
  });
  navigation = await import('../src/lib/navigation');
});
describe('native navigation and login return destinations', () => {
  it('intercepts only ordinary unmodified primary clicks', () => {
    const base = {
      button: 0,
      ctrlKey: false,
      metaKey: false,
      shiftKey: false,
      altKey: false,
      defaultPrevented: false,
    };
    expect(navigation.isPlainClick(base as MouseEvent)).toBe(true);
    for (const change of [
      { ctrlKey: true },
      { metaKey: true },
      { shiftKey: true },
      { altKey: true },
      { button: 1 },
      { defaultPrevented: true },
    ]) {
      expect(navigation.isPlainClick({ ...base, ...change } as MouseEvent)).toBe(false);
    }
  });
  it('rejects external and protocol-relative login returns', () => {
    for (const target of ['https://outside.example/', '//outside.example/', '/\\outside.example/'])
      expect(navigation.safeReturn(target)).toBe('/');
    expect(navigation.safeReturn('/textbook-page/14?word=7')).toBe('/textbook-page/14?word=7');
  });
});
