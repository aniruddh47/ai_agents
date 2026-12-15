import { expect, test } from "@playwright/test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

let projectRoot = "";
let mainFile = "";
const browserDiagnostics = new WeakMap<import("@playwright/test").Page, string[]>();

async function openProject(page: import("@playwright/test").Page, root: string): Promise<void> {
  const acceptWorkspaceDialogs = async (dialog: import("@playwright/test").Dialog) => {
    if (dialog.type() === "confirm") await dialog.accept();
    else { expect(dialog.type()).toBe("prompt"); await dialog.accept(root); }
  };
  page.on("dialog", acceptWorkspaceDialogs);
  const response = page.waitForResponse((item) => item.url().includes("/development/workspaces/open"));
  await page.getByRole("button", { name: "File", exact: true }).click();
  await page.getByText("Open Folder...", { exact: true }).click();
  await expect((await response).status()).toBe(200);
  await expect(page.locator(".workspace-title")).toContainText(path.basename(root));
  page.off("dialog", acceptWorkspaceDialogs);
}

test.beforeEach(async ({ page }, testInfo) => {
  projectRoot = fs.mkdtempSync(path.join(os.tmpdir(), `mantis-browser-${testInfo.workerIndex}-`));
  fs.mkdirSync(path.join(projectRoot, "src"));
  mainFile = path.join(projectRoot, "main.py");
  fs.writeFileSync(mainFile, "def greet(name):\n    return f'Hello {name}'\n\nprint(greet('Mantis'))\n", "utf8");
  fs.writeFileSync(path.join(projectRoot, "src", "helper.js"), "export const answer = 42;\n", "utf8");
  fs.writeFileSync(path.join(projectRoot, "README.md"), "# Browser test project\n", "utf8");
  fs.writeFileSync(path.join(projectRoot, "requirements.txt"), "fastapi==0.115.6\n", "utf8");
  await page.goto("/");
  const diagnostics: string[] = [];
  browserDiagnostics.set(page, diagnostics);
  page.on("console", (message) => { if (message.type() === "error") diagnostics.push(`console: ${message.text()}`); });
  page.on("pageerror", (error) => diagnostics.push(`pageerror: ${error.message}`));
  page.on("requestfailed", (request) => diagnostics.push(`requestfailed: ${request.url()} ${request.failure()?.errorText ?? "unknown"}`));
  page.on("response", (response) => { if (response.status() >= 400) diagnostics.push(`response: ${response.status()} ${response.url()}`); });
  await expect(page.locator(".app-shell")).toBeVisible();
});

test.afterEach(async ({ page }, testInfo) => {
  const rootToRemove = projectRoot;
  if (testInfo.status !== testInfo.expectedStatus) {
    await testInfo.attach("browser-diagnostics", { body: (browserDiagnostics.get(page) ?? []).join("\n") || "none", contentType: "text/plain" });
  }
  if (await page.locator(".workspace-title").count() && (await page.locator(".workspace-title").innerText()) !== "No workspace") {
    await page.getByRole("button", { name: "File", exact: true }).click();
    await page.getByText("Close Folder", { exact: true }).click();
    await page.waitForTimeout(500);
  }
  void fs.promises.rm(rootToRemove, { recursive: true, force: true, maxRetries: 10, retryDelay: 250 }).catch(() => undefined);
});

test("workspace, explorer CRUD, editor save, search, recent and close work in the browser", async ({ page }) => {
  await openProject(page, projectRoot);
  await expect(page.getByRole("button", { name: "main.py" })).toBeVisible();
  await page.getByRole("button", { name: "main.py" }).click();
  await expect(page.locator(".monaco-editor")).toBeVisible();

  const editor = page.locator(".monaco-editor");
  await editor.click({ position: { x: 300, y: 100 } });
  await page.keyboard.press("Control+A");
  await page.keyboard.type("print('BROWSER_EDIT')");
  await expect(page.locator(".view-lines")).toContainText("BROWSER_EDIT");
  await page.waitForTimeout(250);
  const saveButton = page.locator('button[title="Save file"]');
  await expect(saveButton).toBeEnabled();
  await saveButton.click();
  await expect.poll(() => fs.readFileSync(mainFile, "utf8")).toContain("BROWSER_EDIT");

  page.once("dialog", async (dialog) => await dialog.accept("src/new.py"));
  await page.locator('button[title="New file"]').click();
  await expect(page.locator('button.file-row[title="src/new.py"]')).toBeVisible();
  expect(fs.existsSync(path.join(projectRoot, "src", "new.py"))).toBe(true);

  page.once("dialog", async (dialog) => await dialog.accept("docs"));
  await page.locator('button[title="New folder"]').click();
  await expect.poll(() => fs.existsSync(path.join(projectRoot, "docs"))).toBe(true);

  const renameHandler = async (dialog: import("@playwright/test").Dialog) => {
    await dialog.accept(dialog.message().includes("Type rename or delete") ? "rename" : "renamed.py");
  };
  page.on("dialog", renameHandler);
  await page.locator('button.file-row[title="src/new.py"]').click({ button: "right" });
  await expect(page.locator('button.file-row[title="src/renamed.py"]')).toBeVisible();
  page.off("dialog", renameHandler);
  expect(fs.existsSync(path.join(projectRoot, "src", "renamed.py"))).toBe(true);

  await page.locator('button[title="Search"]').click();
  const searchInput = page.locator('input[placeholder="Search workspace"]').first();
  await searchInput.fill("BROWSER_EDIT");
  await searchInput.press("Enter");
  await expect(page.locator(".search-results button").filter({ hasText: "main.py" })).toBeVisible();

  await page.getByRole("button", { name: "File", exact: true }).click();
  await page.getByText("Close Folder", { exact: true }).click();
  await expect(page.locator(".workspace-title")).toContainText("Welcome");

  await openProject(page, projectRoot);
  await expect(page.locator(".workspace-title")).toContainText(path.basename(projectRoot));
});

test("terminal connects over WebSocket and settings controls update", async ({ page }) => {
  await openProject(page, projectRoot);
  await expect(page.locator(".terminal-host")).toBeVisible();
  await page.waitForTimeout(750);
  await page.locator(".terminal-host").click({ position: { x: 240, y: 100 } });
  await page.keyboard.type("echo hi");
  await page.keyboard.press("Enter");
  await expect.poll(async () => {
    const lines = (await page.locator(".terminal-host").innerText()).split(/\r?\n/).map((line) => line.trim());
    return lines.filter((line) => line === "hi").length;
  }, { timeout: 15_000 }).toBe(1);

  await page.locator('button[title="Settings"]').click();
  const fontSize = page.locator('.settings-card').first().locator('.settings-control input[type="number"]');
  await fontSize.fill("16");
  await expect(fontSize).toHaveValue("16");
  const wordWrap = page.locator('.settings-card').first().locator('.settings-control select').nth(1);
  await wordWrap.selectOption("off");
  await expect(wordWrap).toHaveValue("off");
});

test("source control and no-workspace assistant controls are visible and truthful", async ({ page }) => {
  await expect(page.getByText("No workspace", { exact: true })).toBeVisible();
  await page.locator('button[title="Source control"]').click();
  await expect(page.getByText("Open a workspace to inspect Git.")).toBeVisible();
  await page.locator('button[title="AI assistant"]').click();
  await expect(page.getByText("GPT-OSS 20B").last()).toBeVisible();
  await expect(page.getByRole("button", { name: /agent/i })).toBeEnabled();
  await page.getByRole("button", { name: /agent/i }).click();
  await expect(page.getByText("The agent reads your code, stages edits, and waits for your approval before anything is written.")).toBeVisible();
});

test("source control stages, commits, and displays history", async ({ page }) => {
  execFileSync("git", ["init", "-q", "-b", "main"], { cwd: projectRoot });
  execFileSync("git", ["config", "user.email", "test@example.invalid"], { cwd: projectRoot });
  execFileSync("git", ["config", "user.name", "Mantis Test"], { cwd: projectRoot });
  execFileSync("git", ["add", "main.py"], { cwd: projectRoot });
  execFileSync("git", ["commit", "-qm", "initial"], { cwd: projectRoot });
  fs.writeFileSync(mainFile, "print('SOURCE_CONTROL_CHANGE')\n", "utf8");
  await openProject(page, projectRoot);
  await page.locator('button[title="Source control"]').click();
  await expect(page.locator('.git-file-row button[title="Open file and show diff"]', { hasText: "main.py" })).toBeVisible();
  const stageResponse = page.waitForResponse((response) => response.url().includes("/git/stage"));
  await page.getByTestId("stage-file").first().click();
  await expect((await stageResponse).status()).toBe(200);
  await expect(page.locator(".git-group-heading").filter({ hasText: "Staged Changes" })).toBeVisible();
  await page.locator('textarea[aria-label="Commit message"]').fill("source control test");
  const commitButton = page.getByRole("button", { name: "Commit", exact: true });
  await expect(commitButton).toBeEnabled();
  await commitButton.click();
  await expect.poll(() => execFileSync("git", ["log", "-1", "--pretty=%s"], { cwd: projectRoot, encoding: "utf8" }).trim()).toBe("source control test");
  await page.getByRole("button", { name: /Load history/i }).click();
  await expect(page.getByText("source control test", { exact: true })).toBeVisible();
});

test("quick open, command palette, and dirty tab decisions work", async ({ page }) => {
  await openProject(page, projectRoot);
  await page.getByRole("button", { name: "main.py", exact: true }).click();
  await page.keyboard.press("Control+P");
  await expect(page.getByRole("dialog", { name: "Quick Open" })).toBeVisible();
  await page.getByRole("dialog", { name: "Quick Open" }).locator("input").fill("main.py");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Control+Shift+P");
  await expect(page.getByRole("dialog", { name: "Command Palette" })).toBeVisible();
  await page.keyboard.press("Escape");
  await page.locator(".monaco-editor").click({ position: { x: 300, y: 100 } });
  await page.keyboard.type("# dirty");
  await page.getByLabel("Close main.py").click();
  await expect(page.getByRole("dialog", { name: "Unsaved changes" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Cancel" })).toBeVisible();
  await page.getByRole("button", { name: "Cancel" }).click();
});

test("rapid editor switching and disposal stays free of Monaco lifecycle errors", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  page.on("pageerror", (error) => errors.push(error.message));
  await openProject(page, projectRoot);
  await page.locator(".folder-row").filter({ hasText: "src" }).click();
  for (let index = 0; index < 2; index += 1) {
    await page.locator('.file-row[title="main.py"]').click();
    await page.locator('.file-row[title="src/helper.js"]').click();
    await page.locator('.editor-tab button[title="main.py"]').click();
    await page.getByLabel("Close src/helper.js").click();
    await page.locator('.file-row[title="src/helper.js"]').click();
  }
  expect(errors).toEqual([]);
});

test("productivity panel exposes templates, dependencies, TODOs, and compare", async ({ page }) => {
  await openProject(page, projectRoot);
  await page.locator('button[title="Productivity"]').click();
  await expect(page.getByText("Python CLI", { exact: true })).toBeVisible();
  await expect(page.getByText("React + Vite", { exact: true })).toBeVisible();
  await page.locator(".productivity-tabs button").nth(1).click();
  await expect(page.getByText("requirements.txt", { exact: true })).toBeVisible();
  await page.locator(".productivity-tabs button").nth(2).click();
  await expect(page.getByText("No TODO or FIXME markers found.", { exact: true })).toBeVisible();
  await page.locator(".productivity-tabs button").nth(4).click();
  await expect(page.getByRole("combobox", { name: "First file" })).toBeVisible();
});
