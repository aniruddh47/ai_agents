import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import Module from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { transform } from "esbuild";
import { test } from "node:test";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const appPath = resolve(root, "webview/src/App.tsx");
const source = await readFile(appPath, "utf8");
const built = await transform(source, { loader: "tsx", format: "cjs", target: "node22" });
globalThis.acquireVsCodeApi = () => ({ postMessage: () => undefined });
const appModule = new Module(appPath);
appModule.filename = appPath;
appModule.paths = Module._nodeModulePaths(dirname(appPath));
appModule._compile(built.code, appPath);
const { App, Markdown, ProposalCard, AgentPlanCard, ExecutionCard, CodeQualityPanel } = appModule.exports;

const proposal = {
  change_set_id: "render-proposal", task_id: "render-task", workspace_id: "workspace", conversation_id: "conversation",
  instruction: "Create a small web page", summary: "Create the page files", status: "pending",
  changes: [
    { path: "index.html", change_type: "create", additions: 2, deletions: 0, depends_on: [], status: "pending", validation_status: "valid", validation_errors: [] },
    { path: "styles.css", change_type: "create", additions: 1, deletions: 0, depends_on: ["index.html"], status: "pending", validation_status: "valid", validation_errors: [] },
    { path: "script.js", change_type: "create", additions: 2, deletions: 0, depends_on: ["index.html", "styles.css"], status: "pending", validation_status: "valid", validation_errors: [] },
  ],
};

test("isolated Webview rendering produces one compact proposal heading and actionable dependency rows", () => {
  const html = renderToStaticMarkup(React.createElement(ProposalCard, { proposal }));
  assert.equal((html.match(/Proposed changes/g) ?? []).length, 1);
  assert.match(html, /3 files[^<]*\+5/);
  assert.match(html, /Accept All/);
  assert.match(html, /Reject All/);
  assert.match(html, /Requires index\.html/);
  assert.match(html, /Accept index\.html and styles\.css before accepting script\.js/);
  assert.match(html, /aria-label="Accept script\.js"/);
  assert.match(html, /aria-label="Reject script\.js"/);
  assert.match(html, /aria-label="Edit draft for script\.js"/);
});

test("code quality dashboard displays duplicate locations, similar functions, and safe import recommendations", () => {
  const scan = {
    workspace_id: "workspace", scanned_at: "2026-12-24T00:00:00Z", complete: true, files_scanned: 3,
    source_bytes_scanned: 2048, skipped_files: 0, duration_ms: 42,
    duplicate_blocks: [{ line_count: 8, token_count: 52, occurrences: [
      { path: "src/a.py", start_line: 10, end_line: 17 }, { path: "src/b.py", start_line: 22, end_line: 29 },
    ] }],
    similar_functions: [{ similarity: 0.91, functions: [
      { path: "src/a.ts", start_line: 5, end_line: 13, name: "normalizeA" },
      { path: "src/b.ts", start_line: 8, end_line: 16, name: "normalizeB" },
    ] }],
    unused_imports: [{ path: "src/main.js", line: 2, language: "javascript", module: "./helper.js", imported_name: "unused", local_name: "unused", recommendation: "Consider removing 'unused' from this import if the module has no required side effects." }],
    warnings: [],
  };
  const html = renderToStaticMarkup(React.createElement(CodeQualityPanel, { scan, loading: false, onScan() {}, onClose() {} }));
  assert.match(html, /Exact duplicate blocks/);
  assert.match(html, /src\/a\.py:10/);
  assert.match(html, /src\/b\.py:22/);
  assert.match(html, /normalizeA/);
  assert.match(html, /normalizeB/);
  assert.match(html, /unused/);
  assert.match(html, /Consider removing/);
});

test("applied Webview card separates dependency and status and reports accurate restore text", () => {
  const applied = { ...proposal, status: "applied", changes: proposal.changes.map((item) => ({ ...item, status: "applied" })) };
  const html = renderToStaticMarkup(React.createElement(ProposalCard, { proposal: applied }));
  assert.equal((html.match(/Changes applied/g) ?? []).length, 1);
  assert.match(html, /3 of 3 files applied[^<]*\+5/);
  assert.match(html, /class="proposal-dependencies">Requires index\.html<\/small><small class="proposal-state applied">Applied/);
  const undone = { ...applied, status: "undone" };
  assert.match(renderToStaticMarkup(React.createElement(ProposalCard, { proposal: undone })), /Original files restored\./);
  const partlyApplied = { ...proposal, changes: proposal.changes.map((item, index) => ({ ...item, status: index === 0 ? "applied" : "pending" })) };
  const partlyAppliedHtml = renderToStaticMarkup(React.createElement(ProposalCard, { proposal: partlyApplied }));
  assert.match(partlyAppliedHtml, /1 applied, 2 pending/);
  assert.match(partlyAppliedHtml, /Some changes applied/);
  const partlyUndone = { ...proposal, changes: proposal.changes.map((item, index) => ({ ...item, status: index === 0 ? "undone" : "pending" })) };
  assert.match(renderToStaticMarkup(React.createElement(ProposalCard, { proposal: partlyUndone })), /1 file reverted · 2 pending/);
});

test("isolated Webview shows simulation status and responsive sidebar layout rules", async () => {
  const html = renderToStaticMarkup(React.createElement(App));
  const css = await readFile(resolve(root, "webview/src/styles.css"), "utf8");
  assert.match(html, /MockProvider · simulated/);
  assert.match(html, /Offline simulation/);
  assert.match(css, /@media \(max-width: 360px\)/);
  assert.match(css, /@media \(min-width: 361px\) and \(max-width: 700px\)/);
  assert.match(css, /height: 100dvh/);
  assert.match(css, /\.composer-wrap \{ flex: 0 0 auto; \}/);
});

test("Markdown rendering escapes markup and allows only explicit safe links", () => {
  const html = renderToStaticMarkup(React.createElement(Markdown, {
    content: "# Safe heading\n\n<script>alert('x')</script>\n\n- **Important** `code`\n\n| Name | Status |\n| --- | --- |\n| Mantis | Ready |\n\n[Docs](https://example.com) [Unsafe](javascript:alert(1))",
  }));
  assert.match(html, /Safe heading/);
  assert.match(html, /&lt;script&gt;alert/);
  assert.match(html, /<strong>Important<\/strong>/);
  assert.match(html, /<code>code<\/code>/);
  assert.match(html, /<table>/);
  assert.match(html, /Mantis/);
  assert.match(html, /href="https:\/\/example\.com"/);
  assert.doesNotMatch(html, /href="javascript:/);
});

test("Agent plan modification uses an inline accessible editor instead of a browser prompt", () => {
  const plan = {
    plan_id: "plan-ui", task_id: "task-ui", original_request: "Build a page", objective: "Build a page",
    scope: "workspace", constraints: [], assumptions: [], existing_files: [], proposed_files: ["index.html"],
    steps: [{ step_id: "step-1", order: 1, title: "Create page", description: "Create the page", expected_result: "A page exists", file_paths: ["index.html"], proposed_operation: "create", dependencies: [], risk: "low", status: "pending" }],
    status: "AWAITING_APPROVAL", revision: 1, analysis_summary: "Offline plan", clarification_options: [], content_hash: "hash",
  };
  const html = renderToStaticMarkup(React.createElement(AgentPlanCard, { plan }));
  assert.match(html, /Modify/);
  assert.match(html, /Planning only/);
  assert.doesNotMatch(html, /window\.prompt/);
});

test("Agent execution card renders persisted step state and controlled actions", () => {
  const execution = {
    execution_id: "execution-ui-123456", plan_id: "plan-ui", status: "WAITING_FOR_APPROVAL", current_step_id: "step-2", retry_count: 0, logs: [],
    commands: [{ command_id: "command-ui", execution_id: "execution-ui-123456", step_id: "step-2", tool_id: "project_tests", command: ["npm", "test"], cwd: "D:/fixture", expected_effects: "May create test caches inside the workspace.", risk: "PROJECT_MUTATION", can_modify_files: true, timeout_seconds: 120, payload_hash: "a".repeat(64), approval_state: "PENDING", execution_state: "NOT_STARTED", stdout: "stdout-marker", stderr: "stderr-marker", output_truncated: false }],
    steps: [
      { step_id: "step-1", title: "Inspect", status: "COMPLETED", output_summary: "Reviewed authorized context.", affected_files: [] },
      { step_id: "step-2", title: "Prepare code", status: "WAITING_FOR_APPROVAL", output_summary: "", proposal_id: "proposal-1", affected_files: ["src/app.py"] },
    ],
  };
  const html = renderToStaticMarkup(React.createElement(ExecutionCard, { execution }));
  assert.match(html, /Agent execution/);
  assert.match(html, /WAITING FOR APPROVAL/);
  assert.match(html, /1 of 2 steps completed/);
  assert.match(html, /Current step:/);
  assert.match(html, /Pause/);
  assert.match(html, /Cancel/);
  assert.match(html, /Tool approval/);
  assert.match(html, /npm test/);
  assert.match(html, /Approve/);
  assert.match(html, /stdout/);
  assert.match(html, /stdout-marker/);
  assert.match(html, /stderr/);
  assert.match(html, /stderr-marker/);
});
