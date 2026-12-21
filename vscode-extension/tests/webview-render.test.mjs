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
const { App, ProposalCard } = appModule.exports;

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
