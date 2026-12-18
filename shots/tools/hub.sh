#!/usr/bin/env bash
# agent-resources: cpus=8
# Starts (or restarts) the seeded hub of the screenshots for one checkout and seeds it.
#
#   shots/hub.sh <checkout> [port]     e.g. shots/hub.sh /root/head 8790
#
# - builds the web client of <checkout> into its hub's static directory (the build the hub serves),
# - starts the real hub on a fresh throwaway database (`seed/server.py`: the suite's hub test server with the
#   screenshot device double on port+2), waits for it,
# - seeds the data set once (`POST /volume/seed`; a repeat answers the finished seed) and waits until it is done.
# Needs: PostgreSQL in AGENT_HUB_TEST_POSTGRES, the Python environment of the checkout active, `npm ci` done in web/.
set -euo pipefail
repo=$(cd "$1" && pwd)
port=${2:-8790}
director=$((port + 2))
here=$(cd "$(dirname "$0")" && pwd)
root_key=4es19ejjw83HvBQaTcmCqzLKLe7OQffXqDUsvsMeYkE   # the public test platform root key of the web suite
log=/root/hub-$port.log

for pid in $(ps -eo pid,args | awk -v p="--port $port " '$0 ~ /seed\/server.py/ && index($0, p) {print $1}'); do
  kill "$pid" 2>/dev/null || true
done
sleep 2

(cd "$repo/web" && node --input-type=module -e "import {buildWeb} from './scripts/build.mjs'; await buildWeb({minify:true})" \
  >/root/build-$port.log 2>&1)

# the hub of <checkout> itself (also when the environment holds another checkout's editable install)
PYTHONPATH="$repo/src${PYTHONPATH:+:$PYTHONPATH}" SHOTS_REPO=$repo nohup python "$here/seed/server.py" --port "$port" --root-key "$root_key" \
  --director-port "$director" >"$log" 2>&1 &

for _ in $(seq 1 120); do
  if curl -sf "http://localhost:$port/v1/health" >/dev/null && curl -sf "http://127.0.0.1:$director/health" >/dev/null; then
    break
  fi
  sleep 1
done
curl -sf -X POST "http://127.0.0.1:$director/volume/seed" -H 'content-type: application/json' -d '{}' >/dev/null
for _ in $(seq 1 300); do
  state=$(curl -sf "http://127.0.0.1:$director/volume/seed" | python3 -c 'import json,sys; print(json.load(sys.stdin)["state"])')
  [ "$state" != running ] && break
  sleep 1
done
curl -sf "http://127.0.0.1:$director/volume/seed" | python3 -c '
import json, sys
answer = json.load(sys.stdin)
if answer["state"] != "done":
    sys.exit("seed " + answer["state"] + ": " + answer.get("error", "") + "\n" + answer.get("trace", ""))
print("seeded:", json.dumps({key: answer["data"][key] for key in ("org", "big_task", "members")}))'
