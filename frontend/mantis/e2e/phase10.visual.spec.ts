import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const screenshots = path.join(process.cwd(), "e2e", "__screenshots__");

test("captures the redesigned welcome, assistant, editor, git, and command surfaces", async ({ page }) => {
  fs.mkdirSync(screenshots, { recursive: true });
  const projectRoot = fs.mkdtempSync(path.join(process.cwd(), "phase10-screenshot-project-"));
  fs.writeFileSync(path.join(projectRoot, "main.py"), "def greet():\n    return 'hello'\n", "utf8");
  try {
    await page.goto("/");
    await expect(page.locator(".app-shell")).toBeVisible();
    await page.screenshot({ path: path.join(screenshots, "welcome.png") });

    await expect(page.locator(".assistant-panel")).toBeVisible();
    await page.screenshot({ path: path.join(screenshots, "assistant.png") });

    page.on("dialog", async (dialog) => {
      if (dialog.type() === "prompt") await dialog.accept(projectRoot);
      else await dialog.accept();
    });
    await page.getByRole("button", { name: "File", exact: true }).click();
    await page.getByText("Open Folder...", { exact: true }).click();
    await expect(page.locator(".workspace-title")).toHaveText(path.basename(projectRoot));
    await page.getByRole("button", { name: "main.py", exact: true }).click();
    await expect(page.locator(".monaco-editor")).toBeVisible();
    await page.screenshot({ path: path.join(screenshots, "editor.png") });

    await page.locator('button[title="Source control"]').click();
    await expect(page.locator(".git-panel")).toBeVisible();
    await page.screenshot({ path: path.join(screenshots, "git.png") });

    await page.keyboard.press("Control+Shift+P");
    await expect(page.locator(".command-palette")).toBeVisible();
    await page.screenshot({ path: path.join(screenshots, "command-palette.png") });
  } finally {
    fs.rmSync(projectRoot, { recursive: true, force: true });
  }
});
