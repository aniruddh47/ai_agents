import { describe, expect, it, vi } from "vitest";
import { isRunnablePath, reorderTerminalTabs, terminalRunCommand, terminalSocketUrl } from "./terminalTabs";

describe("terminal tab transport", () => {
  it("builds a shell-scoped WebSocket URL", () => {
    vi.stubGlobal("window", { location: { protocol: "http:", origin: "http://127.0.0.1:5173" } });
    expect(terminalSocketUrl("workspace-1", "cmd")).toBe("ws://127.0.0.1:5173/api/v1/development/workspaces/workspace-1/terminal?shell=cmd");
  });

  it("reorders terminal tabs without mutating the original list", () => {
    const tabs = [
      { id: "one", name: "PowerShell", shell: "powershell" as const },
      { id: "two", name: "Command Prompt", shell: "cmd" as const },
    ];
    expect(reorderTerminalTabs(tabs, "two", "one").map((tab) => tab.id)).toEqual(["two", "one"]);
    expect(tabs.map((tab) => tab.id)).toEqual(["one", "two"]);
  });

  it("builds a shell-safe command for the integrated terminal", () => {
    expect(terminalRunCommand("main.py", "powershell")).toBe("python -u 'main.py'");
    expect(terminalRunCommand("src/app.js", "cmd")).toBe('node "src/app.js"');
    expect(terminalRunCommand("src/main.go", "powershell")).toBe("go run 'src/main.go'");
    expect(terminalRunCommand("Calculator.java", "powershell")).toBe("java 'Calculator.java'");
    expect(terminalRunCommand("index.html", "powershell")).toBe("Start-Process 'index.html'");
  });

  it("allows common source runtimes but not preview-only files", () => {
    expect(isRunnablePath("src/main.cpp")).toBe(true);
    expect(isRunnablePath("src/app.tsx")).toBe(true);
    expect(isRunnablePath("index.html")).toBe(true);
    expect(isRunnablePath("styles.css")).toBe(false);
    expect(isRunnablePath("data.json")).toBe(false);
  });
});
