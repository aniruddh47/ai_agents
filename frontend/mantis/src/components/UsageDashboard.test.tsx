// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { UsageDashboard } from "./UsageDashboard";

const { spending } = vi.hoisted(() => ({ spending: vi.fn() }));

vi.mock("../services/api", () => ({ api: { spending } }));

describe("UsageDashboard", () => {
  beforeEach(() => spending.mockResolvedValue({
    active_model_profile: "sonnet",
    connection_status: "configured",
    session_cost_usd: "0.0200",
    daily_cost_usd: "0.0200",
    total_cost_usd: "0.0200",
    limits_usd: { total: "0.50" },
    remaining_demo_budget_usd: "0.4800",
    estimated_remaining_purchased_credits_usd: "19.9800",
    input_tokens: 100,
    output_tokens: 20,
    total_tokens: 120,
    average_latency_ms: 40,
    total_requests: 1,
    successful_requests: 1,
    failed_requests: 0,
    model_usage: [],
    request_history: [],
    daily_usage: [],
  }));

  it("shows recorded token and budget data without making a model request", async () => {
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => { root.render(<UsageDashboard />); });
    await act(async () => { await Promise.resolve(); });
    act(() => { container.querySelector<HTMLButtonElement>("[aria-label='API usage and cost']")?.click(); });
    expect(container.textContent).toContain("Claude Sonnet");
    expect(container.textContent).toContain("120");
    expect(container.textContent).toContain("$0.4800 remaining");
    expect(spending).toHaveBeenCalledTimes(1);
    root.unmount();
  });
});
