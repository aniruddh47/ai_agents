import { mkdir, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { runTests } from "@vscode/test-electron";

const extensionRoot = resolve(fileURLToPath(new URL("..", import.meta.url)));
const workspace = process.env.MANTIS_EXTENSION_TEST_WORKSPACE ?? await mkdtemp(join(tmpdir(), "mantis-vscode-host-workspace-"));
const result = process.env.MANTIS_EXTENSION_TEST_RESULT ?? join(await mkdtemp(join(tmpdir(), "mantis-vscode-host-result-")), "result.json");
const executable = process.env.MANTIS_VSCODE_EXECUTABLE ?? "C:\\Users\\aniru\\AppData\\Local\\Programs\\Microsoft VS Code\\Code.exe";
// @vscode/test-electron supplies the required isolated no-sandbox flags.
const launchArgs = [];
launchArgs.push(workspace);

await mkdir(workspace, { recursive: true });
// The installed `code.cmd` launcher sets this only for its CLI process. Do
// not leak it into Code.exe, otherwise Electron starts as plain Node and
// treats the workspace path as a JavaScript entry point.
delete process.env.ELECTRON_RUN_AS_NODE;
const options = {
  extensionDevelopmentPath: extensionRoot,
  extensionTestsPath: join(extensionRoot, "tests", "extension-host-runner.cjs"),
  launchArgs,
  extensionTestsEnv: {
    MANTIS_EXTENSION_TEST_MODE: "1",
    MANTIS_EXTENSION_TEST_RESULT: result,
    MANTIS_OFFLINE_MODE: "1",
    MANTIS_WORKER_PROVIDER: "mock",
    ANTHROPIC_LIVE_CALLS_ENABLED: "false",
    ALLOW_PAID_MODELS: "false",
    GROQ_API_KEY: "",
    MANTIS_EXTENSION_TEST_BACKEND_MODE: process.env.MANTIS_EXTENSION_TEST_BACKEND_MODE,
    MANTIS_EXTENSION_TEST_BACKEND_URL: process.env.MANTIS_EXTENSION_TEST_BACKEND_URL,
  },
};
if (process.env.MANTIS_VSCODE_DOWNLOAD_VERSION) options.version = process.env.MANTIS_VSCODE_DOWNLOAD_VERSION;
else options.vscodeExecutablePath = executable;
const exitCode = await runTests(options);

if (!process.env.MANTIS_EXTENSION_TEST_WORKSPACE) await rm(workspace, { recursive: true, force: true });
process.exitCode = exitCode;
