import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../services/api";
import { useMantisStore } from "./useMantisStore";

describe("useMantisStore tab refresh", () => {
  beforeEach(() => {
    const values = new Map<string, string>();
    vi.stubGlobal("localStorage", { clear: () => values.clear(), getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) });
    localStorage.clear();
    useMantisStore.setState({
      workspaceId: "workspace",
      workspaceName: "workspace",
      files: [],
      tabs: [],
      activePath: null,
      messages: [],
      conversationId: null,
    });
    vi.restoreAllMocks();
  });

  it("reloads a clean tab when it is opened again", async () => {
    const preview = vi.spyOn(api, "previewFile").mockResolvedValue({
      path: "main.py",
      kind: "text",
      content: "print('from disk')",
      language: "python",
      size: 18,
    });
    useMantisStore.getState().openTab({ path: "main.py", content: "print('old')", language: "python", dirty: false, kind: "text" });
    useMantisStore.getState().openTab({ path: "main.py", content: "print('stale')", language: "python", dirty: false, kind: "text" });

    await vi.waitFor(() => expect(useMantisStore.getState().tabs[0].content).toBe("print('from disk')"));
    expect(preview).toHaveBeenCalledWith("workspace", "main.py");
  });

  it("preserves dirty editor content when a tab is focused", async () => {
    const preview = vi.spyOn(api, "previewFile");
    useMantisStore.getState().openTab({ path: "main.py", content: "print('old')", language: "python", dirty: true, kind: "text" });
    useMantisStore.getState().focusTab("main.py");

    await Promise.resolve();
    expect(preview).not.toHaveBeenCalled();
    expect(useMantisStore.getState().tabs[0].content).toBe("print('old')");
  });

  it("clears persisted conversation messages before clearing the UI", async () => {
    const clearConversation = vi.spyOn(api, "clearConversation").mockResolvedValue({
      conversation_id: "conversation",
      title: "Mantis conversation",
      workspace_id: "workspace",
      created_at: "2025-01-01T00:00:00Z",
      updated_at: "2025-01-01T00:00:01Z",
      messages: [],
    });
    useMantisStore.setState({ conversationId: "conversation", messages: [{ id: "message", role: "user", content: "hello" }] });

    await useMantisStore.getState().clearMessages();

    expect(clearConversation).toHaveBeenCalledWith("conversation");
    expect(useMantisStore.getState().messages).toEqual([]);
  });

  it("reopens a recently closed tab and keeps pinned tabs when closing all", () => {
    useMantisStore.getState().openTab({ path: "main.py", content: "", language: "python", dirty: false, kind: "text" });
    useMantisStore.getState().openTab({ path: "README.md", content: "", language: "markdown", dirty: false, kind: "text", pinned: true });
    useMantisStore.getState().closeTab("main.py");
    useMantisStore.getState().reopenClosedTab();
    expect(useMantisStore.getState().activePath).toBe("main.py");
    useMantisStore.getState().closeAll();
    expect(useMantisStore.getState().tabs.map((tab) => tab.path)).toEqual(["README.md"]);
  });

  it("restores a workspace session from local storage", () => {
    localStorage.setItem("mantis-session:C:/synthetic", JSON.stringify({ tabs: [{ path: "main.py", content: "saved", language: "python", dirty: true }], activePath: "main.py", splitDirection: "vertical" }));
    useMantisStore.getState().setWorkspace("workspace-2", "synthetic", [], "C:/synthetic");
    expect(useMantisStore.getState().tabs[0].content).toBe("saved");
    expect(useMantisStore.getState().splitDirection).toBe("vertical");
  });
});
