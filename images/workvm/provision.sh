#!/bin/bash
# Provisioning of the work image (docs/platform/spec/13-work-vm.md section 4, ADR-059).
#
# Runs once as root inside the image build VM, from a copy of this repository's `images/`:
#   sudo bash <bundle>/images/workvm/provision.sh
# Installs a developer's Ubuntu: build tools, Git, Python, Node, a container runtime, a browser (Playwright with
# Chromium), SSH over vsock for Lima, the job helper and the platform browser helper; no automatic package updates
# (HOT-60). Nothing is restricted for root; the session installs everything else itself. No credential is ever written into the image. Idempotent; the guard file ends it early.
set -euo pipefail
umask 022

GUARD=/var/lib/workvm-image.done
BUNDLE=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
IMAGES=$BUNDLE/images
FILES=$IMAGES/workvm/files
CACHE=/var/cache/workvm-image
PLAYWRIGHT_VERSION=1.65.1

log() { echo "workvm-image: $*"; }
die() {
  echo "workvm-image: $*" >&2
  exit 1
}

[ "$(id -u)" -eq 0 ] || die "must run as root"
if [ -f "$GUARD" ]; then
  log "already provisioned ($GUARD)"
  exit 0
fi
find "$IMAGES" -name '._*' -type f -delete

version() { python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$IMAGES/versions.json" "$1"; }

install -d -m 0755 "$CACHE"
fetch() {
  local url=$1 sha=$2 dest=$CACHE/$3
  if [ ! -f "$dest" ] || ! echo "$sha  $dest" | sha256sum -c --status; then
    curl -fsSL --retry 3 -o "$dest.part" "$url"
    echo "$sha  $dest.part" | sha256sum -c --status || die "digest mismatch for $url"
    mv "$dest.part" "$dest"
  fi
}

log "SSH over vsock"
install -m 0644 "$FILES/etc/systemd/system/sshd-vsock.socket" /etc/systemd/system/sshd-vsock.socket
install -m 0644 "$FILES/etc/systemd/system/sshd-vsock@.service" /etc/systemd/system/sshd-vsock@.service
# HOT-45: the control channel (sshd over vsock, Lima's guest agent) keeps priority over the jobs
install -m 0644 "$FILES/etc/systemd/system/workvm-control.slice" /etc/systemd/system/workvm-control.slice
install -m 0644 "$FILES/etc/systemd/system/workvm-jobs.slice" /etc/systemd/system/workvm-jobs.slice
install -d -m 0755 /etc/systemd/system/lima-guestagent.service.d
install -m 0644 "$FILES/etc/systemd/system/lima-guestagent.service.d/workvm-control.conf" \
  /etc/systemd/system/lima-guestagent.service.d/workvm-control.conf
systemctl daemon-reload
systemctl enable --now sshd-vsock.socket

# 15 GiB per vCPU: the journal grows beside the task volume, in the crypt helper's reserve (RESERVE_BYTES)
log "journal capped"
install -d -m 0755 /etc/systemd/journald.conf.d
install -m 0644 "$FILES/etc/systemd/journald.conf.d/workvm.conf" /etc/systemd/journald.conf.d/workvm.conf
systemctl restart systemd-journald

# HOT-61: no flush requests to the virtual disks (write through; 13-work-vm.md section 4). Before the packages, so
# the build itself runs without them; `image.SMOKE_SCRIPT` checks the mode on the built VM.
log "virtual disks in write-through mode"
install -m 0644 "$FILES/etc/udev/rules.d/60-workvm-write-through.rules" /etc/udev/rules.d/60-workvm-write-through.rules
udevadm control --reload
udevadm trigger --action=change --subsystem-match=block
udevadm settle

log "job helper"
install -m 0755 "$FILES/usr/local/sbin/workvm-job" /usr/local/sbin/workvm-job
install -m 0755 "$FILES/usr/local/bin/workvm-browse" /usr/local/bin/workvm-browse
install -m 0755 "$FILES/usr/local/bin/workvm-browser" /usr/local/bin/workvm-browser
install -m 0755 "$FILES/usr/local/bin/workvm-vnc" /usr/local/bin/workvm-vnc
install -d -m 0700 /var/lib/workvm/jobs
install -d -m 0755 /workspace

# ML-06: the guest's own link to the hub. The image holds the program, its unit (enabled, but it starts only in a VM
# that holds a link) and an empty state directory: no key and no link, so every clone creates its own key at its link.
log "guest link"
install -m 0755 "$FILES/usr/local/sbin/workvm-guestlink" /usr/local/sbin/workvm-guestlink
install -m 0644 "$FILES/etc/systemd/system/workvm-guestlink.service" /etc/systemd/system/workvm-guestlink.service
install -d -m 0700 /var/lib/workvm-guestlink
systemctl daemon-reload
systemctl enable workvm-guestlink.service

# ADR-657: a coding agent a session installs in the work VM writes no co-author trailer and no attribution; managed
# settings bind every installation and cannot be overridden by a user or project file.
log "managed agent settings"
install -d -m 0755 /etc/claude-code
install -m 0644 "$FILES/etc/claude-code/managed-settings.json" /etc/claude-code/managed-settings.json

log "no automatic package updates (HOT-60)"
export DEBIAN_FRONTEND=noninteractive
# The base image updates itself in the background (apt-daily, unattended-upgrades): in a work VM that installs
# packages and restarts services in the middle of a test run. Stopped (a run in progress is waited for), masked so no
# package the session installs turns them on again, and the package removed; images/no-auto-updates-check.sh checks
# the built image at the smoke step. Installed into the image: the smoke step runs after a reboot of the build VM,
# which empties /tmp and with it the bundle.
install -m 0755 "$IMAGES/no-auto-updates-check.sh" /usr/local/sbin/no-auto-updates-check
systemctl stop apt-daily.timer apt-daily-upgrade.timer apt-daily.service apt-daily-upgrade.service \
  unattended-upgrades.service 2>/dev/null || true
systemctl mask apt-daily.timer apt-daily-upgrade.timer apt-daily.service apt-daily-upgrade.service \
  unattended-upgrades.service
printf 'APT::Periodic::Update-Package-Lists "0";\nAPT::Periodic::Download-Upgradeable-Packages "0";\nAPT::Periodic::Unattended-Upgrade "0";\n' \
  >/etc/apt/apt.conf.d/99-workvm-no-auto-updates
# A stopped catch-up run or a build interrupted earlier may have left dpkg half-configured; apt refuses to remove a
# package until it is repaired.
dpkg --configure -a
# needrestart restarts the services and the units of jobs whose processes use an upgraded library after every
# package install: it killed running jobs and ran finished ones again. Removed; should a session install it again,
# it leaves the units of the work VM alone.
purge=()
for package in unattended-upgrades needrestart; do
  if dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q '^install ok installed$'; then
    purge+=("$package")
  fi
done
if [ ${#purge[@]} -gt 0 ]; then
  apt-get -o DPkg::Lock::Timeout=300 purge -y -q "${purge[@]}"
fi
install -d -m 0755 /etc/needrestart/conf.d
cat >/etc/needrestart/conf.d/90-workvm.conf <<'NEEDRESTART'
# The work VM (HOT-60): never restart a job, the control channel or the platform browser.
$nrconf{override_rc}{qr(^workvm-job-)} = 0;
$nrconf{override_rc}{qr(^sshd-vsock@)} = 0;
$nrconf{override_rc}{qr(^lima-guestagent)} = 0;
$nrconf{override_rc}{qr(^workvm-browser)} = 0;
NEEDRESTART

log "packages"
# A build interrupted earlier may have left dpkg half-configured.
dpkg --configure -a
apt-get update -q
apt-get install -y -q --no-install-recommends \
  build-essential git curl wget ca-certificates gnupg unzip zip xz-utils jq less vim-tiny nano file \
  python3 python3-venv python3-pip python3-dev python3-cryptography pipx \
  docker.io docker-compose-v2 docker-buildx \
  sqlite3 ripgrep fd-find tmux htop procps iproute2 iputils-ping dnsutils netcat-openbsd rsync openssh-client \
  pkg-config libssl-dev \
  xvfb x11vnc \
  cryptsetup-bin
systemctl enable docker.service containerd.service

# The toolchains of the repositories' CI (images/README.md, "CI toolchains"): installed once here, reused by the jobs
# (scripts/agent_ci_check.py), never shared between them - every job is its own VM from this image.
# PostgreSQL with contrib, without any cluster and without a running service: a job creates its own fresh cluster.
# This step never removes a cluster or its data. It fails closed before the install when the build VM holds any
# PostgreSQL configuration or data, tells postgresql-common before the package arrives not to create a cluster, and
# fails the build when one exists afterwards all the same; a clean second run finds nothing and passes again.
# BEGIN postgresql (tests/platform/images/test_workvm_postgresql.py runs this block with its constants replaced)
PG_CONF_DIR=/etc/postgresql-common/createcluster.d
PG_ETC_ROOT=/etc/postgresql
PG_DATA_ROOT=/var/lib/postgresql
PG_LIB_ROOT=/usr/lib/postgresql
log "PostgreSQL $(version postgresql) (no cluster, no service)"
pg_major=$(version postgresql)
for dir in "$PG_ETC_ROOT" "$PG_DATA_ROOT"; do
  if [ -d "$dir" ] && [ -n "$(find "$dir" -mindepth 1 -maxdepth 2 -print -quit)" ]; then
    # Only the empty version directories a removed cluster leaves are acceptable; any file below them is data.
    [ -z "$(find "$dir" -mindepth 1 ! -type d -print -quit)" ] ||
      die "the build VM holds PostgreSQL configuration or data in $dir; refusing to touch it"
  fi
done
if command -v pg_lsclusters >/dev/null && [ -n "$(pg_lsclusters -h)" ]; then
  die "the build VM holds a PostgreSQL cluster; refusing to touch it"
fi
install -d -m 0755 "$PG_CONF_DIR"
printf 'create_main_cluster = false\n' >"$PG_CONF_DIR/90-workvm.conf"
apt-get install -y -q --no-install-recommends "postgresql-$pg_major" postgresql-contrib postgresql-common
[ -z "$(pg_lsclusters -h)" ] || die "the package created a PostgreSQL cluster despite $PG_CONF_DIR; the image must hold none"
systemctl disable --now postgresql.service
for tool in initdb postgres pg_ctl; do
  [ -x "$PG_LIB_ROOT/$pg_major/bin/$tool" ] || die "PostgreSQL $pg_major has no $tool"
done
# END postgresql

# Rust: the pinned toolchain from rustup-init after its SHA-256 check. rustup checks each component against the
# SHA-256 of the release manifest it fetches over TLS, without a signature of that manifest (images/README.md, "CI
# toolchains"). Root's and read-only for everyone else; a job puts the toolchain's bin on PATH and keeps
# its own CARGO_HOME, so the build of the checked-out sources and its downloaded crates stay with the job.
# BEGIN rust (tests/platform/images/test_workvm_toolchains.py runs this block with its constants replaced)
RUST_ROOT=/opt/rust
log "Rust $(version rust)"
rust_version=$(version rust)
fetch "$(version rustup_init_url)" "$(version rustup_init_sha256)" rustup-init
chmod 0755 "$CACHE/rustup-init"
rm -rf "$RUST_ROOT"
RUSTUP_HOME=$RUST_ROOT/rustup CARGO_HOME=$RUST_ROOT/cargo "$CACHE/rustup-init" -y -q --no-modify-path \
  --profile minimal --default-toolchain "$rust_version"
toolchain=$(find "$RUST_ROOT/rustup/toolchains" -maxdepth 1 -name "$rust_version-*" -type d | head -n 1)
[ -n "$toolchain" ] || die "rustup installed no toolchain $rust_version"
ln -sfn "$toolchain" "$RUST_ROOT/toolchain"
rm -rf "$RUST_ROOT/rustup/downloads" "$RUST_ROOT/rustup/tmp" "$RUST_ROOT/cargo/registry"
chmod -R go-w "$RUST_ROOT"
for tool in rustc cargo; do
  [ "$("$RUST_ROOT/toolchain/bin/$tool" --version | cut -d' ' -f2)" = "$rust_version" ] || die "$tool is not $rust_version"
done
# END rust

# Python: the wheels of the CI's extras and of the build backend, each checked against the SHA-256 of
# images/workvm/python-ci.txt (a lock of pyproject.toml with hashes); a source distribution is built into a wheel here
# once. A job installs from them into its own virtual environment without the network, and falls back to the index
# when the head needs other versions.
# BEGIN python (tests/platform/images/test_workvm_toolchains.py runs this block with its constants replaced)
PY_ROOT=/opt/workvm-python
pyvenv=/tmp/workvm-python-venv
pydl=/tmp/workvm-python-download
log "Python CI wheels"
rm -rf "$PY_ROOT" "$pyvenv" "$pydl"
python3 -m venv "$pyvenv"
install -d -m 0755 "$pydl"
# The build backend first, from its own entries of the lock with their hashes: the download below prepares the
# metadata of a source distribution (pyaes has no wheel) with it instead of an isolated build environment, which would
# install an unpinned setuptools from the index.
"$pyvenv/bin/python" -I - "$IMAGES/workvm/python-ci.txt" "$pydl/build.txt" <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
blocks = re.findall(r"^((?:setuptools|wheel)==\S+(?: \\\n +--hash=sha256:[0-9a-f]{64})+)$", text, re.MULTILINE)
if sorted(block.split("==")[0] for block in blocks) != ["setuptools", "wheel"]:
    sys.exit("workvm-image: the lock lacks hashed entries of setuptools and wheel")
open(sys.argv[2], "w", encoding="utf-8").write("\n".join(blocks) + "\n")
PY
"$pyvenv/bin/pip" install -q --require-hashes --no-deps -r "$pydl/build.txt"
rm "$pydl/build.txt"
# Every pin, wheel or source distribution, checked against its hash; no build dependency comes from the index.
"$pyvenv/bin/pip" download -q --require-hashes --no-deps --no-build-isolation -r "$IMAGES/workvm/python-ci.txt" \
  -d "$pydl"
install -d -m 0755 "$PY_ROOT/wheels"
find "$pydl" -maxdepth 1 -name '*.whl' -exec mv -t "$PY_ROOT/wheels" {} +
# A source distribution is built into a wheel offline with that locked build backend.
find "$pydl" -maxdepth 1 \( -name '*.tar.gz' -o -name '*.zip' \) -print0 |
  xargs -0 -r "$pyvenv/bin/pip" wheel -q --no-index --no-deps --no-build-isolation -w "$PY_ROOT/wheels"
[ -z "$(find "$pydl" -maxdepth 1 -type f ! -name '*.tar.gz' ! -name '*.zip')" ] || die "unexpected Python download"
rm -rf "$pyvenv" "$pydl"
cp "$IMAGES/workvm/python-ci.txt" "$PY_ROOT/python-ci.txt"
chmod -R go-w "$PY_ROOT"
# END python

log "Node"
node_version=$(version node)
fetch "$(version node_tarball_url)" "$(version node_tarball_sha256)" "node-$node_version.tar.xz"
rm -rf /usr/local/lib/nodejs
install -d -m 0755 /usr/local/lib/nodejs
tar -xJf "$CACHE/node-$node_version.tar.xz" -C /usr/local/lib/nodejs --strip-components=1 --no-same-owner
for tool in node npm npx corepack; do
  ln -sf "/usr/local/lib/nodejs/bin/$tool" "/usr/local/bin/$tool"
done

# Further pinned runtimes side by side, never on PATH: a job chooses one with `workvm-node` (images/README.md,
# "Node.js runtimes"). The directory is named by the exact version, so a consumer that pins the same version and
# digest (scripts/agent_ci_check.py for web/.nvmrc, or a consumer elsewhere that compares `.workvm-tarball.sha256`)
# finds it instead of downloading it again.
log "Node $(version node24) side by side"
node24_version=$(version node24)
node24_sha256=$(version node24_tarball_sha256)
fetch "$(version node24_tarball_url)" "$node24_sha256" "node-$node24_version.tar.xz"
node24_dir=/opt/node-v$node24_version
rm -rf "$node24_dir" "$node24_dir.part"
install -d -m 0755 "$node24_dir.part"
tar -xJf "$CACHE/node-$node24_version.tar.xz" -C "$node24_dir.part" --strip-components=1 --no-same-owner
echo "$node24_sha256  node-v$node24_version-linux-arm64.tar.xz" >"$node24_dir.part/.workvm-tarball.sha256"
chmod -R go-w "$node24_dir.part"
mv "$node24_dir.part" "$node24_dir"
[ "$("$node24_dir/bin/node" --version)" = "v$node24_version" ] || die "node $node24_version version mismatch"
install -m 0755 "$FILES/usr/local/bin/workvm-node" /usr/local/bin/workvm-node
/usr/local/bin/workvm-node selftest

log "browser (Playwright $PLAYWRIGHT_VERSION with Chromium)"
export PLAYWRIGHT_BROWSERS_PATH=/opt/playwright-browsers
npm install -g --no-fund --no-audit "playwright@$PLAYWRIGHT_VERSION"
ln -sf /usr/local/lib/nodejs/bin/playwright /usr/local/bin/playwright
playwright install --with-deps chromium
chmod -R a+rX /opt/playwright-browsers
printf 'PLAYWRIGHT_BROWSERS_PATH=/opt/playwright-browsers\nNODE_PATH=/usr/local/lib/nodejs/lib/node_modules\n' \
  >/etc/environment.d/90-workvm.conf 2>/dev/null || true
cat >/etc/profile.d/90-workvm.sh <<'PROFILE'
export PLAYWRIGHT_BROWSERS_PATH=/opt/playwright-browsers
export NODE_PATH=/usr/local/lib/nodejs/lib/node_modules
PROFILE
chromium=$(find /opt/playwright-browsers -path '*chrome-linux*/chrome' -type f | head -n 1)
[ -n "$chromium" ] || die "chromium not found"
ln -sf "$chromium" /usr/local/bin/chromium

log "clean up"
apt-get clean
rm -rf "$CACHE"
/usr/local/sbin/workvm-job selftest
/usr/local/sbin/no-auto-updates-check
# The platform browser (13-work-vm.md section 13.3): start the daemon once, then leave no profile in the image.
/usr/local/bin/workvm-browser selftest
# The screen of a check for humans (ADR-106): the VNC server and the virtual display are installed.
/usr/local/bin/workvm-vnc selftest
systemctl stop workvm-browser.service 2>/dev/null || true
rm -rf /var/lib/workvm-browser /run/workvm-browser.sock
touch "$GUARD"
log "done"
