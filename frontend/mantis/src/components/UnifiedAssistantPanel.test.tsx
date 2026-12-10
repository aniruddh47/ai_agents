// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { UnifiedAssistantPanel } from "./UnifiedAssistantPanel";
import { useMantisStore } from "../stores/useMantisStore";

const { listConversations, getConversation } = vi.hoisted(() => ({ listConversations: vi.fn(), getConversation: vi.fn() }));

vi.mock("../services/api", () => ({
  api: {
    listConversations,
    getConversation,
  },
}));

describe("UnifiedAssistantPanel", () => {
  beforeEach(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    listConversations.mockResolvedValue([]);
    useMantisStore.setState({ workspaceId: null, conversationId: null, messages: [], tabs: [], files: [], activePath: null, selection: "" });
  });

  it("renders one composer without mode tabs", async () => {
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => { root.render(<UnifiedAssistantPanel />); });
    expect(container.querySelector('textarea[placeholder="Message Mantis…"]')).toBeTruthy();
    expect(container.querySelector(".mode-tabs")).toBeNull();
    expect(container.querySelector('[title="New chat"]')).toBeTruthy();
    root.unmount();
  });

  it("opens the history popover", async () => {
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => { root.render(<UnifiedAssistantPanel />); });
    const history = container.querySelector<HTMLButtonElement>('[title="Conversation history"]');
    await act(async () => { history?.click(); });
    expect(container.querySelector('input[placeholder="Search conversations"]')).toBeTruthy();
    expect(container.textContent).toContain("No conversations found.");
    root.unmount();
  });
});
