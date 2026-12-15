// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AgentInsightsPanel } from "./AgentInsightsPanel";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";

vi.mock("../services/api", () => ({
  api: {
    agentInsights: vi.fn(), projectMemory: vi.fn(), saveProjectMemory: vi.fn(), continueAgentTask: vi.fn(),
  },
}));

describe("AgentInsightsPanel", () => {
  const mountPanel = async () => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => {
      root.render(<AgentInsightsPanel />);
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    return { container, root };
  };

  beforeEach(() => {
    useMantisStore.setState({ workspaceId: "workspace-1" });
    vi.mocked(api.agentInsights).mockResolvedValue({
      metrics: {
        total_tasks: 1, completed_tasks: 1, completion_rate: 1, test_pass_rate: 1,
        average_response_ms: 1200, average_execution_ms: 400, retry_count: 0,
        failed_tool_calls: 0, token_usage: { total_tokens: 50 }, api_failures: 0, failed_tasks: 0,
      },
      tasks: [],
    });
    vi.mocked(api.projectMemory).mockResolvedValue({ content: "Project uses pytest.", updated_at: "2026-12-14T00:00:00Z", project_profile: "Python · pytest" });
    vi.mocked(api.saveProjectMemory).mockImplementation(async (_workspace, content) => ({ content, updated_at: "2026-12-14T00:00:00Z" }));
  });

  it("shows project memory and evidence-based agent metrics", async () => {
    const { container, root } = await mountPanel();
    expect((container.querySelector("textarea") as HTMLTextAreaElement).value).toBe("Project uses pytest.");
    expect(container.textContent).toContain("Check pass rate");
    expect(container.querySelectorAll(".agent-insights-metrics strong").length).toBe(9);
    expect(container.textContent).toContain("100%");
    await act(async () => { root.unmount(); }); container.remove();
  });

  it("saves edited project memory", async () => {
    const { container, root } = await mountPanel();
    const editor = container.querySelector("textarea") as HTMLTextAreaElement;
    const valueSetter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set;
    valueSetter?.call(editor, "Use SQLAlchemy.");
    await act(async () => { editor.dispatchEvent(new Event("input", { bubbles: true })); });
    const save = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.includes("Save memory"));
    await act(async () => { save?.click(); await new Promise((resolve) => setTimeout(resolve, 5)); });
    expect(api.saveProjectMemory).toHaveBeenCalledWith("workspace-1", "Use SQLAlchemy.");
    expect(container.textContent).toContain("Project memory saved.");
    await act(async () => { root.unmount(); }); container.remove();
  });
});
