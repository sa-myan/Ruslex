// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { request, mutate } from '../src/lib/http';
import { canReview, user } from '../src/lib/session';
import Books from '../src/pages/Books.svelte';
import TextbookPage from '../src/pages/TextbookPage.svelte';

vi.mock('../src/lib/http', () => ({ request: vi.fn(), mutate: vi.fn() }));
const guest = {
  authenticated: false,
  username: null,
  can_review: false,
  can_edit: false,
  can_query: false,
  is_staff: false,
  registration_open: false,
  csrf_token: '',
  public_books: false,
};
const book = { id: 2, title: 'Test book', edition: '', page_count: 1 };
let component: ReturnType<typeof mount>;

afterEach(async () => {
  if (component) await unmount(component);
  vi.restoreAllMocks();
  vi.resetAllMocks();
  user.set(null);
  document.body.innerHTML = '';
  sessionStorage.clear();
});

it('offers the owner an explicit choice to publish and a one-click way to close access', async () => {
  const owner = {
    ...guest,
    authenticated: true,
    username: 'admin',
    can_review: true,
    can_manage_books: true,
  };
  user.set(owner);
  vi.mocked(request).mockResolvedValueOnce(owner).mockResolvedValueOnce([book]);
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  component = mount(Books, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Public reading is off'));
  const button = document.querySelector<HTMLButtonElement>('section button')!;
  button.click();
  expect(mutate).not.toHaveBeenCalled();
  vi.mocked(mutate).mockResolvedValueOnce({ public_books: true });
  button.click();
  expect(mutate).toHaveBeenCalledWith('/api/book-access', 'POST', { public_books: true });
  await vi.waitFor(() => expect(button.textContent).toContain('Turn off public reading'));
  vi.mocked(mutate).mockResolvedValueOnce({ public_books: false });
  button.click();
  expect(mutate).toHaveBeenLastCalledWith('/api/book-access', 'POST', { public_books: false });
  await vi.waitFor(() => expect(get(user)?.public_books).toBe(false));
  expect(confirm).toHaveBeenCalledTimes(2);
});

it('allows a visitor to browse published books without access to settings or review', async () => {
  user.set({ ...guest, public_books: true });
  vi.mocked(request).mockResolvedValueOnce([book]);
  component = mount(Books, { target: document.body });
  flushSync();
  await vi.waitFor(() => expect(document.querySelector('a[href="/books/2"]')).toBeTruthy());
  expect(document.querySelector('button')).toBeNull();
  expect(get(canReview)).toBe(false);
});

it.each([false, true])(
  'checks direct page access for visitors (public=%s)',
  async (public_books) => {
    user.set({ ...guest, public_books });
    const labels = { page_id: 414, pdf_page: 76, printed_page: 76 };
    vi.mocked(request)
      .mockResolvedValueOnce({ ...labels, book_id: 2, markdown: 'резерв', title: book.title })
      .mockResolvedValueOnce({ ...book, pages: [labels] });
    component = mount(TextbookPage, { target: document.body, props: { pageId: 414 } });
    flushSync();
    if (public_books) {
      await vi.waitFor(() =>
        expect(document.querySelector('article')?.textContent).toContain('резерв'),
      );
      expect(document.body.textContent).not.toContain('Open original PDF');
    } else {
      expect(document.body.textContent).toContain('Sign in to continue');
      expect(request).not.toHaveBeenCalled();
    }
  },
);
