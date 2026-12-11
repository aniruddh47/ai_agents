import { describe, expect, it } from "vitest";
import { expandSlashCommand, mentionQuery, parseSlashCommand } from "./chatCommands";

describe("unified chat commands", () => {
  it("parses slash commands and expands their intent", () => {
    expect(parseSlashCommand("/plan improve the parser")).toEqual({ command: "plan", text: "improve the parser" });
    expect(expandSlashCommand("/test main.py")).toBe("Write tests for main.py");
    expect(expandSlashCommand("/explain")).toBe("Explain the active file");
  });

  it("extracts an @ mention only at the end of the composer", () => {
    expect(mentionQuery("please inspect @main.py")).toBe("main.py");
    expect(mentionQuery("@src/" )).toBe("src/");
    expect(mentionQuery("email me @example.com now")).toBeNull();
  });
});
