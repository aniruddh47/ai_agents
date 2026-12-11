export function fileLanguage(path: string): string {
  const fileName = path.replace(/\\/g, "/").split("/").pop()?.toLowerCase() ?? "";
  if (fileName === "dockerfile") return "dockerfile";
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
    sh: "shell",
    bash: "shell",
    go: "go",
    rs: "rust",
    toml: "ini",
    txt: "plaintext",
  } as Record<string, string>)[extension] ?? "plaintext";
}
