// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { foldEvidence, markEvidence } from '../src/lib/evidence';
import { renderTextbookMarkdown } from '../src/lib/textbookMarkdown';

afterEach(() => {
  document.body.innerHTML = '';
});

it('highlights a phrase across Markdown emphasis and OCR line breaks without changing the text', () => {
  const scroll = vi.fn();
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
    configurable: true,
    value: scroll,
  });
  const article = document.createElement('article');
  article.innerHTML = renderTextbookMarkdown('Он **взял**\nи прочитал письмо.');
  document.body.append(article);
  const original = article.textContent;
  expect(markEvidence(article, 'взял и', 'Он взял и прочитал письмо.')).toBe(true);
  expect(
    foldEvidence([...article.querySelectorAll('mark')].map((mark) => mark.textContent).join('')),
  ).toBe('взял и');
  expect(article.textContent).toBe(original);
  expect(scroll).toHaveBeenCalledOnce();
});

import { beforeEach } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import TextbookPage from '../src/pages/TextbookPage.svelte';
import { request } from '../src/lib/http';
import { user } from '../src/lib/session';
vi.mock('../src/lib/http', () => ({ request: vi.fn() }));
const requestMock = vi.mocked(request);
let component: ReturnType<typeof mount> | undefined;
beforeEach(() => {
  sessionStorage.clear();
  user.set({
    authenticated: true,
    username: 'test-reader',
    can_review: true,
    can_edit: false,
    can_query: false,
    is_staff: false,
    registration_open: false,
    csrf_token: '',
  });
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
    configurable: true,
    value: vi.fn(),
  });
  requestMock.mockReset();
});
afterEach(async () => {
  if (component) await unmount(component);
  component = undefined;
  user.set(null);
  history.replaceState(null, '', '/');
});

it.each([true, false])(
  'opens an OCR review link in the Markdown reader with an honest highlight state (supported=%s)',
  async (supported) => {
    history.replaceState(
      null,
      '',
      '/textbook-page/42?ocr_review=15&surface=%D0%B2%D0%B7%D1%8F%D0%BB',
    );
    requestMock.mockImplementation(async (url) =>
      url.startsWith('/api/textbook-pages/')
        ? {
            page_id: 42,
            book_id: 1,
            title: 'Synthetic book',
            edition: '',
            pdf_page: 7,
            printed_page: 5,
            markdown: 'Он **взял** книгу.',
            source: 'synthetic',
            highlight: supported ? { surface: 'взял', context: 'Он взял книгу.' } : null,
          }
        : {
            id: 1,
            title: 'Synthetic book',
            edition: '',
            pages: [{ page_id: 42, pdf_page: 7, printed_page: 5 }],
          },
    );
    component = mount(TextbookPage, { target: document.body, props: { pageId: 42 } });
    flushSync();
    await vi.waitFor(() => {
      expect(requestMock.mock.calls[0][0]).toBe(
        '/api/textbook-pages/42?ocr_review=15&surface=%D0%B2%D0%B7%D1%8F%D0%BB',
      );
      if (supported) expect(document.querySelector('mark')?.textContent).toBe('взял');
      else expect(document.body.textContent).toContain('could not be located for highlighting');
    });
  },
);
