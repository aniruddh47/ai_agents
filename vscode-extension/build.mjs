import { build } from "esbuild";
import { mkdir, readdir, readFile, rm } from "node:fs/promises";
import { createHash } from "node:crypto";

async function sourceFiles(directory) {
  const entries = await readdir(directory, { withFileTypes: true });
  const files = [];
  for (const entry of entries) {
    const path = `${directory}/${entry.name}`;
    if (entry.isDirectory()) files.push(...await sourceFiles(path));
    else if (/\.(ts|tsx|js|jsx|css)$/.test(entry.name)) files.push(path);
  }
  return files;
}

const packageJson = JSON.parse(await readFile("package.json", "utf8"));
const sourceHash = createHash("sha256");
for (const path of (await Promise.all([sourceFiles("src"), sourceFiles("webview/src")]))) {
  for (const file of path.sort()) sourceHash.update(file).update(await readFile(file));
}
const buildIdentity = `version=${packageJson.version}; built=${new Date().toISOString()}; source=${sourceHash.digest("hex").slice(0, 16)}`;

await rm("dist", { recursive: true, force: true });
await mkdir("dist/webview", { recursive: true });

await build({
  entryPoints: ["src/extension.ts"],
  bundle: true,
  platform: "node",
  format: "cjs",
  target: "node20",
  outfile: "dist/extension.js",
  external: ["vscode"],
  sourcemap: true,
  define: { __MANTIS_BUILD_ID__: JSON.stringify(buildIdentity) },
  logLevel: "info"
});

await build({
  entryPoints: ["webview/src/main.tsx"],
  bundle: true,
  platform: "browser",
  format: "iife",
  target: "es2020",
  outfile: "dist/webview/main.js",
  sourcemap: true,
  minify: false,
  logLevel: "info"
});
