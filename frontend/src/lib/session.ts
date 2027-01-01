/** Django grants permissions. Edit mode is an explicit, per-tab UI choice. */
import { derived, get, writable } from 'svelte/store';
import type { User } from './types';
import { request } from './http';

export const user = writable<User | null>(null);
export const canReview = derived(user, (u) => Boolean(u?.authenticated && u.can_review));
export const canReadBooks = derived(
  [canReview, user],
  ([review, current]) => review || current?.public_books === true,
);
export const canEdit = derived(user, (u) => Boolean(u?.authenticated && u.can_edit));

// The old combined switch could be enabled just to review. Never migrate it.
const key = 'ruslex:editing-as';
const editing = writable(false);
export const editMode = derived([canEdit, editing], ([allowed, enabled]) => allowed && enabled);

export function setEditMode(enabled: boolean): void {
  const current = get(user);
  const active = enabled && get(canEdit);
  editing.set(active);
  try {
    if (active && current?.username) sessionStorage.setItem(key, current.username);
    else sessionStorage.removeItem(key);
  } catch {
    /* Storage is optional. */
  }
}

export async function refreshUser(): Promise<User> {
  const current = await request<User>('/api/auth/me');
  let restore = false;
  try {
    restore = Boolean(current.username && sessionStorage.getItem(key) === current.username);
  } catch {
    /* Default to browsing if storage is unavailable. */
  }
  editing.set(false);
  user.set(current);
  setEditMode(restore);
  return current;
}
