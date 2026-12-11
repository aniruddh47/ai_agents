import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import { cpSync, existsSync, mkdirSync } from "node:fs";
import { resolve } from "node:path";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const backendUrl = env.VITE_BACKEND_URL || "http://127.0.0.1:8001";

  return {
    plugins: [react(), {
      name: "copy-local-monaco-loader",
      apply: "build",
      closeBundle() {
        const source = resolve(process.cwd(), "node_modules/monaco-editor/min/vs");
        const destination = resolve(process.cwd(), "dist/monaco/vs");
        if (!existsSync(source)) throw new Error(`Local Monaco assets were not found: ${source}`);
        mkdirSync(resolve(process.cwd(), "dist/monaco"), { recursive: true });
        cpSync(source, destination, { recursive: true });
      },
    }],
    // Browser development needs root-relative worker URLs (Monaco included).
    // Electron's file:// production bundle still needs relative asset URLs.
    base: mode === "development" ? "/" : "./",
    build: {
      rollupOptions: {
        output: {
          manualChunks(id) {
            if (id.includes("node_modules/monaco-editor")) return "monaco";
            if (id.includes("node_modules/@xterm") || id.includes("node_modules/xterm")) return "terminal";
            if (id.includes("node_modules/lucide-react")) return "icons";
            if (id.includes("node_modules/react") || id.includes("node_modules/scheduler")) return "react";
          },
        },
      },
    },
    test: {
      include: ["src/**/*.{test,spec}.{ts,tsx}"],
      exclude: ["e2e/**", "node_modules/**"],
    },
    server: {
      host: "127.0.0.1",
      port: 5173,
      strictPort: true,
      proxy: {
        "/api": { target: backendUrl, ws: true },
        "/health": backendUrl,
      },
    },
  };
});
