// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DeveloperToolsPanel } from "./DeveloperToolsPanel";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";

describe("DeveloperToolsPanel", () => {
  afterEach(() => vi.restoreAllMocks());

  it("discovers real workspace tests and runs an individual selected test", async () => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    useMantisStore.setState({ workspaceId: "workspace-1" });
    vi.spyOn(api, "discoverTests").mockResolvedValue({ framework: "pytest", runner_available: true, message: null, files: [{ path: "tests/test_math.py", cases: ["test_sum"] }] });
    const run = vi.spyOn(api, "runTests").mockResolvedValue({ status: "passed", framework: "pytest", path: "tests/test_math.py", case: "test_sum", exit_code: 0, duration_ms: 12, output: "1 passed", truncated: false });
    const container = document.createElement("div"); const root = createRoot(container);
    await act(async () => { root.render(<DeveloperToolsPanel />); await new Promise((resolve) => setTimeout(resolve, 0)); });
    const selected = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.startsWith("test_sum"));
    await act(async () => { selected?.click(); });
    const runSelected = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Run Selected"));
    await act(async () => { runSelected?.click(); await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(run).toHaveBeenCalledWith("workspace-1", "tests/test_math.py", "test_sum");
    expect(container.textContent).toContain("1 passed");
    await act(async () => root.unmount()); container.remove();
  });
});
