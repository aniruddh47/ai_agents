// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";
import { activeExtensionProfile, createExtensionProfile, listExtensionProfiles, selectExtensionProfile } from "./api";

describe("local extension profiles", () => {
  beforeEach(() => {
    const values = new Map<string, string>();
    vi.stubGlobal("localStorage", { clear: () => values.clear(), getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) });
  });

  it("persists profiles and keeps each selected profile ID distinct", () => {
    const first = listExtensionProfiles()[0];
    expect(first.name).toBe("Personal");
    const second = createExtensionProfile("Work");
    expect(activeExtensionProfile()).toBe(second.id);
    expect(listExtensionProfiles()).toHaveLength(2);
    selectExtensionProfile(first.id);
    expect(activeExtensionProfile()).toBe(first.id);
    expect(second.id).not.toBe(first.id);
  });
});

