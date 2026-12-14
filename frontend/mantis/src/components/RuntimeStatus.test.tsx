// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RuntimeStatus } from "./RuntimeStatus";

const { health, checkModelHealth } = vi.hoisted(() => ({ health: vi.fn(), checkModelHealth: vi.fn() }));

vi.mock("../services/api", () => ({
  api: { health },
  checkModelHealth,
}));

describe("RuntimeStatus", () => {
  beforeEach(() => {
    health.mockResolvedValue({ status: "ok" });
    checkModelHealth.mockResolvedValue({ status: "ok", latencyMs: 12 });
  });

  it("shows separate frontend, backend, and API states", () => {
    const container = document.createElement("div");
    const root = createRoot(container);
    act(() => { root.render(<RuntimeStatus />); });
    act(() => { container.querySelector<HTMLButtonElement>("[aria-label='System status']")?.click(); });
    expect(container.textContent).toContain("Frontend");
    expect(container.textContent).toContain("Backend");
    expect(container.textContent).toContain("Model API");
    expect(container.querySelector(".runtime-status-refresh")?.textContent).toContain("Check API and refresh");
    root.unmount();
  });
});
