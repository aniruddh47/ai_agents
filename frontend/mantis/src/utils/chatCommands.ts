export type SlashCommand = "plan" | "explain" | "fix" | "test" | "review" | "refactor" | "debug" | "docs" | "architecture" | "search" | "duplicates" | "impact" | "next-edit" | "new" | "clear";

const prefixes: Record<Exclude<SlashCommand, "new" | "clear">, string> = {
  plan: "Create a plan first for",
  explain: "Explain",
  fix: "Fix the problem in",
  test: "Detect the test framework and configuration first, then draft appropriate unit or integration tests for",
  review: "Review the selected code or relevant project changes for concrete bugs, security risks, performance problems, and convention violations. Report severity, file and line references, evidence, confirmed findings versus potential risks, and a suggested fix. Do not claim unverified risks are confirmed. Review",
  refactor: "Refactor the selected code to improve readability, maintainability, or performance while preserving behavior. Explain the change and prepare it as an approval-reviewed diff. Refactor",
  debug: "Investigate the compiler/runtime error or terminal output, identify the likely root cause and affected file/lines, propose a targeted change as a diff, and verify it only after approval and successful checks. Debug",
  docs: "Generate or improve documentation for",
  architecture: "Explain the project architecture, key modules, dependencies, and request flows. Cite workspace files and lines. Focus on",
  search: "Search the project by meaning for",
  duplicates: "Find duplicated or highly similar implementations in the project. Report both file paths and line ranges, explain the similarity, and propose an approval-based refactor without removing code. Focus on",
  impact: "Analyze the impact of changing this symbol or component. Separate confirmed references from inferred relationships, identify dependent files and tests, and recommend checks to run. Analyze",
  "next-edit": "Based on my recent workspace changes, suggest related edits in other files. Explain each change and prepare reviewable diffs for approval. Inspect changed files and their dependents.",
};

export function parseSlashCommand(value: string): { command: SlashCommand; text: string } | null {
  const match = value.trim().match(/^\/(plan|explain|fix|test|review|refactor|debug|docs|architecture|search|duplicates|impact|next-edit|new|clear)\s*(.*)$/i);
  return match ? { command: match[1].toLowerCase() as SlashCommand, text: match[2].trim() } : null;
}

export function expandSlashCommand(value: string): string {
  const parsed = parseSlashCommand(value);
  if (!parsed || parsed.command === "new" || parsed.command === "clear") return value.trim();
  if (parsed.command === "next-edit") return `${prefixes[parsed.command]} ${parsed.text}`.trim();
  return `${prefixes[parsed.command]} ${parsed.text || "the active file"}`.trim();
}

export function mentionQuery(value: string): string | null {
  return value.match(/(?:^|\s)@([^\s]*)$/)?.[1] ?? null;
}

export function parseProjectSearchQuery(value: string): { query: string; folder: string; extension: string } {
  const readOption = (name: string) => {
    const match = value.match(new RegExp(`(?:^|\\s)--${name}(?:=|\\s+)(?:"([^"]+)"|'([^']+)'|([^\\s]+))`, "i"));
    return match?.[1] ?? match?.[2] ?? match?.[3] ?? "";
  };
  const folder = readOption("folder");
  const extension = readOption("ext");
  const query = value.replace(/(?:^|\s)--(?:folder|ext)(?:=|\s+)(?:"[^"]+"|'[^']+'|[^\s]+)/gi, " ").trim();
  return { query, folder, extension };
}
