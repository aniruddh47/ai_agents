export type Locale = "en";

const strings: Record<Locale, Record<string, string>> = {
  en: {
    "productivity.title": "Productivity",
    "help.title": "Help & diagnostics",
    "workspace.trust": "Trust this workspace for local file operations?",
  },
};

export function t(key: string, locale: Locale = "en"): string {
  return strings[locale][key] ?? key;
}
