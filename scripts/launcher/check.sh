#!/usr/bin/env bash
# The light check of the launcher (`make launcher-check`, the job `check` of platform-pr-check.yml; ADR-2020 ML-04):
# format, vet (Linux and the darwin target), its Go tests, the identity test once more as root where root is available
# without a password, and the darwin/arm64 build the Python guards of tests/platform/launcher read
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
if [ "$(id -u)" = 0 ]; then
  build/identity.test -test.run '^TestDropAsRoot$' -test.v
elif sudo -n true 2> /dev/null; then
  sudo -n build/identity.test -test.run '^TestDropAsRoot$' -test.v
else
  echo "launcher-check: no root without a password here; TestDropAsRoot ran as a skip"
fi
GOOS=darwin GOARCH=arm64 "$go" build -trimpath -buildvcs=false -ldflags '-s -w -buildid=' \
  -o build/agent-launcher-darwin-arm64 ./cmd/agent-launcher
echo "launcher-check: passed"
