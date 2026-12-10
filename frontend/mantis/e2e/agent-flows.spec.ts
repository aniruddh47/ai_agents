import { expect, test, type Page } from "@playwright/test";

const now = new Date().toISOString();

async function installMockRoutes(page: Page): Promise<void> {
  let conversations = [{ conversation_id: "history-1", title: "Old chat", workspace_id: null, created_at: now, updated_at: now, messages: [] }];
  const tasks = new Map<string, string>();

  await page.route("**/api/v1/models", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ profiles: [
    { name: "general", model_id: "qwen/qwen3.8-27b", purpose: "general", approved: true },
    { name: "coding", model_id: "qwen/qwen3.8-27b", purpose: "coding", approved: true },
    { name: "reasoning", model_id: "openai/gpt-oss-20b", purpose: "reasoning", approved: true },
    { name: "planning", model_id: "openai/gpt-oss-20b", purpose: "planning", approved: true },
  ] }) }));
  await page.route("**/api/v1/models/test", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ status: "ok", model_used: "openai/gpt-oss-20b", content: "READY", latency_ms: 1 }) }));
  await page.route("**/api/v1/development/health", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ status: "ok", application: "Mantis", agent_id: "A06", model_id: "openai/gpt-oss-20b" }) }));
  await page.route("**/api/v1/development/conversations**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname.endsWith("/messages") || url.pathname.endsWith("/clear")) return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(conversations[0]) });
    const conversationId = url.pathname.split("/").at(-1) ?? "";
    if (request.method() === "GET" && conversationId && conversationId !== "conversations") {
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(conversations.find((item) => item.conversation_id === conversationId) ?? conversations[0]) });
    }
    if (request.method() === "GET") return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(conversations) });
    if (request.method() === "POST") {
      const created = { conversation_id: `history-${conversations.length + 1}`, title: "New conversation", workspace_id: null, created_at: now, updated_at: now, messages: [] };
      conversations = [created, ...conversations];
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(created) });
    }
    if (request.method() === "PATCH") {
      const id = url.pathname.split("/").at(-1) ?? "";
      const body = JSON.parse(request.postData() ?? "{}") as { title?: string };
      conversations = conversations.map((item) => item.conversation_id === id ? { ...item, title: body.title ?? item.title, updated_at: now } : item);
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(conversations.find((item) => item.conversation_id === id)) });
    }
    if (request.method() === "DELETE") {
      const id = url.pathname.split("/").at(-1) ?? "";
      conversations = conversations.filter((item) => item.conversation_id !== id);
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ status: "deleted", conversation_id: id }) });
    }
    return route.continue();
  });
  await page.route("**/api/v1/development/conversations/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const parts = url.pathname.split("/");
    const id = url.pathname.endsWith("/messages") || url.pathname.endsWith("/clear") ? parts.at(-2) ?? "" : parts.at(-1) ?? "";
    const item = conversations.find((conversation) => conversation.conversation_id === id) ?? conversations[0];
    if (url.pathname.endsWith("/messages") || url.pathname.endsWith("/clear")) {
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(item) });
    }
    if (request.method() === "GET") return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(item) });
    if (request.method() === "PATCH") {
      const body = JSON.parse(request.postData() ?? "{}") as { title?: string };
      conversations = conversations.map((conversation) => conversation.conversation_id === id ? { ...conversation, title: body.title ?? conversation.title, updated_at: now } : conversation);
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(conversations.find((conversation) => conversation.conversation_id === id)) });
    }
    if (request.method() === "DELETE") {
      conversations = conversations.filter((conversation) => conversation.conversation_id !== id);
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ status: "deleted", conversation_id: id }) });
    }
    return route.continue();
  });
  await page.route("**/api/v1/development/workspaces/open", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ workspace_id: "flow-ws", name: "flow-project", workspace_path: "C:/flow-project", files: [{ path: "main.py", kind: "file", size: 10 }] }) }));
  await page.route("**/api/v1/development/workspaces/flow-ws/files?*", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify([{ path: "main.py", kind: "file", size: 10 }]) }));
  await page.route("**/api/v1/development/workspaces/flow-ws/preview?*", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ path: "main.py", kind: "text", content: "print('ok')", language: "python", size: 11 }) }));
  await page.route("**/api/v1/development/workspaces/flow-ws/file?*", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ path: "main.py", content: "print('ok')", language: "python", size: 11 }) }));
  await page.route("**/api/v1/development/workspaces/flow-ws/git/**", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ is_repository: false, files: [], staged: [], changes: [], untracked: [], conflicts: [] }) }));
  await page.route("**/api/v1/development/agent/start", async (route) => {
    const body = JSON.parse(route.request().postData() ?? "{}") as { task_id: string; task: string };
    tasks.set(body.task_id, body.task);
    const status = body.task.includes("todo") ? "pending_plan" : "pending_command";
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({
      task_id: body.task_id,
      status,
      progress: ["Understanding request"],
      plan: status === "pending_plan" ? "1. Inspect the project\n2. Implement the todo CLI\n3. Verify the result" : "",
      changes: null,
      checklist: status === "pending_plan" ? [{ item: "Inspect the project", status: "pending" }] : [],
      pending_command: status === "pending_command" ? { command: ["python", "-m", "pytest"], cwd: "C:/flow-project", timeout_seconds: 30, approval_key: "mock" } : null,
      options: [],
      model_profile: "general",
    }) });
  });
  await page.route("**/api/v1/development/agent/*/events", (route) => route.fulfill({ status: 404, contentType: "application/json", body: JSON.stringify({ detail: "mock fallback" }) }));
  await page.route("**/api/v1/development/agent/**", async (route) => {
    const url = new URL(route.request().url());
    const parts = url.pathname.split("/");
    const action = parts.at(-1) ?? "";
    const taskId = action === "approve" || action === "reject"
      ? (parts.at(-2) === "plan" || parts.at(-2) === "command" ? parts.at(-3) ?? "" : parts.at(-2) ?? "")
      : action === "answer" || action === "events" ? parts.at(-2) ?? "" : action;
    const task = tasks.get(taskId) ?? "";
    if (parts.at(-1) === "events") return route.fulfill({ status: 404, contentType: "application/json", body: JSON.stringify({ detail: "mock fallback" }) });
    if (parts.at(-1) === "start" && route.request().method() === "POST") {
      const body = JSON.parse(route.request().postData() ?? "{}") as { task_id: string; task: string };
      tasks.set(body.task_id, body.task);
      const status = body.task.includes("todo") ? "pending_plan" : "pending_command";
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ task_id: body.task_id, status, progress: ["Understanding request"], plan: status === "pending_plan" ? "1. Inspect the project\n2. Implement the todo CLI\n3. Verify the result" : "", changes: null, checklist: status === "pending_plan" ? [{ item: "Inspect the project", status: "pending" }] : [], pending_command: status === "pending_command" ? { command: ["python", "-m", "pytest"], cwd: "C:/flow-project", timeout_seconds: 30, approval_key: "mock" } : null, options: [], model_profile: "general" }) });
    }
    if (route.request().method() === "GET") return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ task_id: taskId, status: task.includes("todo") ? "pending_plan" : "pending_command", progress: ["Understanding request"], plan: task.includes("todo") ? "1. Inspect the project" : "", changes: null, checklist: [], pending_command: task.includes("todo") ? null : { command: ["python", "-m", "pytest"], cwd: "C:/flow-project", timeout_seconds: 30, approval_key: "mock" }, options: [], model_profile: "general" }) });
    if (parts.at(-1) === "approve") return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ task_id: taskId, status: "completed", progress: ["Completed", task.includes("todo") ? "Plan approved" : "Command completed"], plan: "", changes: null, checklist: [], options: [], model_profile: "general" }) });
    return route.continue();
  });
}

async function openMockWorkspace(page: Page): Promise<void> {
  page.on("dialog", async (dialog) => dialog.type() === "prompt" ? dialog.accept("C:\\flow-project") : dialog.accept());
  await page.getByRole("button", { name: "File", exact: true }).click();
  await page.getByText("Open Folder...", { exact: true }).click();
  await expect(page.locator(".workspace-title")).toContainText("flow-project");
}

test("history supports rename, delete, and new chat", async ({ page }) => {
  await installMockRoutes(page);
  await page.goto("/");
  await page.getByTitle("Conversation history").click();
  await expect(page.locator(".history-popover")).toContainText("Old chat");
  const oldRow = page.locator(".history-row").filter({ hasText: "Old chat" });
  await oldRow.hover();
  await oldRow.getByTitle("Rename").click();
  await page.locator(".codex-title input").fill("Renamed chat");
  await page.locator(".codex-title input").press("Enter");
  await page.getByTitle("New chat").click();
  await page.getByTitle("Conversation history").click();
  await expect(page.locator(".history-popover")).toContainText("Renamed chat");
  const renamedRow = page.locator(".history-row").filter({ hasText: "Renamed chat" });
  await renamedRow.hover();
  await renamedRow.getByTitle("Delete").click();
  await page.getByTitle("Confirm delete").click();
  await expect(page.locator(".history-popover")).not.toContainText("Renamed chat");
});

test("plan approval pauses, then resumes the mock task", async ({ page }) => {
  await installMockRoutes(page);
  await page.goto("/");
  await openMockWorkspace(page);
  const composer = page.getByPlaceholder(/Message Mantis/);
  await composer.fill("build a todo CLI app");
  await composer.press("Enter");
  await expect(page.locator(".codex-plan")).toContainText("Inspect the project");
  await page.getByRole("button", { name: "Approve", exact: true }).click();
  await expect(page.locator(".assistant-activity")).toContainText("Plan approved");
});

test("command approval shows the exact command and resumes after Run", async ({ page }) => {
  await installMockRoutes(page);
  await page.goto("/");
  await openMockWorkspace(page);
  const composer = page.getByPlaceholder(/Message Mantis/);
  await composer.fill("run tests for this project");
  await composer.press("Enter");
  await expect(page.locator(".codex-command")).toContainText("python -m pytest");
  await page.getByRole("button", { name: "Run", exact: true }).last().click();
  await expect(page.locator(".assistant-activity")).toContainText("Command completed");
});
