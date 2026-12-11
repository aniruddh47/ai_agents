import type * as Monaco from "monaco-editor";

export function registerMantisMonacoTheme(monaco: typeof Monaco): void {
  monaco.editor.defineTheme("mantis-white", {
    base: "vs",
    inherit: false,
    colors: {
      "editor.background": "#FFFFFF",
      "editor.foreground": "#1F1F1F",
      "editorGutter.background": "#FFFFFF",
      "editorLineNumber.foreground": "#A0A0A0",
      "editorLineNumber.activeForeground": "#6B6B6B",
      "editor.lineHighlightBackground": "#F5F5F5",
      "editor.selectionBackground": "#EDEDED",
      "editor.inactiveSelectionBackground": "#EDEDED",
      "editorIndentGuide.background1": "#E6E6E6",
      "editorIndentGuide.activeBackground1": "#A0A0A0",
      "editorWhitespace.foreground": "#E6E6E6",
      "editorCursor.foreground": "#1F1F1F",
      "editorWidget.background": "#FFFFFF",
      "editorWidget.border": "#E6E6E6",
      "editorSuggestWidget.selectedBackground": "#EDEDED",
      "diffEditor.insertedTextBackground": "#EAF6EA",
      "diffEditor.removedTextBackground": "#FCEBEA",
      "diffEditor.insertedLineBackground": "#EAF6EA",
      "diffEditor.removedLineBackground": "#FCEBEA",
    },
    rules: [
      { token: "comment", foreground: "#6B6B6B" },
      { token: "string", foreground: "#4F5F52" },
      { token: "number", foreground: "#5D5A4A" },
      { token: "keyword", foreground: "#4D4D4D", fontStyle: "bold" },
      { token: "type", foreground: "#4F5F60" },
    ],
  });
}
