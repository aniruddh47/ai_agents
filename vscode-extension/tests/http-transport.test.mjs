import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { test } from "node:test";
import { build } from "esbuild";

const extensionRoot = resolve(fileURLToPath(new URL("..", import.meta.url)));

async function loadTransport() {
  const result = await build({ entryPoints: [join(extensionRoot, "src", "client", "http.ts")], bundle: true, platform: "node", format: "esm", target: "node20", write: false, sourcemap: false });
  const temporary = await mkdtemp(join(tmpdir(), "mantis-http-transport-"));
  const modulePath = join(temporary, "http.mjs");
  await writeFile(modulePath, result.outputFiles[0].text, "utf8");
  return { module: await import(`${pathToFileURL(modulePath).href}?${Date.now()}`), cleanup: () => rm(temporary, { recursive: true, force: true }) };
}

test("loopback transport uses node:http even when Extension Host fetch hangs", async (t) => {
  const server = createServer((request, response) => {
    response.setHeader("content-type", "application/json");
    response.end(JSON.stringify({ status: "ok" }));
  });
  await new Promise((resolveListen) => server.listen(0, "127.0.0.1", resolveListen));
  const address = server.address();
  assert.equal(typeof address, "object");
  const url = `http://127.0.0.1:${address.port}/health`;
  const transport = await loadTransport();
  t.after(async () => { await transport.cleanup(); await new Promise((resolveClose) => server.close(resolveClose)); });
  const originalFetch = globalThis.fetch;
  globalThis.fetch = () => new Promise(() => {});
  t.after(() => { globalThis.fetch = originalFetch; });

  assert.equal(transport.module.transportFor(url), "node:http");
  const response = await transport.module.fetchWithTimeout(url, {}, 1_000);
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { status: "ok" });
  await assert.rejects(() => transport.module.fetchWithTimeout(url, {}, 50, "fetch"), /timed out/i);
});
