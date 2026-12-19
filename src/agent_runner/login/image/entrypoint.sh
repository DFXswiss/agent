#!/bin/sh
# The login container's only process tree (agent_runner.login.container). Its directory /run/login is mounted read-only
# and holds two sockets the executor serves; the container has no network of its own (--network none) and writes
# nothing there.
# - The browser's proxy on 127.0.0.1:3128 leads only to /run/login/proxy.sock, the executor's sign-in proxy.
# - Playwright's browser server listens on the container's own loopback, on the login's random path only.
# - Two dialers each connect to that server first and only then into /run/login/control.sock, so a connection reaches
#   the executor only while the server listens; each dials again when its connection ends.
set -eu
: "${LOGIN_TOKEN:?}"
socat TCP-LISTEN:3128,bind=127.0.0.1,fork,reuseaddr UNIX-CONNECT:/run/login/proxy.sock &
dial() {
  while :; do
    socat TCP:127.0.0.1:3000 UNIX-CONNECT:/run/login/control.sock 2>/dev/null || sleep 0.2
  done
}
dial &
dial &
exec node /opt/login/node_modules/playwright-core/cli.js run-server --port 3000 --host 127.0.0.1 --path "/${LOGIN_TOKEN}"
