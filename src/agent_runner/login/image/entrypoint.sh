#!/bin/sh
# The login container's only process tree (agent_runner.login.container): the browser server of Playwright on the
# container's own loopback, reached by the executor only through /run/login/control.sock, and the browser's proxy on
# 127.0.0.1:3128, which leads only to /run/login/proxy.sock, the executor's HTTPS-only proxy. The container has no
# network of its own (--network none), so these sockets are its only ways out.
set -eu
socat TCP-LISTEN:3128,bind=127.0.0.1,fork,reuseaddr UNIX-CONNECT:/run/login/proxy.sock &
socat UNIX-LISTEN:/run/login/control.sock,mode=666,fork TCP:127.0.0.1:3000 &
exec node /opt/login/node_modules/playwright-core/cli.js run-server --port 3000 --host 127.0.0.1
