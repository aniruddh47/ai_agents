import { describe, expect, it, vi } from "vitest";
import { findKeybinding, normalizeShortcut } from "./keybindings";

describe("keybinding registry", () => {
  it("normalizes modifiers and finds commands", () => {
    const event = { key: "p", ctrlKey: true, altKey: false, shiftKey: false, metaKey: false } as KeyboardEvent;
    expect(normalizeShortcut(event)).toBe("Ctrl+P");
    const run = vi.fn();
    expect(findKeybinding([{ id: "quick-open", label: "Quick Open", shortcut: "Ctrl+P", run }], event)?.id).toBe("quick-open");
  });
});
