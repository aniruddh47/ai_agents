import { expect, test } from "@playwright/test";

const original = "def greet(name):\n    return f'Hello {name}'\n";
const proposed = "def greet(name):\n    if not name:\n        raise ValueError('name is required')\n    return f'Hello {name}'\n";

test("unified chat answers thanks and reviews an approved mock change", async ({ page }) => {
  let applied = false;
  await page.route("**/api/v1/models/test", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ status: "ok", model_used: "openai/gpt-oss-20b", content: "READY", latency_ms: 1 }) }));
  await page.route("**/api/v1/models", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ profiles: [{ name: "general", model_id: "qwen/qwen3.8-27b", purpose: "general", approved: true }, { name: "coding", model_id: "qwen/qwen3.8-27b", purpose: "coding", approved: true }, { name: "reasoning", model_id: "openai/gpt-oss-20b", purpose: "reasoning", approved: true }, { name: "planning", model_id: "openai/gpt-oss-20b", purpose: "planning", approved: true }] }) }));
  await page.route("**/api/v1/development/conversations**", async (route) => {
    if (route.request().method() === "GET") return route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ conversation_id: "mock-chat", title: "New conversation", workspace_id: null, created_at: new Date().toISOString(), updated_at: new Date().toISOString(), messages: [] }) });
  });
  await page.route("**/api/v1/development/conversations/*/messages", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ conversation_id: "mock-chat", title: "New conversation", workspace_id: null, created_at: new Date().toISOString(), updated_at: new Date().toISOString(), messages: [] }) }));
  await page.route("**/api/v1/development/chat", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ task_id: "chat-task", mode: "ask", answer: "You’re welcome — I’m ready to help.", model_used: "openai/gpt-oss-20b", context_files: [], usage: {}, latency_ms: 1, metadata: { intent: "chat" } }) }));
  await page.route("**/api/v1/development/workspaces/open", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ workspace_id: "ws-mock", name: "mock-project", workspace_path: "C:/mock-project", files: [{ path: "main.py", kind: "file", size: original.length }] }) }));
  await page.route("**/api/v1/development/workspaces/ws-mock/files*", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify([{ path: "main.py", kind: "file", size: applied ? proposed.length : original.length }]) }));
  await page.route("**/api/v1/development/workspaces/ws-mock/preview*", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ path: "main.py", kind: "text", content: applied ? proposed : original, language: "python", size: applied ? proposed.length : original.length }) }));
  await page.route("**/api/v1/development/workspaces/ws-mock/file?path=*", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ path: "main.py", content: applied ? proposed : original, language: "python", size: applied ? proposed.length : original.length }) }));
  await page.route("**/api/v1/development/agent/start", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ task_id: "edit-task", status: "running", progress: ["Understanding request"], plan: "", changes: null, checklist: [], options: [] }) }));
  await page.route("**/api/v1/development/agent/edit-task", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ task_id: "edit-task", status: applied ? "applied" : "pending_approval", progress: ["Reading main.py", "Edited main.py"], plan: "", changes: { change_set_id: "change-set", task_id: "edit-task", workspace_id: "ws-mock", instruction: "Add validation", summary: "Added validation", changes: [{ change_id: "change-1", path: "main.py", change_type: "modify", original_hash: null, proposed_content: proposed, explanation: "Validate the name", status: applied ? "applied" : "pending", validation_errors: [], validation_status: "valid", additions: 2, deletions: 0 }], model_used: "openai/gpt-oss-20b", usage: {}, latency_ms: 1, status: applied ? "applied" : "pending", checkpoint_id: applied ? "checkpoint-1" : null, validation_results: [], created_at: new Date().toISOString(), model_calls: 1, execution_time_ms: 1, progress: [] }, checklist: [], options: [] }) }));
  await page.route("**/api/v1/development/agent/edit-task/approve", (route) => { applied = true; return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ task_id: "edit-task", status: "applied", progress: ["Applied changes"], plan: "Added validation", changes: { change_set_id: "change-set", task_id: "edit-task", workspace_id: "ws-mock", instruction: "Add validation", summary: "Added validation", changes: [{ change_id: "change-1", path: "main.py", change_type: "modify", original_hash: null, proposed_content: proposed, explanation: "Validate the name", status: "applied", validation_errors: [], validation_status: "valid", additions: 2, deletions: 0 }], model_used: "openai/gpt-oss-20b", usage: {}, latency_ms: 1, status: "applied", checkpoint_id: "checkpoint-1", validation_results: [], created_at: new Date().toISOString(), model_calls: 1, execution_time_ms: 1, progress: [] }, checklist: [], options: [] }) }); });
  await page.route("**/api/v1/development/agent/edit-task/undo", (route) => { applied = false; return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ task_id: "edit-task", status: "rejected", progress: ["AI checkpoint restored"], plan: "", changes: null, checklist: [], options: [] }) }); });

  await page.goto("/");
  const composer = page.getByPlaceholder(/Message Mantis/);
  await composer.fill("thanks");
  await composer.press("Enter");
  await expect(page.locator(".markdown-message")).toContainText("You’re welcome");

  page.on("dialog", async (dialog) => dialog.type() === "prompt" ? dialog.accept("C:\\mock-project") : dialog.accept());
  await page.getByRole("button", { name: "File", exact: true }).click();
  await page.getByText("Open Folder...", { exact: true }).click();
  await expect(page.locator(".workspace-title")).toContainText("mock-project");
  await page.getByRole("button", { name: "main.py", exact: true }).click();
  await composer.fill("main.py me validation add karo");
  await composer.press("Enter");
  await expect(page.locator(".codex-changes")).toContainText("1 files changed");
  await expect(page.locator(".codex-diff")).toBeVisible();
  await page.getByRole("button", { name: "Keep", exact: true }).click();
  await expect(page.locator(".change-status")).toContainText("applied");
  await page.getByRole("button", { name: "Undo AI changes", exact: true }).click();
});
