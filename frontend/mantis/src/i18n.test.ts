import { describe, expect, it } from "vitest";
import { t } from "./i18n";

describe("i18n", () => {
  it("returns centralized English strings and falls back to the key", () => {
    expect(t("productivity.title")).toBe("Productivity");
    expect(t("missing.key")).toBe("missing.key");
  });
});
