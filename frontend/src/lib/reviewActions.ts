export interface ReviewAction {
  label: string;
  key?: string;
  aliases?: string[];
  variant?: string;
  disabled?: boolean;
  run: () => void | Promise<void>;
}

export function reviewShortcut(
  event: KeyboardEvent, actions: ReviewAction[], busy: boolean,
): ReviewAction | undefined {
  const target = event.target as HTMLElement | null;
  if (busy || event.defaultPrevented || event.repeat || event.isComposing
      || event.ctrlKey || event.altKey || event.metaKey
      || target?.isContentEditable
      || target?.closest?.('input,textarea,select,[contenteditable],[role="textbox"],[inert]')) {
    return;
  }
  const key = event.key.toLowerCase();
  return actions.find((action) => !action.disabled
    && (action.key === key || action.aliases?.includes(key)));
}
