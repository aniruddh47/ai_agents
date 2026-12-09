// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ProductivityPanel } from "./ProductivityPanel";
import { api } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";

vi.mock("../services/api", () => ({
  api: {
    templates: vi.fn(),
    todos: vi.fn(),
    dependencies: vi.fn(),
    history: vi.fn(),
    listFiles: vi.fn(),
  },
}));

describe("ProductivityPanel", () => {
  beforeEach(() => {
    vi.mocked(api.templates).mockImplementation(() => ({
      then: (resolve: (value: Array<{ id: string; name: string; description: string }>) => unknown) => {
        resolve([{ id: "python-cli", name: "Python CLI", description: "A Python project." }]);
        return Promise.resolve();
      },
    }) as never);
    useMantisStore.setState({ workspaceId: null, files: [] });
  });

  it("loads project templates without requiring a workspace", async () => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => {
      root.render(<ProductivityPanel />);
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(container.textContent).toContain("Python CLI");
    expect(container.textContent).toContain("Open a destination workspace first.");
    root.unmount();
    container.remove();
  });
});
