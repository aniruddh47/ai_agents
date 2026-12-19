import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { homedir } from "node:os";
import { fileURLToPath } from "node:url";

const extensionRoot = resolve(fileURLToPath(new URL("..", import.meta.url)));
const repoRoot = resolve(extensionRoot, "..");
const vscodeExecutable = process.env.MANTIS_VSCODE_EXECUTABLE
  ?? join(process.env.LOCALAPPDATA ?? join(homedir(), "AppData", "Local"), "Programs", "Microsoft VS Code", "Code.exe");
if (!existsSync(vscodeExecutable)) throw new Error(`VS Code executable not found: ${vscodeExecutable}`);

// Put isolated disposable workspaces beneath the already trusted checkout so
// VS Code can retain its normal workspace trust protections. Use a separate
// extension directory, and do not pass --no-sandbox or disable workspace trust.
const testRoot = await mkdtemp(join(repoRoot, ".mantis-host-test-"));
const testExtensions = join(testRoot, "extensions");
const testUserData = join(testRoot, "user-data");
await mkdir(testExtensions, { recursive: true });
const cycles = Number(process.env.MANTIS_EXTENSION_HOST_CYCLES ?? 5);
const results = [];
try {
  for (let cycle = 1; cycle <= cycles; cycle += 1) {
    const workspace = join(testRoot, `workspace-${cycle}`);
    const resultPath = join(testRoot, `result-${cycle}.json`);
    await mkdir(join(workspace, "src"), { recursive: true });
    await writeFile(join(workspace, "README.md"), `Temporary Mantis Extension Host workspace ${cycle}.\n`, "utf8");
    await writeFile(join(workspace, "src", "app.py"), "def app():\n    return 'offline host verification'\n", "utf8");
    const args = [
      `--extensionDevelopmentPath=${extensionRoot}`,
      `--extensionTestsPath=${join(extensionRoot, "tests", "extension-host-runner.cjs")}`,
      `--extensions-dir=${testExtensions}`,
      `--user-data-dir=${testUserData}`,
      "--new-window",
      "--disable-updates",
      "--skip-welcome",
      "--skip-release-notes",
      "--no-cached-data",
      "--disable-gpu",
      workspace,
    ];
    const environment = {
      ...process.env,
      MANTIS_EXTENSION_TEST_MODE: "1",
      MANTIS_EXTENSION_TEST_RESULT: resultPath,
      MANTIS_OFFLINE_MODE: "1",
      MANTIS_WORKER_PROVIDER: "mock",
      ANTHROPIC_LIVE_CALLS_ENABLED: "false",
      ALLOW_PAID_MODELS: "false",
      ANTHROPIC_MAX_REQUEST_COST_USD: "0",
      ANTHROPIC_MAX_SESSION_COST_USD: "0",
      ANTHROPIC_MAX_DAILY_COST_USD: "0",
      ANTHROPIC_MAX_TOTAL_COST_USD: "0",
      ANTHROPIC_CROSS_PROVIDER_FALLBACK: "false",
      GROQ_API_KEY: "",
    };
    delete environment.ELECTRON_RUN_AS_NODE;
    let childOutput = "";
    const exitCode = await new Promise((resolveExit, rejectExit) => {
      const child = spawn(vscodeExecutable, args, { cwd: repoRoot, env: environment, windowsHide: false, stdio: ["ignore", "pipe", "pipe"] });
      const collect = (chunk) => { childOutput = (childOutput + chunk.toString("utf8")).slice(-16_000); };
      child.stdout.on("data", collect);
      child.stderr.on("data", collect);
      const timeout = setTimeout(() => {
        child.kill();
        rejectExit(new Error(`VS Code Extension Host cycle ${cycle} timed out.`));
      }, 180_000);
      child.once("error", (error) => { clearTimeout(timeout); rejectExit(error); });
      child.once("close", (code) => { clearTimeout(timeout); resolveExit(code ?? 1); });
    });
    assert.equal(exitCode, 0, `VS Code exited with ${exitCode} in cycle ${cycle}. Output: ${childOutput}`);
    const result = JSON.parse(await readFile(resultPath, "utf8"));
    assert.equal(result.status, "passed", JSON.stringify(result));
    assert.equal(result.smoke.status.provider, "mock");
    assert.equal(result.smoke.ask.answer.length > 0, true);
    assert.equal(result.smoke.plan.answer.length > 0, true);
    assert.equal(result.smoke.backend_reconnect_after_restart, true);
    assert.equal(result.smoke.webview_open_and_reopened, true);
    assert.equal(result.smoke.usage_dashboard.mock_non_billable, true);
    results.push({ cycle, status: result.status, elapsed_ms: result.elapsed_ms, ask: true, plan: true, dashboard: true, restart_recovery: true });
    console.log(`Extension Host cycle ${cycle}/${cycles} passed (${result.elapsed_ms} ms).`);
  }
} finally {
  try { await rm(testRoot, { recursive: true, force: true, maxRetries: 5, retryDelay: 500 }); }
  catch (error) { console.warn(`Isolated Extension Host data remains for inspection at ${testRoot}: ${error.message}`); }
}
console.log(JSON.stringify({ cycles, passed: results.length, results }, null, 2));
