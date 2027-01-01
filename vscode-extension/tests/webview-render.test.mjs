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
const { App, Markdown, ProposalCard, AgentPlanCard, ExecutionCard, ExecutionSummaryCard, TestWorkflowCard, TaskCard } = appModule.exports;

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

test("malformed proposal payload does not crash the proposal renderer", () => {
  const malformed = {
    change_set_id: "malformed-proposal", task_id: "malformed-task", workspace_id: "workspace", instruction: "Create a page",
    summary: undefined, status: "applied",
    changes: [{ path: "index.html", change_type: "create", proposed_content: "", additions: 1, deletions: 0, depends_on: undefined, status: "applied", validation_status: "valid", validation_errors: [] }],
  };
  const html = renderToStaticMarkup(React.createElement(ProposalCard, { proposal: malformed }));
  assert.match(html, /Changes applied/);
  assert.match(html, /index\.html/);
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

test("Approved plan replaces Start execution after a persisted execution exists", () => {
  const plan = {
    plan_id: "plan-started", task_id: "task-started", original_request: "Build a page", objective: "Build a page",
    scope: "workspace", constraints: [], assumptions: [], existing_files: [], proposed_files: ["index.html"],
    steps: [{ step_id: "step-1", order: 1, title: "Create page", description: "Create the page", expected_result: "A page exists", file_paths: ["index.html"], proposed_operation: "create", dependencies: [], risk: "low", status: "pending" }],
    status: "APPROVED_PENDING_EXECUTION", revision: 1, analysis_summary: "Offline plan", clarification_options: [], content_hash: "hash",
  };
  const execution = {
    execution_id: "execution-started", plan_id: "plan-started", execution_engine: "legacy", status: "WAITING_FOR_APPROVAL", current_step_id: "step-1", retry_count: 0, logs: [],
    steps: [{ step_id: "step-1", title: "Create page", status: "WAITING_FOR_APPROVAL", output_summary: "", affected_files: [] }],
  };
  const html = renderToStaticMarkup(React.createElement(AgentPlanCard, { plan, execution }));
  assert.doesNotMatch(html, /Start execution/);
  assert.match(html, /Execution started/);
  assert.match(html, /Follow the execution card below/);
});

test("Generated test workflow exposes separate continue and run approvals", () => {
  const waiting = renderToStaticMarkup(React.createElement(TestWorkflowCard, { workflow: { workflow_id: "wf-waiting", status: "agent_execution_active", message: "Test generation is waiting for the active Agent execution to finish." } }));
  assert.match(waiting, /Continue test generation/);
  assert.doesNotMatch(waiting, />Run tests</);
  const ready = renderToStaticMarkup(React.createElement(TestWorkflowCard, { workflow: { workflow_id: "wf-ready", status: "awaiting_test_approval" } }));
  assert.match(ready, /Run tests/);
});

test("One task card keeps plan steps, approvals, files, errors, and test state together", () => {
  const plan = {
    plan_id: "plan-task-card", task_id: "task-card", original_request: "Build the tracker", objective: "Build the tracker", scope: "workspace", constraints: [], assumptions: [], existing_files: [], proposed_files: ["a.py", "b.py"], status: "APPROVED_PENDING_EXECUTION", revision: 1, analysis_summary: "", clarification_options: [], content_hash: "hash",
    steps: Array.from({ length: 5 }, (_, index) => ({ step_id: `step-${index + 1}`, order: index + 1, title: `Step ${index + 1}`, description: "Do work", expected_result: "Evidence", file_paths: [], proposed_operation: "create", dependencies: [], risk: "low", status: "completed" })),
  };
  const execution = { execution_id: "execution-task-card", plan_id: "plan-task-card", execution_engine: "agent_loop", status: "FAILED", current_step_id: "step-1", retry_count: 0, logs: [], error: "pytest failed: assertion mismatch", steps: [{ step_id: "loop", title: "AgentLoop execution", status: "FAILED", output_summary: "", affected_files: ["a.py", "b.py"] }], commands: [{ command_id: "command-task-card", execution_id: "execution-task-card", step_id: "loop", tool_id: "project_tests", command: ["pytest", "-q"], cwd: "D:/tracker", expected_effects: "Runs tests", risk: "PROJECT_MUTATION", can_modify_files: true, timeout_seconds: 120, payload_hash: "a".repeat(64), approval_state: "PENDING", execution_state: "NOT_STARTED", stdout: "", stderr: "", output_truncated: false }] };
  const proposal = { change_set_id: "proposal-task-card", task_id: "proposal-task-card", workspace_id: "workspace", request_id: "execution-task-card", instruction: "Create files", summary: "Applied", status: "applied", changes: [{ path: "a.py", change_type: "create", additions: 4, deletions: 0, depends_on: [], status: "applied", validation_status: "valid", validation_errors: [] }, { path: "b.py", change_type: "create", additions: 6, deletions: 1, depends_on: [], status: "applied", validation_status: "valid", validation_errors: [] }] };
  const html = renderToStaticMarkup(React.createElement(TaskCard, { key: "plan-task-card", index: 0, plan, execution, proposals: [proposal], workflow: { workflow_id: "workflow-task-card", task_id: "task-card", status: "failed", failure_analysis: { root_cause: "assertion mismatch" } } }));
  assert.match(html, /Changed files/);
  assert.match(html, /a\.py/);
  assert.match(html, /\+4/);
  assert.match(html, /Open diff/);
  assert.match(html, /Undo/);
  assert.match(html, /Tests failed: assertion mismatch/);
  assert.match(html, /pytest -q/);
  assert.match(html, /D:\/tracker/);
  assert.match(html, /Approve/);
  assert.match(html, /Reject/);
  assert.match(html, /Step 5/);
  assert.doesNotMatch(html, /1 of 1 steps completed/);
  assert.doesNotMatch(html, /No files changed/);
});

test("Task card keeps Continue visible after execution completion", () => {
  const html = renderToStaticMarkup(React.createElement(TaskCard, { key: "waiting-task", index: 0, proposals: [], execution: { execution_id: "done", plan_id: "plan", status: "COMPLETED", steps: [{ step_id: "loop", title: "AgentLoop", status: "COMPLETED", output_summary: "", affected_files: [] }], logs: [], retry_count: 0 }, workflow: { workflow_id: "wf", task_id: "waiting-task", status: "agent_execution_active", message: "Test generation is waiting for the active Agent execution to finish." } }));
  assert.match(html, /Continue test generation/);
  assert.doesNotMatch(html, /no test command requested/);
});

test("Agent execution card renders persisted step state and controlled actions", () => {
  const execution = {
    execution_id: "execution-ui-123456", plan_id: "plan-ui", execution_engine: "agent_loop", status: "WAITING_FOR_APPROVAL", current_step_id: "step-2", retry_count: 0, logs: [],
    commands: [{ command_id: "command-ui", execution_id: "execution-ui-123456", step_id: "step-2", tool_id: "project_tests", command: ["npm", "test"], cwd: "D:/fixture", expected_effects: "May create test caches inside the workspace.", risk: "PROJECT_MUTATION", can_modify_files: true, timeout_seconds: 120, payload_hash: "a".repeat(64), approval_state: "PENDING", execution_state: "NOT_STARTED", stdout: "", stderr: "", output_truncated: false }],
    steps: [
      { step_id: "step-1", title: "Inspect", status: "COMPLETED", output_summary: "Reviewed authorized context.", affected_files: [] },
      { step_id: "step-2", title: "Prepare code", status: "WAITING_FOR_APPROVAL", output_summary: "", proposal_id: "proposal-1", affected_files: ["src/app.py"] },
    ],
  };
  const html = renderToStaticMarkup(React.createElement(ExecutionCard, { execution }));
  assert.match(html, /Agent execution/);
  assert.match(html, /Engine: agent_loop/);
  assert.match(html, /WAITING FOR APPROVAL/);
  assert.match(html, /1 of 2 steps completed/);
  assert.match(html, /Current step:/);
  assert.match(html, /Pause/);
  assert.match(html, /Cancel/);
  assert.match(html, /Tool approval/);
  assert.match(html, /npm test/);
  assert.match(html, /Approve/);
});

test("Execution summary reports applied files and never labels a running step completed", () => {
  const execution = {
    execution_id: "execution-summary", plan_id: "plan-ui", execution_engine: "agent_loop", status: "COMPLETED", current_step_id: "step-1", retry_count: 0, logs: [],
    steps: [{ step_id: "step-1", title: "Write files", status: "RUNNING", output_summary: "", affected_files: ["src/app.py"] }],
  };
  const proposal = {
    change_set_id: "proposal-summary", task_id: "task-summary", workspace_id: "workspace", request_id: "execution-summary", instruction: "Write files", summary: "Applied", status: "applied",
    changes: [{ path: "src/app.py", change_type: "modify", additions: 3, deletions: 1, depends_on: [], status: "applied", validation_status: "valid", validation_errors: [] }],
  };
  const html = renderToStaticMarkup(React.createElement(ExecutionCard, { execution }));
  assert.match(html, /RUNNING/);
  assert.doesNotMatch(html, /<span class="plan-status[^>]*>COMPLETED/);
  const summary = renderToStaticMarkup(React.createElement(ExecutionSummaryCard, { execution: { ...execution, status: "FAILED", steps: [{ ...execution.steps[0], status: "FAILED" }] }, proposals: [proposal] }));
  assert.match(summary, /Execution summary/);
  assert.match(summary, /src\/app\.py/);
  assert.match(summary, /\+3/);
  assert.match(summary, /−1/);
  assert.match(summary, /Open diff/);
  assert.match(summary, /Undo/);
  assert.match(summary, /no test command requested/);
});

test("Agent execution card gives provider waits a retry action", () => {
  const execution = {
    execution_id: "provider-wait", plan_id: "plan-ui", execution_engine: "agent_loop", status: "WAITING_FOR_PROVIDER", current_step_id: "step-1", retry_count: 0, logs: [],
    steps: [{ step_id: "step-1", title: "Ask provider", status: "WAITING_FOR_PROVIDER", output_summary: "", affected_files: [] }],
  };
  const html = renderToStaticMarkup(React.createElement(ExecutionCard, { execution }));
  assert.match(html, /temporarily unavailable/);
  assert.match(html, /Retry provider/);
  assert.match(html, /Cancel/);
});

test("Agent execution card renders an ask-user question and reply box", () => {
  const execution = {
    execution_id: "user-wait", plan_id: "plan-ui", execution_engine: "agent_loop", status: "WAITING_FOR_USER", question: "Which file should I change?", current_step_id: "step-1", retry_count: 0, logs: [],
    steps: [{ step_id: "step-1", title: "Clarify scope", status: "WAITING_FOR_USER", output_summary: "", affected_files: [] }],
  };
  const html = renderToStaticMarkup(React.createElement(ExecutionCard, { execution }));
  assert.match(html, /Which file should I change\?/);
  assert.match(html, /Answer the agent/);
  assert.match(html, /Send answer/);
});
