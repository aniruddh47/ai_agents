import type * as Monaco from "monaco-editor";

export function registerMantisMonacoTheme(monaco: typeof Monaco): void {
  monaco.editor.defineTheme("mantis-seashell", {
    base: "vs",
    inherit: false,
    colors: {
      "editor.background": "#FFFFFF",
      "editor.foreground": "#2E2926",
      "editorGutter.background": "#FFFFFF",
      "editorLineNumber.foreground": "#A99D94",
      "editorLineNumber.activeForeground": "#6F645D",
      "editor.lineHighlightBackground": "#FFF5EE",
      "editor.selectionBackground": "#F3E6DC",
      "editor.inactiveSelectionBackground": "#F3E6DC",
      "editorIndentGuide.background1": "#EADCCF",
      "editorIndentGuide.activeBackground1": "#A99D94",
      "editorWhitespace.foreground": "#EADCCF",
      "editorCursor.foreground": "#2E2926",
      "editorWidget.background": "#FFFFFF",
      "editorWidget.border": "#EADCCF",
      "editorSuggestWidget.selectedBackground": "#F3E6DC",
      "diffEditor.insertedTextBackground": "#EEF7EC",
      "diffEditor.removedTextBackground": "#FBEAE6",
      "diffEditor.insertedLineBackground": "#EEF7EC",
      "diffEditor.removedLineBackground": "#FBEAE6",
    },
    rules: [
      { token: "comment", foreground: "#8A7C72" },
      { token: "string", foreground: "#72594B" },
      { token: "number", foreground: "#7C684A" },
      { token: "keyword", foreground: "#5E4D67" },
      { token: "type", foreground: "#52666B" },
    ],
  });
}
