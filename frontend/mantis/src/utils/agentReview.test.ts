import { describe, expect, it } from "vitest";
import { approvedContent, pendingAgentPaths } from "./agentReview";
import type { AgentTask } from "../types/models";

describe("agent review helpers", () => {
  it("selects only valid pending changes and keeps edited content", () => {
    const task = { changes: { changes: [
      { path: "main.py", status: "pending", validation_errors: [] },
      { path: "bad.py", status: "pending", validation_errors: ["invalid"] },
      { path: "done.py", status: "applied", validation_errors: [] },
    ] }, } as unknown as AgentTask;
    expect(pendingAgentPaths(task)).toEqual(["main.py"]);
    expect(approvedContent(["main.py", "missing.py"], { "main.py": "print(2)" })).toEqual({ "main.py": "print(2)" });
  });
});
