const { writeFile } = require("node:fs/promises");
const vscode = require("vscode");

async function run() {
  const resultPath = process.env.MANTIS_EXTENSION_TEST_RESULT;
  if (!resultPath) throw new Error("MANTIS_EXTENSION_TEST_RESULT is required");
  const started = Date.now();
  let payload;
  try {
    const extension = vscode.extensions.getExtension("mantis-local.mantis");
    if (!extension) throw new Error("Mantis extension was not loaded in the Extension Host.");
    await extension.activate();
    const probes = await vscode.commands.executeCommand("mantis.testBackendConnectivity");
    const smoke = await vscode.commands.executeCommand("mantis.__testExtensionHostSmoke");
    payload = { status: "passed", elapsed_ms: Date.now() - started, probes, smoke };
  } catch (error) {
    payload = { status: "failed", elapsed_ms: Date.now() - started, error: error instanceof Error ? error.message : String(error) };
    process.exitCode = 1;
  }
  await writeFile(resultPath, `${JSON.stringify(payload, null, 2)}\n`, "utf8");
  setTimeout(() => void vscode.commands.executeCommand("workbench.action.quit"), 500);
}

module.exports.run = run;
