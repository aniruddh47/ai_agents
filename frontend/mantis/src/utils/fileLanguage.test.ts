import { describe, expect, it } from "vitest";
import { fileLanguage } from "./fileLanguage";

describe("fileLanguage", () => {
  it("maps common source files", () => {
    expect(fileLanguage("src/App.tsx")).toBe("typescript");
    expect(fileLanguage("backend/main.py")).toBe("python");
  });

  it("uses plaintext for unknown extensions", () => {
    expect(fileLanguage("notes.custom")).toBe("plaintext");
  });

  it("maps supported editor file types", () => {
    expect(fileLanguage("styles.scss")).toBe("scss");
    expect(fileLanguage("settings.xml")).toBe("xml");
    expect(fileLanguage("script.ps1")).toBe("powershell");
    expect(fileLanguage("Main.java")).toBe("java");
    expect(fileLanguage("Dockerfile")).toBe("dockerfile");
    expect(fileLanguage("scripts/check.sh")).toBe("shell");
    expect(fileLanguage("src/main.go")).toBe("go");
    expect(fileLanguage("src/main.rs")).toBe("rust");
    expect(fileLanguage("pyproject.toml")).toBe("ini");
  });
});
