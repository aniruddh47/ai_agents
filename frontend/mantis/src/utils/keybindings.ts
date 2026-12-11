export interface Keybinding {
  id: string;
  label: string;
  shortcut: string;
  run: () => void;
}

export function normalizeShortcut(event: KeyboardEvent): string {
  const modifiers = [event.ctrlKey ? "Ctrl" : "", event.altKey ? "Alt" : "", event.shiftKey ? "Shift" : "", event.metaKey ? "Meta" : ""].filter(Boolean);
  const key = event.key.length === 1 ? event.key.toUpperCase() : event.key;
  return [...modifiers, key].join("+");
}

export function findKeybinding(bindings: Keybinding[], event: KeyboardEvent): Keybinding | undefined {
  return bindings.find((binding) => binding.shortcut === normalizeShortcut(event));
}
