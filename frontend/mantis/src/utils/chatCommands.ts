export type SlashCommand = "plan" | "explain" | "fix" | "test" | "review" | "new" | "clear";

const prefixes: Record<Exclude<SlashCommand, "new" | "clear">, string> = {
  plan: "Create a plan first for",
  explain: "Explain",
  fix: "Fix the problem in",
  test: "Write tests for",
  review: "Review",
};

export function parseSlashCommand(value: string): { command: SlashCommand; text: string } | null {
  const match = value.trim().match(/^\/(plan|explain|fix|test|review|new|clear)\s*(.*)$/i);
  return match ? { command: match[1].toLowerCase() as SlashCommand, text: match[2].trim() } : null;
}

export function expandSlashCommand(value: string): string {
  const parsed = parseSlashCommand(value);
  if (!parsed || parsed.command === "new" || parsed.command === "clear") return value.trim();
  return `${prefixes[parsed.command]} ${parsed.text || "the active file"}`.trim();
}

export function mentionQuery(value: string): string | null {
  return value.match(/(?:^|\s)@([^\s]*)$/)?.[1] ?? null;
}
