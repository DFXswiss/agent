#!/usr/bin/env bash
# The pinned Go toolchain of the launcher (ADR-2020 D-2020-1, launcher/go.mod `toolchain`): prints the path of its `go`.
# A `go` on PATH of exactly this version is used as it is; otherwise the official archive is downloaded once into
# ${LAUNCHER_GO_CACHE:-$HOME/.cache/agent-launcher-go}, checked against its SHA-256 below before it is unpacked.
# It runs under the bash 3.2 of macOS as well: no construct of a later bash (tests/platform/launcher/test_portable_shell.py).
set -euo pipefail

VERSION=go1.27.5

if found=$(command -v go 2>/dev/null) && [ "$("$found" env GOVERSION 2>/dev/null)" = "$VERSION" ]; then
  echo "$found"
  exit 0
fi
os=$(uname -s | tr '[:upper:]' '[:lower:]')
arch=$(uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/')
platform="$os-$arch"
case "$platform" in
  linux-amd64) sum=174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91 ;;
  linux-arm64) sum=6646f0fca41f88090aef3ebbfc2b93a80b33c329f16f8a140302809eea0ebbdb ;;
  darwin-amd64) sum=830cfc7aa9cac957f03908131bee2a0e0e5d5b22f1596e2b5dcdd8740e1ee597 ;;
  darwin-arm64) sum=fc3e42ad253316ca380b8c79650e5949a2070035240bcba14020400eef19d2b0 ;;
  *) sum= ;;
esac
[ -n "$sum" ] || { echo "go.sh: no pinned Go for $platform" >&2; exit 2; }
cache=${LAUNCHER_GO_CACHE:-$HOME/.cache/agent-launcher-go}
dir="$cache/$VERSION-$platform"
if [ ! -x "$dir/go/bin/go" ]; then
  mkdir -p "$cache"
  archive="$cache/$VERSION.$platform.tar.gz"
  curl -fsSL --retry 3 -o "$archive.part" "https://go.dev/dl/$VERSION.$platform.tar.gz"
  if command -v sha256sum > /dev/null; then got=$(sha256sum "$archive.part" | cut -d' ' -f1); else got=$(shasum -a 256 "$archive.part" | cut -d' ' -f1); fi
  [ "$got" = "$sum" ] || { rm -f "$archive.part"; echo "go.sh: $VERSION.$platform has SHA-256 $got, not $sum" >&2; exit 1; }
  rm -rf "$dir.part" && mkdir -p "$dir.part"
  tar -xzf "$archive.part" -C "$dir.part"
  rm -f "$archive.part"
  rm -rf "$dir" && mv "$dir.part" "$dir"
fi
echo "$dir/go/bin/go"
