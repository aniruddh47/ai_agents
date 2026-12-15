import { describe, expect, it } from "vitest";
import { expandSlashCommand, mentionQuery, parseProjectSearchQuery, parseSlashCommand } from "./chatCommands";

describe("unified chat commands", () => {
  it("parses slash commands and expands their intent", () => {
    expect(parseSlashCommand("/plan improve the parser")).toEqual({ command: "plan", text: "improve the parser" });
    expect(expandSlashCommand("/test main.py")).toContain("draft appropriate unit or integration tests for main.py");
    expect(expandSlashCommand("/explain")).toBe("Explain the active file");
    expect(expandSlashCommand("/refactor active selection")).toContain("approval-reviewed diff. Refactor active selection");
    expect(expandSlashCommand("/debug terminal output")).toContain("targeted change as a diff");
    expect(expandSlashCommand("/architecture authentication flow")).toContain("Explain the project architecture");
    expect(expandSlashCommand("/next-edit")).toContain("suggest related edits");
  });

  it("extracts an @ mention only at the end of the composer", () => {
    expect(mentionQuery("please inspect @main.py")).toBe("main.py");
    expect(mentionQuery("@src/" )).toBe("src/");
    expect(mentionQuery("email me @example.com now")).toBeNull();
  });

  it("parses project search folder and extension filters", () => {
    expect(parseProjectSearchQuery('authentication flow --folder "src/auth" --ext tsx')).toEqual({ query: "authentication flow", folder: "src/auth", extension: "tsx" });
  });
});
