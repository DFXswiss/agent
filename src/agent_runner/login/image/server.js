// The browser server of one login container (agent_runner.login.container): Playwright's browser server on the
// container's own loopback, answering only on the login's random path. The path comes from the environment
// (LOGIN_TOKEN), never from a command line, which every account of the host could read.
//
// The browser runs with a window on the container's own virtual display (Xvfb, DISPLAY_NAME), as the login VM's browser
// does (ADR-106 section 2): a headless Chromium is a browser of its own (its user agent names it HeadlessChrome), and
// the provider's check for humans showed its checkbox again after every answer of the owner (2026-12-24). Nothing is
// disguised (ADR-100 section 4). Without its display the server does not start: the login then goes on as after any
// sandbox that could not start, never with a headless browser.
"use strict";
const childProcess = require("child_process");
const fs = require("fs");

const PLAYWRIGHT = "/opt/login/node_modules/playwright-core";
const XVFB = "/usr/bin/Xvfb";
const DISPLAY_NAME = ":99";
const VIEWPORT = { width: 1280, height: 800 };
// the X screen holds the whole window with its bars (as `workvm-browser`'s SCREEN)
const SCREEN = { width: 1360, height: 1024 };
const DISPLAY_WAIT_MS = 5000;
const SOCKET_DIR = "/tmp/.X11-unix";

// The options of the browser server: a window of the viewport's size on `display`, the container's proxy.
function launchOptions(token, display, env) {
  const own = { ...env, DISPLAY: display };
  delete own.LOGIN_TOKEN;
  return {
    headless: false,
    host: "127.0.0.1",
    port: 3000,
    wsPath: "/" + token,
    proxy: { server: "http://127.0.0.1:3128" },
    args: ["--window-position=0,0", `--window-size=${VIEWPORT.width},${VIEWPORT.height}`],
    env: own,
  };
}

// Start Xvfb on DISPLAY_NAME and wait until it draws: its process, or null when it did not come up in time.
async function startDisplay(xvfb = XVFB, socketDir = SOCKET_DIR, waitMs = DISPLAY_WAIT_MS) {
  if (!fs.existsSync(xvfb)) return null;
  const size = `${SCREEN.width}x${SCREEN.height}x24`;
  const child = childProcess.spawn(xvfb, [DISPLAY_NAME, "-screen", "0", size, "-nolisten", "tcp"], { stdio: "ignore" });
  let ended = false;
  child.on("exit", () => {
    ended = true;
  });
  child.on("error", () => {
    ended = true;
  });
  const socket = `${socketDir}/X${DISPLAY_NAME.slice(1)}`;
  const until = Date.now() + waitMs;
  while (!fs.existsSync(socket)) {
    if (ended || Date.now() >= until) {
      child.kill();
      return null;
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  return child;
}

async function main() {
  const token = process.env.LOGIN_TOKEN || "";
  if (!/^[0-9a-f]{32}$/.test(token)) {
    console.error("login server: LOGIN_TOKEN missing or malformed");
    process.exit(2);
  }
  delete process.env.LOGIN_TOKEN; // the browser it launches does not inherit it
  const display = await startDisplay();
  if (display === null) {
    console.error("login server: display");
    process.exit(1);
  }
  const { chromium } = require(PLAYWRIGHT);
  try {
    const server = await chromium.launchServer(launchOptions(token, DISPLAY_NAME, process.env));
    const stop = () =>
      server.close().finally(() => {
        display.kill();
        process.exit(0);
      });
    process.on("SIGTERM", stop);
    process.on("SIGINT", stop);
  } catch (error) {
    console.error("login server: " + (error && error.name ? error.name : "failed"));
    display.kill();
    process.exit(1);
  }
}

module.exports = { launchOptions, startDisplay, DISPLAY_NAME, SCREEN, VIEWPORT };

if (require.main === module) main();
