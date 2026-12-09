import fs from "node:fs";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

const scriptPath = fileURLToPath(import.meta.url);
const root = path.resolve(path.dirname(scriptPath), "..");
const allowed = new Set(["src/theme/tokens.css", "src/theme/monaco.ts", "src/theme/xterm.ts"]);
const colorPattern = /#[0-9a-f]{3,8}\b|\brgba?\s*\(/gi;

function filesUnder(directory) {
  const result = [];
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    if (["node_modules", "dist", "dist-electron", "build", "playwright-report", "test-results", "coverage", ".git"].includes(entry.name)) continue;
    const absolute = path.join(directory, entry.name);
    if (entry.isDirectory()) result.push(...filesUnder(absolute));
    else if (/\.(css|html|ts|tsx|js|jsx|mjs)$/.test(entry.name)) result.push(absolute);
  }
  return result;
}

export function findColorViolations(projectRoot = root) {
  const violations = [];
  for (const file of filesUnder(projectRoot)) {
    const relative = path.relative(projectRoot, file);
    if (allowed.has(relative.replaceAll("\\", "/"))) continue;
    const lines = fs.readFileSync(file, "utf8").split(/\r?\n/);
    lines.forEach((line, index) => { if (colorPattern.test(line)) violations.push(`${relative}:${index + 1}`); colorPattern.lastIndex = 0; });
  }
  return violations;
}

if (process.argv[1] && path.resolve(process.argv[1]) === scriptPath) {
  const violations = findColorViolations();
  if (violations.length) {
    console.error(`Hard-coded colors found outside theme files:\n${violations.join("\n")}`);
    process.exitCode = 1;
  } else {
    console.log("Color check passed: all colors are tokenized or in approved editor theme files.");
  }
}
