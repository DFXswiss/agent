#!/bin/sh
# The VNC server of the login container's screen, for the person who takes over a check for humans (ADR-106 section 2;
# agent_runner.login.container, the container's twin of the work image's workvm-vnc). The executor calls it with
# `docker exec` and treats every answer as untrusted:
#
#   vnc.sh start     reads the one-time password (8 letters or digits) on stdin, starts x11vnc for exactly that password
#                    on the container's own loopback and answers {"ok":true} once it listens; a running one is replaced
#   vnc.sh connect   joins stdin and stdout with that server (one viewer; the executor carries the bytes)
#   vnc.sh stop      ends the server and removes the password file
#
# The password is on no command line, which every account of the host could read: x11vnc reads it from a file only this
# user can open and removes the file (`rm:`). Test overrides: LOGIN_VNC_DIR, LOGIN_VNC_PORT, LOGIN_VNC_DISPLAY,
# LOGIN_VNC_SERVER.
set -eu
unset LOGIN_TOKEN
umask 077
dir="${LOGIN_VNC_DIR:-/tmp/login-vnc}"
port="${LOGIN_VNC_PORT:-5900}"
display="${LOGIN_VNC_DISPLAY:-:99}"
server="${LOGIN_VNC_SERVER:-/usr/bin/x11vnc}"
secret="$dir/passwd"
pidfile="$dir/server.pid"

fail() {
  echo "vnc: $1" >&2
  echo '{"ok":false}'
  exit 1
}

running() {
  [ -s "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null
}

# a listening socket on 127.0.0.1 and the port, as the kernel lists it (no connection that x11vnc would see)
listening() {
  grep -q " 0100007F:$(printf '%04X' "$port") 00000000:0000 0A " /proc/net/tcp
}

stop() {
  tries=0
  while running && [ "$tries" -lt 30 ]; do
    if [ "$tries" -eq 0 ]; then kill "$(cat "$pidfile")" 2>/dev/null || true; fi
    if [ "$tries" -eq 20 ]; then kill -9 "$(cat "$pidfile")" 2>/dev/null || true; fi
    sleep 0.1
    tries=$((tries + 1))
  done
  rm -f "$pidfile" "$secret"
}

start() {
  password=""
  IFS= read -r password || true
  case "$password" in
    *[!A-Za-z0-9]*) fail "the password must be 8 letters or digits" ;;
  esac
  [ "${#password}" -eq 8 ] || fail "the password must be 8 letters or digits"
  stop
  mkdir -p "$dir"
  printf '%s\n' "$password" > "$secret"
  # -seldir recv: the clipboard only from the viewer to the screen, as in workvm-vnc (ADR-106 section 4c)
  "$server" -display "$display" -rfbport "$port" -localhost -passwdfile "rm:$secret" \
    -forever -shared -noxdamage -seldir recv -quiet < /dev/null > /dev/null 2>&1 &
  echo "$!" > "$pidfile"
  tries=0
  while ! listening; do
    if [ "$tries" -ge 100 ] || ! running; then
      stop
      fail "the server does not listen"
    fi
    sleep 0.1
    tries=$((tries + 1))
  done
  echo '{"ok":true}'
}

case "${1:-}" in
  start) start ;;
  connect) exec socat STDIO "TCP:127.0.0.1:$port" ;;
  stop) stop ;;
  *)
    echo "usage: vnc.sh start|connect|stop" >&2
    exit 2
    ;;
esac
