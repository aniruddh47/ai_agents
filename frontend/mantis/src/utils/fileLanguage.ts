export function fileLanguage(path: string): string {
  const extension = path.toLowerCase().split(".").pop() ?? "";
  return ({
    py: "python",
    js: "javascript",
    jsx: "javascript",
    ts: "typescript",
    tsx: "typescript",
    html: "html",
    css: "css",
    scss: "scss",
    json: "json",
    yaml: "yaml",
    yml: "yaml",
    xml: "xml",
    sql: "sql",
    md: "markdown",
    java: "java",
    kt: "kotlin",
    cpp: "cpp",
    cc: "cpp",
    c: "c",
    h: "cpp",
    hpp: "cpp",
    ps1: "powershell",
    txt: "plaintext",
  } as Record<string, string>)[extension] ?? "plaintext";
}
