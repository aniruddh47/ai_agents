const { spawn } = require("node:child_process");

const environment = { ...process.env };
delete environment.ELECTRON_RUN_AS_NODE;

const electronBinary = require("electron");
const child = spawn(electronBinary, [process.cwd(), ...process.argv.slice(2)], {
  env: environment,
  stdio: "inherit",
  windowsHide: false,
});

child.on("exit", (code, signal) => {
  if (signal) process.kill(process.pid, signal);
  process.exit(code ?? 1);
});

child.on("error", (error) => {
  console.error(`Could not start Electron: ${error.message}`);
  process.exit(1);
});
