#!/usr/bin/env bash
# The light check of the launcher (`make launcher-check`; ADR-2020 ML-04), run by the job `check` of
# platform-pr-check.yml in the merge queue and for a pull request that changes what it reads (the part `launcher`
# of that job names the paths; a path this script starts to read belongs there) and by the job `e2e static` of
# platform-web.yml, by hand or in a run of all heavy suites on develop (heavy-results.yml, ADR-2559):
# format, vet (Linux and the darwin target), its Go tests, the drop and main's way after it once more as root where root
# is available without a password, and the darwin/arm64 build the Python guards of tests/platform/launcher read
# (launcher/build/agent-launcher-darwin-arm64). No service, no database, no network beyond the pinned toolchain.
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
go=$("$root/scripts/launcher/go.sh")
export GOTOOLCHAIN=local GOFLAGS=-mod=readonly GOPROXY=off GOWORK=off CGO_ENABLED=0
cd "$root/launcher"

unformatted=$("$(dirname "$go")/gofmt" -l .)
if [ -n "$unformatted" ]; then
  echo "launcher-check: not gofmt-formatted:" >&2
  echo "$unformatted" >&2
  exit 1
fi
"$go" vet ./...
GOOS=darwin GOARCH=arm64 "$go" vet ./...
"$go" test -count=1 ./...
mkdir -p build
"$go" test -c -o build/identity.test ./internal/identity
"$go" test -c -o build/main.test ./cmd/agent-launcher
# the tests that need root, each in its own test binary: the drop itself, and main's way after a successful drop
as_root() {
  "$@" build/identity.test -test.run '^TestDropAsRoot$' -test.v
  "$@" build/main.test -test.run '^TestMainAsRootDropsAndExitsWithoutAConfiguration$' -test.v
}
if [ "$(id -u)" = 0 ]; then
  as_root
elif sudo -n true 2> /dev/null; then
  as_root sudo -n
else
  echo "launcher-check: no root without a password here; the tests as root ran as skips"
fi
GOOS=darwin GOARCH=arm64 "$go" build -trimpath -buildvcs=false -ldflags '-s -w -buildid=' \
  -o build/agent-launcher-darwin-arm64 ./cmd/agent-launcher
echo "launcher-check: passed"
