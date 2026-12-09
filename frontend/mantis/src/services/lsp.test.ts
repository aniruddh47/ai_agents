import { describe, expect, it } from "vitest";
import { diagnosticsToMarkers, toFileUri } from "./lsp";

describe("LSP client helpers", () => {
  it("creates workspace-scoped Windows file URIs", () => {
    expect(toFileUri("D:\\projects\\demo", "src\\main.py")).toBe("file:///D%3A/projects/demo/src/main.py");
  });

  it("converts zero-based LSP diagnostics to Monaco markers", () => {
    const markers = diagnosticsToMarkers([{ range: { start: { line: 1, character: 2 }, end: { line: 1, character: 3 } }, message: "invalid syntax", severity: 1 }]);
    expect(markers[0]).toMatchObject({ startLineNumber: 2, startColumn: 3, endLineNumber: 2, endColumn: 4, message: "invalid syntax" });
  });
});
