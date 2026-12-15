// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ExtensionsPanel } from "./ExtensionsPanel";
import { extensionsApi } from "../services/api";
import { useMantisStore } from "../stores/useMantisStore";

vi.mock("../services/api", () => ({
  extensionsApi: {
    catalog: vi.fn(), installed: vi.fn(), agentTools: vi.fn(), logs: vi.fn(), install: vi.fn(), uninstall: vi.fn(),
    setEnabled: vi.fn(), update: vi.fn(), configure: vi.fn(), run: vi.fn(),
  },
  listExtensionProfiles: () => [{ id: "profile-test", name: "Personal" }],
  activeExtensionProfile: () => "profile-test",
  createExtensionProfile: (name: string) => ({ id: "profile-new", name }),
  selectExtensionProfile: vi.fn(),
}));

const extension = {
  id: "json-formatter", name: "JSON Formatter", description: "Format JSON text.", publisher: "Mantis", version: "1.0.0",
  category: "Productivity", icon: "Braces", tags: ["json"], capabilities: ["text.format.json"], source: "builtin",
  configuration: {}, configuration_values: {}, installed: false, enabled: false, installed_version: null, scope: null, has_update: false,
};

describe("ExtensionsPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(extensionsApi.catalog).mockResolvedValue([extension]);
    vi.mocked(extensionsApi.logs).mockResolvedValue([]);
    vi.mocked(extensionsApi.install).mockResolvedValue({ ...extension, installed: true, enabled: true, installed_version: "1.0.0", scope: "user" });
    useMantisStore.setState({ workspaceId: null, workspacePath: null });
  });

  it("shows catalog sections and persists install through the backend API", async () => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => { root.render(<ExtensionsPanel />); await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(container.textContent).toContain("Installed");
    expect(container.textContent).toContain("Recommended");
    expect(container.textContent).toContain("Updates");
    expect(container.textContent).toContain("Categories");
    expect(container.textContent).toContain("JSON Formatter");
    const install = Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.trim() === "Install");
    expect(install).toBeTruthy();
    await act(async () => { install?.dispatchEvent(new MouseEvent("click", { bubbles: true })); await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(extensionsApi.install).toHaveBeenCalledWith("json-formatter", "user", undefined);
    root.unmount();
    container.remove();
  });
});

