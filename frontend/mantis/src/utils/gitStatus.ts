import type { GitFileStatus, GitStatus } from "../types/models";

export interface GitStatusGroups {
  staged: GitFileStatus[];
  changes: GitFileStatus[];
  untracked: GitFileStatus[];
  conflicts: GitFileStatus[];
}

export function groupGitFiles(status: GitStatus | null): GitStatusGroups {
  return {
    staged: status?.staged ?? [],
    changes: status?.changes?.filter((file) => file.section !== "staged_and_changed") ?? [],
    untracked: status?.untracked ?? [],
    conflicts: status?.conflicts ?? [],
  };
}
