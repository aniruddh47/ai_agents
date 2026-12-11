import { describe, expect, it } from "vitest";
import { fuzzyMatch, rankFuzzy } from "./fuzzy";

describe("fuzzy search", () => {
  it("matches characters in order and ranks close matches first", () => {
    expect(fuzzyMatch("mnp", "src/main.py", "src/main.py")).not.toBeNull();
    expect(fuzzyMatch("mnp", "README.md", "README.md")).toBeNull();
    expect(rankFuzzy(["src/main.py", "src/middleware.py", "README.md"], "mnp", (item) => item)[0]).toBe("src/main.py");
  });
});
