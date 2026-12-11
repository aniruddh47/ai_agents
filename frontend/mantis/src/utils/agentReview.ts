import type { AgentTask } from "../types/models";

export function pendingAgentPaths(task: AgentTask): string[] {
  return task.changes?.changes
    .filter((change) => change.status === "pending" && change.validation_errors.length === 0)
    .map((change) => change.path) ?? [];
}

export function approvedContent(paths: string[], drafts: Record<string, string>): Record<string, string> {
  return Object.fromEntries(paths.filter((path) => drafts[path] !== undefined).map((path) => [path, drafts[path]]));
}
