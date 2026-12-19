import { describe, expect, it } from 'vitest';
import { reviewShortcut } from '../src/lib/reviewActions';
import type { ReviewAction } from '../src/lib/reviewActions';

const actions: ReviewAction[] = [
  { label: 'Approve', key: 'a', aliases: ['k'], run: () => {} },
  { label: 'Reject', key: 'r', run: () => {} },
  { label: 'Merge', key: 'm', disabled: true, run: () => {} },
];

function keyEvent(overrides: Partial<KeyboardEvent> = {}): KeyboardEvent {
  return {
    key: 'a', repeat: false, isComposing: false, defaultPrevented: false,
    ctrlKey: false, altKey: false, metaKey: false, target: null, ...overrides,
  } as KeyboardEvent;
}

describe('review shortcuts', () => {
  it('maps case-insensitive action keys and preserves existing aliases', () => {
    expect(reviewShortcut(keyEvent(), actions, false)).toBe(actions[0]);
    expect(reviewShortcut(keyEvent({ key: 'A' }), actions, false)).toBe(actions[0]);
    expect(reviewShortcut(keyEvent({ key: 'k' }), actions, false)).toBe(actions[0]);
    expect(reviewShortcut(keyEvent({ key: 'r' }), actions, false)).toBe(actions[1]);
  });

  it('ignores held keys, composition, handled events and browser modifier combinations', () => {
    for (const flag of ['repeat', 'isComposing', 'defaultPrevented', 'ctrlKey', 'altKey', 'metaKey']) {
      expect(reviewShortcut(keyEvent({ [flag]: true }), actions, false)).toBeUndefined();
    }
  });

  it('ignores disabled actions and queues that are loading or saving', () => {
    expect(reviewShortcut(keyEvent(), actions, true)).toBeUndefined();
    expect(reviewShortcut(keyEvent({ key: 'm' }), actions, false)).toBeUndefined();
  });

  it('does not turn typing in editable controls into a review decision', () => {
    const target = { closest: () => ({}) } as unknown as EventTarget;
    expect(reviewShortcut(keyEvent({ target }), actions, false)).toBeUndefined();
    const editable = { isContentEditable: true } as unknown as EventTarget;
    expect(reviewShortcut(keyEvent({ target: editable }), actions, false)).toBeUndefined();
  });
});
