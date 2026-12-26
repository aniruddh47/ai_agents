// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { UnifiedAssistantPanel } from "./UnifiedAssistantPanel";
import { useMantisStore } from "../stores/useMantisStore";

const { listConversations, getConversation, memory, approveMemory, rejectMemory, proposeMemory } = vi.hoisted(() => ({
  listConversations: vi.fn(),
  getConversation: vi.fn(),
  memory: vi.fn(),
  approveMemory: vi.fn(),
  rejectMemory: vi.fn(),
  proposeMemory: vi.fn(),
}));

vi.mock("../services/api", () => ({
  api: {
    listConversations,
    getConversation,
    memory,
    approveMemory,
    rejectMemory,
    proposeMemory,
  },
}));

describe("UnifiedAssistantPanel", () => {
  beforeEach(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    listConversations.mockResolvedValue([]);
    memory.mockResolvedValue({ content: "# Project Memory\n\n- Use pytest -q", entries: ["Use pytest -q"], proposals: [] });
    useMantisStore.setState({ workspaceId: null, conversationId: null, messages: [], tabs: [], files: [], activePath: null, selection: "" });
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: vi.fn(() => "blob:reference-image"),
      revokeObjectURL: vi.fn(),
    });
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

  it("adds and removes a local screenshot attachment", async () => {
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => { root.render(<UnifiedAssistantPanel />); });
    const input = container.querySelector<HTMLInputElement>('input[type="file"]');
    const file = new File(["screenshot"], "reference.png", { type: "image/png" });
    Object.defineProperty(input, "files", { configurable: true, value: [file] });

    await act(async () => {
      input?.dispatchEvent(new Event("change", { bubbles: true }));
    });

    expect(container.querySelector<HTMLImageElement>(".image-attachment img")?.alt).toBe("reference.png");
    expect(container.textContent).toContain("1 screenshot attached locally");

    await act(async () => {
      container.querySelector<HTMLButtonElement>('.image-attachment button[title="Remove reference.png"]')?.click();
    });

    expect(container.querySelector(".image-attachment")).toBeNull();
    root.unmount();
  });

  it("shows project memory and approves pending proposals", async () => {
    memory.mockResolvedValue({
      content: "# Project Memory",
      entries: [],
      proposals: [{
        proposal_id: "proposal-1",
        workspace_key: "workspace-key",
        action: "add",
        fact: "Run tests with pytest -q",
        reason: "The project documentation names this command.",
        status: "pending",
        created_at: "2026-12-11T00:00:00Z",
      }],
    });
    approveMemory.mockResolvedValue({});
    useMantisStore.setState({ workspaceId: "workspace-1" });
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => { root.render(<UnifiedAssistantPanel />); });

    expect(container.textContent).toContain("Project memory");
    expect(container.textContent).toContain("Run tests with pytest -q");
    await act(async () => {
      [...container.querySelectorAll<HTMLButtonElement>("button")].find((button) => button.textContent?.includes("Approve"))?.click();
    });
    expect(approveMemory).toHaveBeenCalledWith("workspace-1", "proposal-1");
    root.unmount();
  });
});
