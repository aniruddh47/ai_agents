import { describe, expect, it } from "vitest";
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

describe("Phase 10 color tokens", () => {
  it("keeps the required palette in the token file", () => {
    const tokens = readFileSync(resolve(process.cwd(), "src/theme/tokens.css"), "utf8");
    expect(tokens).toContain("--white:");
    expect(tokens).toContain("--seashell:");
    expect(tokens).toContain("--ink:");
    expect(existsSync(resolve(process.cwd(), "scripts/check-colors.mjs"))).toBe(true);
  });
});
