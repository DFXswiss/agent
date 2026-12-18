#!/usr/bin/env bash
# agent-resources: cpus=8
# One set of proof screenshots.
#
#   shots/run.sh app   <checkout> <out dir> [port]   the web client of <checkout> on its seeded hub (shots/hub.sh)
#   shots/run.sh proto <checkout> <out dir> <prototype dir>   the prototype from disk (Playwright of <checkout>)
#
# SHOTS_WIDTHS, SHOTS_THEMES and SHOTS_ONLY narrow the set (shots/e2e/shots.spec.ts). The environment of README.md
# (PostgreSQL in AGENT_HUB_TEST_POSTGRES, the checkout's Python environment active) must be set for `app`.
set -euo pipefail
mode=$1
repo=$(cd "$2" && pwd)
out=$3
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$repo/web/e2e/shots" "$out"
cp "$here/e2e/shots.spec.ts" "$here/e2e/shots.config.ts" "$repo/web/e2e/shots/"
if [ "$mode" = app ]; then
  port=${4:-8790}
  bash "$here/hub.sh" "$repo" "$port"
  export SHOTS_ORIGIN="http://localhost:$port" SHOTS_DIRECTOR="http://127.0.0.1:$((port + 2))"
else
  proto=$(cd "$4" && pwd)
  # the bundle names the logos as ../../dfx/assets/*.svg but carries only the fonts there: take them from the pod's
  # projects/dfx/assets (in this copy of the prototype only)
  mkdir -p "$proto/bundle/projects/dfx/assets"
  for logo in "$proto"/projects/dfx/assets/*.svg; do
    [ -e "$proto/bundle/projects/dfx/assets/$(basename "$logo")" ] || cp "$logo" "$proto/bundle/projects/dfx/assets/"
  done
  export SHOTS_PROTO="file://$proto/bundle/projects/dfx-work/prototype/index.html"
fi
cd "$repo/web"
SHOTS_MODE=$mode SHOTS_OUT=$out npx playwright test -c e2e/shots/shots.config.ts
