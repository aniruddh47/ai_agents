// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { GitPanel } from "./GitPanel";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";

vi.mock("../services/api", () => ({
  api: {
    gitStatus: vi.fn(), gitBranches: vi.fn(), gitRemotes: vi.fn(), gitTags: vi.fn(), gitStash: vi.fn(),
    gitHistory: vi.fn(), gitDiffContents: vi.fn(), gitStageAll: vi.fn(), gitUnstageAll: vi.fn(), gitInit: vi.fn(),
  },
}));

describe("GitPanel", () => {
  beforeEach(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    vi.mocked(api.gitStatus).mockResolvedValue({
      is_repository: true, branch: "main", upstream: null, ahead: 0, behind: 0,
      files: [{ index: " ", worktree: "M", path: "src/app.py", section: "changes" }],
      staged: [], changes: [{ index: " ", worktree: "M", path: "src/app.py", section: "changes" }], untracked: [], conflicts: [],
    });
    vi.mocked(api.gitBranches).mockResolvedValue({ current: "main", branches: [{ name: "main", current: true }] });
    vi.mocked(api.gitRemotes).mockResolvedValue([{ name: "origin", fetch_url: "https://github.com/example/project.git", push_url: "https://github.com/example/project.git" }]);
    vi.mocked(api.gitTags).mockResolvedValue([]);
    vi.mocked(api.gitStash).mockResolvedValue([]);
    vi.mocked(api.gitHistory).mockResolvedValue([]);
    vi.mocked(api.gitDiffContents).mockResolvedValue({ original: "old\n", modified: "new\n" });
    vi.mocked(api.gitStageAll).mockResolvedValue({ output: "" });
    useMantisStore.setState({ workspaceId: "workspace-1", workspaceName: "project", gitRefreshToken: 0 });
  });

  it("shows change counts and disables commit with no staged files", async () => {
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => { root.render(<GitPanel onOpen={() => undefined} />); });
    expect(container.textContent).toContain("1 changes");
    expect(container.textContent).toContain("0 staged");
    expect(container.textContent).toContain("src/app.py");
    expect(container.querySelector<HTMLButtonElement>(".git-commit-actions button:last-child")?.disabled).toBe(true);
    await act(async () => { root.unmount(); }); container.remove();
  });

  it("stages all current changes through the Git API", async () => {
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => { root.render(<GitPanel onOpen={() => undefined} />); });
    const stageAll = [...container.querySelectorAll("button")].find((button) => button.textContent?.includes("Stage all"));
    await act(async () => { stageAll?.click(); });
    expect(api.gitStageAll).toHaveBeenCalledWith("workspace-1");
    await act(async () => { root.unmount(); }); container.remove();
  });
});
