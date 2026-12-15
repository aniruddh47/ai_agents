// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { githubApi } from "./api";

afterEach(() => vi.unstubAllGlobals());

describe("session recovery", () => {
  it("renews a stale local token and retries GitHub requests once", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ token: "old-token" }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "Development session authentication required" }), { status: 401 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ token: "new-token" }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ configured: true, connected: false, username: "" }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const account = await githubApi.account();

    expect(account.connected).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(new Headers(fetchMock.mock.calls[1][1]?.headers).get("X-Development-Token")).toBe("old-token");
    expect(new Headers(fetchMock.mock.calls[3][1]?.headers).get("X-Development-Token")).toBe("new-token");
  });
});
