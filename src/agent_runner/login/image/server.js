// The browser server of one login container (agent_runner.login.container): Playwright's browser server on the
// container's own loopback, answering only on the login's random path. The path comes from the environment
// (LOGIN_TOKEN), never from a command line, which every account of the host could read.
"use strict";
const { chromium } = require("/opt/login/node_modules/playwright-core");

const token = process.env.LOGIN_TOKEN || "";
if (!/^[0-9a-f]{32}$/.test(token)) {
  console.error("login server: LOGIN_TOKEN missing or malformed");
  process.exit(2);
}
delete process.env.LOGIN_TOKEN; // the browser it launches does not inherit it

chromium
  .launchServer({
    headless: true,
    // not announced as remote-controlled (`navigator.webdriver`), as the login VM's browser (sandbox.BROWSER_ARGS)
    args: ["--disable-blink-features=AutomationControlled"],
    host: "127.0.0.1",
    port: 3000,
    wsPath: "/" + token,
    proxy: { server: "http://127.0.0.1:3128" },
  })
  .then((server) => {
    const stop = () => server.close().finally(() => process.exit(0));
    process.on("SIGTERM", stop);
    process.on("SIGINT", stop);
  })
  .catch((error) => {
    console.error("login server: " + (error && error.name ? error.name : "failed"));
    process.exit(1);
  });
