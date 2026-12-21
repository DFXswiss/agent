#!/bin/sh
# The login container's only process tree (agent_runner.login.container). Its directory /run/login is mounted read-only
# and holds two sockets the executor serves; the container has no network of its own (--network none) and writes
# nothing there.
# - The browser's proxy on 127.0.0.1:3128 leads only to /run/login/proxy.sock, the executor's sign-in proxy.
# - Playwright's browser server (server.js) listens on the container's own loopback, on the login's random path only;
#   that path comes from the environment, never from a command line.
# - Two dialers each connect to that server first and only then into /run/login/control.sock, so a connection reaches
#   the executor only while the server listens; each dials again when its connection ends, after a pause every time
#   (the executor closes a dial at once while enough connections wait, which must not become a tight loop).
set -eu
socat TCP-LISTEN:3128,bind=127.0.0.1,fork,reuseaddr UNIX-CONNECT:/run/login/proxy.sock &
dial() {
  while :; do
    socat TCP:127.0.0.1:3000 UNIX-CONNECT:/run/login/control.sock 2>/dev/null || true
    sleep 0.5
  done
}
dial &
dial &
exec node /opt/login/server.js
