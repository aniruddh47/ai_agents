import type * as Monaco from "monaco-editor";

let activeEditor: Monaco.editor.IStandaloneCodeEditor | null = null;

export function setActiveEditor(editor: Monaco.editor.IStandaloneCodeEditor | null): void {
  activeEditor = editor;
}

export function getActiveEditor(): Monaco.editor.IStandaloneCodeEditor | null {
  return activeEditor;
}
