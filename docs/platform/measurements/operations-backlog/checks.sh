#!/usr/bin/env bash
# The checks of #4744 in a fresh Ubuntu 24.04 as root, in the root of a checkout: bash <this file> <step> [...]
#
#   install  the packages, PostgreSQL and Node 24          static  lint, format, types and documents
#   tests    the tests the change touches, named by file   times   the four endpoints the change touches
#   scene    the burst before and after the repair (run.sh, measure.py)
#
# Every step writes its full output to $OUT (default /tmp/out), prints a summary and ends with 1 when a part is red.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out=${OUT:-/tmp/out}
mkdir -p "$out"
export DEBIAN_FRONTEND=noninteractive PATH="/tmp/venv/bin:$PATH" PYTHONPATH="$PWD/src:$PWD:$PWD/scripts"
red=()

check() {
  local name=$1
  shift
  if "$@" > "$out/$name.log" 2>&1; then
    echo "ok   $name"
  else
    echo "RED  $name"
    red+=("$name")
    tail -n "${LINES_OF_RED:-80}" "$out/$name.log"
  fi
}

packages() {
  apt-get update -q && apt-get install -y -q postgresql python3-venv python3-dev build-essential git curl ca-certificates \
    && python3 -m venv /tmp/venv && /tmp/venv/bin/pip install -q -e '.[platform,platform-test]' py-spy \
    && curl -fsSL https://deb.nodesource.com/setup_24.x -o /tmp/node-setup.sh && bash /tmp/node-setup.sh \
    && apt-get install -y -q nodejs && git config --global --add safe.directory '*' \
    && (cd web && npm ci --no-audit --no-fund)
}

static() {
  local paths
  paths=$(sed -n 's/^PY_PATHS *[:?]*= *//p' Makefile)
  # shellcheck disable=SC2086
  check ruff ruff check $paths
  # shellcheck disable=SC2086
  check format ruff format --diff $paths
  check migrations python scripts/check_migrations.py
  check markdown python scripts/check_markdown.py
  check subscriptions python scripts/subscription_kinds.py
  check mypy make platform-types PYTHON=python
  check eslint bash -c 'cd web && ./node_modules/.bin/eslint . --max-warnings 0'
  check prettier bash -c 'cd web && ./node_modules/.bin/prettier --check .'
  check typecheck bash -c 'cd web && npm run typecheck'
}

TESTS=(
  tests/platform/hub/outbox/test_{reports_share_a_part,push_parts,scope_head_waits,scope_head_hold,heads_last}.py
  tests/platform/hub/outbox/test_{early_items,push_end,rules,items,unlogged_kinds,copies_in_flight}.py
  tests/platform/hub/outbox/test_{runtime_batch,runtime_push_hold}.py
  tests/platform/hub/audit/test_turns.py
  tests/platform/hub/billing/test_{charges_together,bookings,routes,reservations,fx,packages,prices}.py
  tests/platform/hub/operations/test_{waiting,outbox,register,push_report_lane}.py
  tests/platform/hub/macbooking/test_{lock_order,holder_end}.py
  tests/platform/hub/events/test_{event_batch,append}.py
  tests/platform/hub/scheduler/test_{model_retry,after_answer}.py
  tests/platform/hub/workgroups/test_lists.py
  tests/platform/hub/monitoring/test_fleet.py
  tests/platform/monitoring/test_assets.py
  tests/platform/test_{contracts_version,derived_files,text_only,fixed_limits,fleet_form}.py
)

tests() {
  cat > /tmp/with_postgres.py <<'PYTHON'
import os
import subprocess
import sys

import measure_response_time

with measure_response_time.server() as url:
    done = subprocess.run(sys.argv[1:], env={**os.environ, "AGENT_HUB_TEST_POSTGRES": url})
raise SystemExit(done.returncode)
PYTHON
  check pytest env PYTEST_SHARD_REPORT="$out/seconds.json" python /tmp/with_postgres.py \
    python -m pytest -p pytest_shard -q -n 4 -m "not linux and not live and not volume" "${TESTS[@]}"
  grep -E '^(FAILED|ERROR)|passed|failed' "$out/pytest.log"
  # the measured seconds of each test file, for tests/platform/shard_seconds
  cat "$out/seconds.json"
  check vitest bash -c \
    'cd web && npx vitest run tests/core/platform/fleet.test.ts tests/ui/devices.test.tsx tests/core/explanations'
}

times() {
  local endpoint number=0
  touch /tmp/before-times
  for endpoint in "POST /v1/device/outbox" "POST /v1/device/operations" "GET /v1/orgs/{org}/devices" \
    "GET /v1/platform/fleet"; do
    number=$((number + 1))
    check "time-$number" python scripts/measure_response_time.py "$endpoint"
    tail -n 1 "$out/time-$number.log"
  done
  echo "--- the files the measurement wrote"
  find docs/platform/measurements -name '*.csv' -newer /tmp/before-times -path '*response-times/*' -print -exec cat {} \;
}

scene() {
  # before: the commit the branch starts from, in a checkout of its own; run.sh measures the checkout it is started in
  local base=${BASE:-f708d07bc827a48a8d215e7a235b17b4fe424f5c} phases=(65 65+100x1 65+100x2 65+100x4 65+100x8)
  [ -d /tmp/before ] || check checkout git worktree add --detach /tmp/before "$base"
  check before bash -c 'cd /tmp/before && bash "$@"' - "$here/run.sh" --title before --phases "${phases[@]}"
  check after bash "$here/run.sh" --title after --phases "${phases[@]}"
  cat "$out/before.log" "$out/after.log"
}

for step in "$@"; do
  case $step in
    install) check install packages ;;
    static | tests | times | scene) "$step" ;;
    *) echo "unknown step: $step" && exit 2 ;;
  esac
done
echo "red: ${red[*]:-none}"
[ ${#red[@]} -eq 0 ]
