import { writable } from 'svelte/store';

export const currentPath = writable(window.location.pathname);
export const navigationKey = writable(window.location.pathname + window.location.search);

export function isPlainClick(event: MouseEvent): boolean {
  return (
    event.button === 0 &&
    !event.ctrlKey &&
    !event.metaKey &&
    !event.shiftKey &&
    !event.altKey &&
    !event.defaultPrevented
  );
}
export function safeReturn(value: string | null, fallback = '/'): string {
  if (!value || !value.startsWith('/') || value.startsWith('//') || value.includes('\\'))
    return fallback;
  const destination = new URL(value, window.location.origin);
  return destination.origin === window.location.origin
    ? destination.pathname + destination.search + destination.hash
    : fallback;
}
export function rememberPosition(): void {
  try {
    sessionStorage.setItem(`scroll:${location.pathname}${location.search}`, String(window.scrollY));
    if (location.pathname === '/')
      sessionStorage.setItem('dictionary:return', location.pathname + location.search);
  } catch {
    /* Storage can be unavailable in a private session. */
  }
}
export function dictionaryReturn(): string {
  try {
    return safeReturn(sessionStorage.getItem('dictionary:return'));
  } catch {
    return '/';
  }
}
export function restorePosition(): void {
  try {
    const y = Number(sessionStorage.getItem(`scroll:${location.pathname}${location.search}`) ?? 0);
    requestAnimationFrame(() => window.scrollTo({ top: y, behavior: 'auto' }));
  } catch {
    /* The page is usable without restoration. */
  }
}
export function navigate(path: string): void {
  rememberPosition();
  window.history.pushState({}, '', safeReturn(path));
  currentPath.set(window.location.pathname);
  navigationKey.set(window.location.pathname + window.location.search);
  window.scrollTo({ top: 0, behavior: 'auto' });
}
window.addEventListener('popstate', () => {
  currentPath.set(window.location.pathname);
  navigationKey.set(window.location.pathname + window.location.search);
});
