import { describe, expect, it } from "vitest";
import { groupGitFiles } from "./gitStatus";

describe("git status grouping", () => {
  it("keeps staged, working, untracked, and conflict sections separate", () => {
    const groups = groupGitFiles({
      is_repository: true,
      branch: "main",
      files: [],
      staged: [{ index: "M", worktree: " ", path: "staged.py", section: "staged" }],
      changes: [{ index: " ", worktree: "M", path: "changed.py", section: "changes" }, { index: "M", worktree: "M", path: "both.py", section: "staged_and_changed" }],
      untracked: [{ index: "?", worktree: "?", path: "new.py", section: "untracked" }],
      conflicts: [{ index: "U", worktree: "U", path: "conflict.py", section: "conflicts", conflict: true }],
    });

    expect(groups.staged.map((file) => file.path)).toEqual(["staged.py"]);
    expect(groups.changes.map((file) => file.path)).toEqual(["changed.py"]);
    expect(groups.untracked[0].path).toBe("new.py");
    expect(groups.conflicts[0].conflict).toBe(true);
  });
});
