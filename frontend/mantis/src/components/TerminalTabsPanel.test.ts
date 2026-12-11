import { describe, expect, it, vi } from "vitest";
import { terminalSocketUrl } from "./terminalTabs";

describe("terminal tab transport", () => {
  it("builds a shell-scoped WebSocket URL", () => {
    vi.stubGlobal("window", { location: { protocol: "http:", origin: "http://127.0.0.1:5173" } });
    expect(terminalSocketUrl("workspace-1", "cmd")).toBe("ws://127.0.0.1:5173/api/v1/development/workspaces/workspace-1/terminal?shell=cmd");
  });
});
