import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

describe("product branding", () => {
  it("keeps the product and assistant names centralized", async () => {
    const brand = readFileSync(resolve(process.cwd(), "src/brand.ts"), "utf8");
    const app = readFileSync(resolve(process.cwd(), "src/App.tsx"), "utf8");
    expect(brand).toContain("APP_NAME");
    expect(brand).toContain("AGENT_NAME");
    expect(app).toContain("APP_NAME");
    expect(app).toContain("AGENT_NAME");
  });
});
