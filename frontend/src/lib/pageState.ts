import { get } from 'svelte/store';
import { user } from './session';

function key(name: string): string {
  return `ruslex:${get(user)?.username ?? 'visitor'}:${name}`;
}
export function readState<T>(name: string, fallback: T): T {
  try {
    const value = sessionStorage.getItem(key(name));
    return value ? (JSON.parse(value) as T) : fallback;
  } catch {
    return fallback;
  }
}
export function writeState(name: string, value: unknown): void {
  try {
    sessionStorage.setItem(key(name), JSON.stringify(value));
  } catch {
    /* Storage is optional. */
  }
}
export function clearPrivateState(): void {
  try {
    for (const name of Object.keys(sessionStorage))
      if (name.startsWith('ruslex:')) sessionStorage.removeItem(name);
  } catch {
    /* Storage is optional. */
  }
}
