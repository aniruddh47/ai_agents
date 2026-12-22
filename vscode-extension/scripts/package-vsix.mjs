import { mkdir, readFile, rm } from "node:fs/promises";
import { join, resolve } from "node:path";
import { exec } from "node:child_process";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("..", import.meta.url));
const manifest = JSON.parse(await readFile(join(root, "package.json"), "utf8"));
const outputDirectory = resolve(root, "..", "artifacts");
const output = join(outputDirectory, `mantis-${manifest.version}.vsix`);
await mkdir(outputDirectory, { recursive: true });
await rm(output, { force: true });

await new Promise((resolveProcess, rejectProcess) => {
  const child = exec(`npx${process.platform === "win32" ? ".cmd" : ""} --yes @vscode/vsce package --no-dependencies --out "${output}"`, {
    cwd: root,
    maxBuffer: 4 * 1024 * 1024,
  }, (error, stdout, stderr) => {
    if (stdout) process.stdout.write(stdout);
    if (stderr) process.stderr.write(stderr);
    if (error) rejectProcess(error);
    else resolveProcess();
  });
  child.once("error", rejectProcess);
});
console.log(`Created ${output}`);
