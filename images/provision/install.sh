#!/bin/bash
# Stage-2 provisioning of the golden image (docs/platform/spec/05-runner.md sections 3.1, 4.1-4.3, 5.1, 8, 15).
#
# Runs as root inside the build VM after `limactl start` finished the slim step (golden.yaml), from a copy of this
# repository's `images/` and `src/agent_guest/` (bundle layout of images/README.md):
#   sudo bash <bundle>/images/provision/install.sh [--test-model-port PORT]
# --test-model-port builds a TEST_MODE golden: the platform user may also reach the model double on that port of
# the Lima host gateway. Idempotent: every step can run again; /var/lib/agent-golden.done ends it early.
set -euo pipefail
umask 022

GUARD=/var/lib/agent-golden.done
BUNDLE=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
IMAGES=$BUNDLE/images
FILES=$IMAGES/files
CACHE=/var/cache/agent-golden
CIDATA=${AGENT_GOLDEN_CIDATA:-/mnt/lima-cidata}
TEST_MODEL_PORT=

log() { echo "agent-golden: $*"; }
die() {
  echo "agent-golden: $*" >&2
  exit 1
}

while [ $# -gt 0 ]; do
  case $1 in
  --test-model-port)
    [ $# -ge 2 ] || die "--test-model-port needs a port"
    TEST_MODEL_PORT=$2
    shift 2
    ;;
  *) die "unknown argument $1" ;;
  esac
done
if [ -n "$TEST_MODEL_PORT" ] && ! [[ "$TEST_MODEL_PORT" =~ ^[1-9][0-9]{0,4}$ && "$TEST_MODEL_PORT" -le 65535 ]]; then
  die "--test-model-port must be a TCP port"
fi
[ "$(id -u)" -eq 0 ] || die "must run as root"
if [ -f "$GUARD" ]; then
  recorded=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["test_model_port"] or "")' \
    /var/lib/agent-golden/install.json)
  [ "$recorded" = "$TEST_MODEL_PORT" ] || die "already provisioned with test model port '$recorded'"
  log "already provisioned ($GUARD)"
  exit 0
fi
[ -f /var/lib/agent-golden/slim.done ] || die "the slim step of golden.yaml did not finish"
# For the rest of this boot the guest services may start without the boot hardening (agent-guest-harden.service).
touch /run/agent-golden-build
[ -d "$BUNDLE/src/agent_guest" ] || die "bundle without src/agent_guest: $BUNDLE"
# A bundle packed on macOS may carry AppleDouble files (._name); they must never reach the image.
find "$BUNDLE/images" "$BUNDLE/src" -name '._*' -type f -delete

version() { python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$IMAGES/versions.json" "$1"; }

# fetch URL SHA256 FILE: download once into the cache and verify the pinned digest.
fetch() {
  local url=$1 sha=$2 dest=$CACHE/$3
  if [ ! -f "$dest" ] || ! echo "$sha  $dest" | sha256sum -c --status; then
    curl -fsSL --retry 3 -o "$dest.part" "$url"
    echo "$sha  $dest.part" | sha256sum -c --status || die "sha256 mismatch for $url"
    mv -f "$dest.part" "$dest"
  fi
  echo "$dest"
}

lima_user=$(sed -n 's/^LIMA_CIDATA_USER=//p' "$CIDATA/lima.env" 2>/dev/null | tr -d "\"'" || true)
lima_user=${lima_user:-${SUDO_USER:-}}
id -u "$lima_user" >/dev/null 2>&1 || die "Lima default user not found"

install -d -m 0755 "$CACHE" /var/lib/agent-golden

log "packages"
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1
apt-get -o DPkg::Lock::Timeout=300 update -q
# systemd-zram-generator: compressed swap in RAM from etc/systemd/zram-generator.conf at every boot (ADR-364 addendum 1)
apt-get -o DPkg::Lock::Timeout=300 install -y -q --no-install-recommends tmux nftables acl ca-certificates curl xz-utils libatomic1 \
  systemd-zram-generator

log "node $(version node)"
node_version=$(version node)
node_dir=/opt/node-v$node_version-linux-arm64
if [ ! -x "$node_dir/bin/node" ]; then
  tarball=$(fetch "$(version node_tarball_url)" "$(version node_tarball_sha256)" "node.tar.xz")
  rm -rf "$node_dir.part"
  install -d -m 0755 "$node_dir.part"
  tar -xJf "$tarball" -C "$node_dir.part" --strip-components=1 --no-same-owner
  mv "$node_dir.part" "$node_dir"
fi
ln -sfn "$node_dir" /opt/node
for tool in node npm npx; do ln -sfn "/opt/node/bin/$tool" "/usr/local/bin/$tool"; done
[ "$(/opt/node/bin/node --version)" = "v$node_version" ] || die "node version mismatch"

claude_version=$(version claude_code)
log "claude code $claude_version"
wrapper=$(fetch "$(version claude_code_tarball_url)" "$(version claude_code_tarball_sha256)" "claude-code.tgz")
native=$(fetch "$(version claude_code_native_tarball_url)" "$(version claude_code_native_tarball_sha256)" \
  "claude-code-native.tgz")
prefix=$CACHE/npm
rm -rf "$prefix"
# Both pinned tarballs in one offline install: the wrapper's postinstall finds the native package next to it and
# replaces its placeholder with the native binary; nothing is fetched from the registry.
PATH=/opt/node/bin:$PATH npm install --global --prefix "$prefix" --cache "$CACHE/npm-cache" --offline --no-audit \
  --no-fund --no-update-notifier "$native" "$wrapper"
binary=$(realpath "$prefix/bin/claude")
head -c 4 "$binary" | grep -q 'ELF' || die "npm did not install the native Claude Code binary ($binary)"
install -d -m 0755 /opt/claude
install -m 0755 -o root -g root "$binary" /opt/claude/claude
ln -sfn /opt/claude/claude /usr/local/bin/claude
/opt/claude/claude --version | grep -q "^$claude_version " || die "claude version mismatch"
rm -rf /root/.npm /root/.claude /root/.claude.json
python3 -I - "$claude_version" >/opt/claude/install.json <<'PY'
import hashlib, json, sys
with open("/opt/claude/claude", "rb") as handle:
    digest = hashlib.sha256(handle.read()).hexdigest()
package = f"@anthropic-ai/claude-code-linux-arm64@{sys.argv[1]}"
print(json.dumps({"version": sys.argv[1], "path": "/opt/claude/claude", "package": package, "sha256": digest},
                 sort_keys=True))
PY
chmod 0644 /opt/claude/install.json
rm -rf "$prefix"

# install_runtime KEY DIR BINARY VERSION_LINE SUBCOMMAND: a further agent program (ADR-1027) from its pinned release
# archive (`<KEY>`, `<KEY>_tarball_url|_sha256|_member|_member_size` in versions.json) to DIR/BINARY, root-owned, with
# DIR/install.json recording the archive provenance and the binary's digest; its automatic update is never run. The
# golden build probes the result again before it attests the program in build.json (`agent_runner.vm.golden`).
install_runtime() {
  local key=$1 dir=$2 binary=$3 line=$4 subcommand=$5
  local rt_version rt_url rt_sha256 rt_member rt_member_size rt_archive rt_stage
  rt_version=$(version "$key")
  rt_url=$(version "${key}_tarball_url")
  rt_sha256=$(version "${key}_tarball_sha256")
  rt_member=$(version "${key}_tarball_member")
  rt_member_size=$(version "${key}_tarball_member_size")
  log "$key $rt_version"
  rt_archive=$(fetch "$rt_url" "$rt_sha256" "$key.tar.gz")
  rt_stage=$CACHE/$key
  rm -rf "$rt_stage"
  install -d -m 0755 "$rt_stage"
  # Read exactly the pinned regular member instead of asking tar to materialise archive paths. Extra members,
  # links, devices and a payload whose size differs from the release pin all make provisioning fail closed.
  python3 -I - "$rt_archive" "$rt_member" "$rt_member_size" "$rt_stage/$binary" <<'PY'
import os, shutil, sys, tarfile

archive_path, expected_name, expected_size_text, target = sys.argv[1:]
expected_size = int(expected_size_text)
with tarfile.open(archive_path, mode="r:gz") as archive:
    members = archive.getmembers()
    if len(members) != 1 or members[0].name != expected_name or not members[0].isreg():
        raise SystemExit("runtime archive does not contain exactly the pinned regular member")
    member = members[0]
    if member.size != expected_size:
        raise SystemExit("runtime archive member size is invalid")
    source = archive.extractfile(member)
    if source is None:
        raise SystemExit("runtime archive member is unreadable")
    with source, open(target, "xb") as output:
        shutil.copyfileobj(source, output)
        if output.tell() != expected_size:
            raise SystemExit("runtime archive member size is invalid")
os.chmod(target, 0o755)
PY
  install -d -m 0755 "$dir"
  rm -f "$dir/$binary" "$dir/install.json"
  install -m 0755 -o root -g root "$rt_stage/$binary" "$dir/$binary"
  [ "$(HOME=/nonexistent "$dir/$binary" --version)" = "${line}${rt_version}" ] || die "$key version mismatch"
  # shellcheck disable=SC2086 # the subcommand is a fixed word list of this script
  HOME=/nonexistent "$dir/$binary" $subcommand --help >/dev/null || die "$key $subcommand probe failed"
  python3 -I - "$rt_version" "$rt_url" "$rt_sha256" "$rt_member" "$dir/$binary" >"$dir/install.json" <<'PY'
import hashlib, json, sys

with open(sys.argv[5], "rb") as handle:
    binary_sha256 = hashlib.sha256(handle.read()).hexdigest()
print(json.dumps({
    "archive": {"member": sys.argv[4], "sha256": sys.argv[3], "url": sys.argv[2]},
    "binary_sha256": binary_sha256,
    "path": sys.argv[5],
    "version": sys.argv[1],
}, sort_keys=True))
PY
  chmod 0644 "$dir/install.json"
  rm -rf "$rt_stage"
}

# The second agent program (carried over from #431 by joshuakrueger-dfx) and the third one (ADR-1027).
install_runtime codex /opt/codex codex "codex-cli " app-server
codex_version=$(version codex)
install_runtime agy /opt/agy agy "" acp
agy_version=$(version agy)

log "users and groups"
getent group agent-ctl >/dev/null || groupadd --system agent-ctl
if ! id -u platform >/dev/null 2>&1; then
  useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin platform
fi
gpasswd -M "$lima_user" agent-ctl >/dev/null
# The account of the main orchestrator's agent tool (05-runner.md section 17.4): no login, no home, no network.
getent group agent-orch >/dev/null || groupadd --system agent-orch
if ! id -u agent-orch >/dev/null 2>&1; then
  useradd --system --gid agent-orch --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin agent-orch
fi

log "guest agent"
install -d -m 0755 -o root -g root /opt/agent-guest /opt/agent-guest/harness
rm -rf /opt/agent-guest/harness/topics /opt/agent-guest/harness/operations
install -d -m 0755 -o root -g root /opt/agent-guest/harness/topics /opt/agent-guest/harness/operations
rm -rf /opt/agent-guest/agent_guest
cp -R "$BUNDLE/src/agent_guest" /opt/agent-guest/agent_guest
find /opt/agent-guest/agent_guest -name __pycache__ -type d -prune -exec rm -rf {} +
python3 -I -m compileall -q /opt/agent-guest/agent_guest
chown -R root:root /opt/agent-guest
find /opt/agent-guest/agent_guest -type d -exec chmod 0755 {} +
find /opt/agent-guest/agent_guest -type f -exec chmod 0644 {} +
install -m 0644 -o root -g root "$IMAGES/mcp.json" /opt/agent-guest/mcp.json
install -m 0644 -o root -g root "$IMAGES/harness/RULES.md" /opt/agent-guest/harness/RULES.md
# The reference of the rules, read with the platform tool get_reference (ADR-2944).
install -m 0644 -o root -g root "$IMAGES"/harness/topics/*.md /opt/agent-guest/harness/topics/
install -m 0644 -o root -g root "$IMAGES"/harness/operations/*.md /opt/agent-guest/harness/operations/
install -m 0644 -o root -g root "$IMAGES/mcp-orchestrator.json" /opt/agent-guest/mcp-orchestrator.json

# The sampling profiler of the operator's capture (agent_guest/profiler.py, 05-runner.md section 5.6): the binary of
# the pinned wheel, nothing fetched at capture time; only root (the control process) may run it.
py_spy_version=$(version py_spy)
log "py-spy $py_spy_version"
wheel=$(fetch "$(version py_spy_wheel_url)" "$(version py_spy_wheel_sha256)" "py-spy.whl")
rm -rf "$CACHE/py-spy"
python3 -I -m zipfile -e "$wheel" "$CACHE/py-spy"
install -d -m 0700 -o root -g root /opt/agent-guest/bin
install -m 0700 -o root -g root "$CACHE/py-spy/py_spy-$py_spy_version.data/scripts/py-spy" /opt/agent-guest/bin/py-spy
[ "$(/opt/agent-guest/bin/py-spy --version)" = "py-spy $py_spy_version" ] || die "py-spy version mismatch"

# The transcription of Telegram voice messages (ADR-835 section 3, agent_guest/transcribe.py): whisper.cpp (MIT) built
# from its pinned source, the multilingual model `small` (MIT) and opusdec (opus-tools) for the OGG/Opus audio; readable
# by every account (the guest runs it with a dynamic user). Every package the build tools' install adds is purged by
# name again after the build.
whisper_version=$(version whisper_cpp)
log "whisper.cpp $whisper_version"
apt-get -o DPkg::Lock::Timeout=300 install -y -q --no-install-recommends opus-tools libgomp1
apt-mark manual opus-tools libgomp1 >/dev/null
# The installed packages by name (`dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n'`, only the lines of status
# `ii`: not a package that left only its configuration), before and after the build tools' install: their difference is
# exactly what that install added. The list before it is written once, before the first try of that install, and kept
# in the cache until the purge, so a run cut short anywhere before the purge - also inside the install - leaves it to
# the next run, which diffs against it again; the differences found are kept as well (`build_list`).
installed_packages() {
  dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' | awk '$1 == "ii" { print $2 }' | LC_ALL=C sort -u
}
build_before=$CACHE/whisper-packages-before
build_list=$CACHE/whisper-build-packages
if [ ! -f "$build_before" ]; then
  installed_packages >"$build_before.part"
  mv -f "$build_before.part" "$build_before"
fi
apt-get -o DPkg::Lock::Timeout=300 install -y -q --no-install-recommends build-essential cmake
LC_ALL=C comm -13 "$build_before" <(installed_packages) >>"$build_list"
build_packages=$(LC_ALL=C sort -u "$build_list")
source_tarball=$(fetch "$(version whisper_cpp_tarball_url)" "$(version whisper_cpp_tarball_sha256)" "whisper.cpp.tar.gz")
model=$(fetch "$(version whisper_model_url)" "$(version whisper_model_sha256)" "ggml-small.bin")
rm -rf "$CACHE/whisper.cpp"
install -d -m 0755 "$CACHE/whisper.cpp"
tar -xzf "$source_tarball" -C "$CACHE/whisper.cpp" --strip-components=1 --no-same-owner
# GGML_NATIVE=OFF: built for the architecture, not for the build VM's CPU, so the golden runs on every device's CPU
cmake -S "$CACHE/whisper.cpp" -B "$CACHE/whisper.cpp/build" -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
  -DGGML_NATIVE=OFF -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF -DWHISPER_SDL2=OFF -DWHISPER_CURL=OFF >/dev/null
cmake --build "$CACHE/whisper.cpp/build" -j "$(nproc)" --target whisper-cli >/dev/null
install -d -m 0755 -o root -g root /opt/agent-transcribe
install -m 0755 -o root -g root "$CACHE/whisper.cpp/build/bin/whisper-cli" /opt/agent-transcribe/whisper-cli
install -m 0644 -o root -g root "$model" /opt/agent-transcribe/ggml-small.bin
rm -rf "$CACHE/whisper.cpp"
# the purge of exactly the packages the build tools' install added, by name: the compiler, `make`, `cmake` and their
# dependencies leave the image, and no package another step installed is taken (no `--autoremove`, which would also take
# a package another step installed as a dependency and no one marked manual)
if [ -n "$build_packages" ]; then
  # shellcheck disable=SC2086 # one word per package name
  apt-get -o DPkg::Lock::Timeout=300 purge -y -q $build_packages
fi
left=$(LC_ALL=C comm -12 <(printf '%s\n' "$build_packages") <(installed_packages))
[ -z "$left" ] || die "build packages left in the image: $left"
# and the purge took nothing the image had before the build tools' install
gone=$(LC_ALL=C comm -23 "$build_before" <(installed_packages))
[ -z "$gone" ] || die "packages of the image purged with the build tools: $gone"
rm -f "$build_list" "$build_before"
/opt/agent-transcribe/whisper-cli --help >/dev/null 2>&1 || die "whisper-cli does not run"
command -v opusdec >/dev/null || die "opusdec is missing"

# The agent tool of the main orchestrator (05-runner.md section 17.4, key-model.md KM-37): its sources from the bundle
# and its pinned wheels, unpacked (no pip in the image); readable and executable only by root and agent-orch.
log "agent tool"
TOOL_WHEELS="anyio certifi cffi cryptography h11 httpcore httpx idna pycparser typing_extensions"
tool_dir=/opt/agent-orch
rm -rf "$tool_dir.part"
install -d -m 0755 "$tool_dir.part/lib/agent_cli" "$tool_dir.part/bin"
for wheel in $TOOL_WHEELS; do
  file=$(fetch "$(version "tool_wheel_${wheel}_url")" "$(version "tool_wheel_${wheel}_sha256")" "$wheel.whl")
  python3 -I -m zipfile -e "$file" "$tool_dir.part/lib"
done
for part in agent_platform agent_runner agent_guest; do
  [ -d "$BUNDLE/src/$part" ] || die "bundle without src/$part"
  cp -R "$BUNDLE/src/$part" "$tool_dir.part/lib/$part"
done
install -m 0644 "$BUNDLE/src/agent_cli/__init__.py" "$BUNDLE/src/agent_cli/keys.py" "$tool_dir.part/lib/agent_cli/"
install -m 0755 "$IMAGES/orchestrator/agent-platform" "$tool_dir.part/bin/agent-platform"
find "$tool_dir.part" -name __pycache__ -type d -prune -exec rm -rf {} +
python3 -I -m compileall -q "$tool_dir.part/lib"
chown -R root:agent-orch "$tool_dir.part"
find "$tool_dir.part" -type d -exec chmod 0750 {} +
find "$tool_dir.part/lib" -type f -exec chmod 0640 {} +
chmod 0750 "$tool_dir.part/bin/agent-platform"
rm -rf "$tool_dir"
mv "$tool_dir.part" "$tool_dir"
runuser -u agent-orch -- /usr/bin/python3 -I -c "$(cat <<'PY'
import sys
sys.path.insert(0, "/opt/agent-orch/lib")
import agent_platform.cli, agent_platform.relay, httpx
from cryptography.hazmat.primitives.asymmetric import x25519
x25519.X25519PrivateKey.generate()
PY
)" || die "the agent tool does not load as agent-orch"

# The cryptography library of the guest agent's boot key (ADR-538 section 3, key-model.md KM-37): the pinned wheels
# that X25519 and HPKE need, the same ones the agent tool gets, unpacked once more for the control process alone. It
# runs as root, and the tree is root's with no access for group or others, so neither the API process (platform) nor
# agent-orch nor a session account can import the library from it or read it.
log "guest cryptography"
GUEST_WHEELS="cffi cryptography pycparser"
crypto_dir=/opt/agent-guest/crypto
rm -rf "$crypto_dir.part"
install -d -m 0700 -o root -g root "$crypto_dir.part"
for wheel in $GUEST_WHEELS; do
  file=$(fetch "$(version "tool_wheel_${wheel}_url")" "$(version "tool_wheel_${wheel}_sha256")" "$wheel.whl")
  python3 -I -m zipfile -e "$file" "$crypto_dir.part"
done
python3 -I -m compileall -q "$crypto_dir.part"
chown -R root:root "$crypto_dir.part"
chmod -R go-rwx "$crypto_dir.part"
rm -rf "$crypto_dir"
mv "$crypto_dir.part" "$crypto_dir"
# as the control process starts (agent-guest-control.service): the boot key is made with the pinned library and opens
# what is sealed to it
(cd /opt/agent-guest && /usr/bin/python3 -E -s -c "$(cat <<'PY'
from agent_guest import bootkey
key = bootkey.create("/opt/agent-guest/crypto")
import cryptography
from cryptography.hazmat.primitives import hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
assert cryptography.__file__.startswith("/opt/agent-guest/crypto/"), cryptography.__file__
suite = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)
sealed = suite.encrypt(b"golden", X25519PublicKey.from_public_bytes(key.public), info=b"agent-golden")
assert key.open(b"agent-golden", sealed) == b"golden"
PY
)") || die "the guest agent cannot make its boot key"
for account in platform agent-orch nobody; do
  if runuser -u "$account" -- /usr/bin/test -r "$crypto_dir" ||
    runuser -u "$account" -- /usr/bin/test -x "$crypto_dir"; then
    die "$account can reach $crypto_dir"
  fi
done

log "managed settings"
install -d -m 0755 -o root -g root /etc/claude-code
(cd /opt/agent-guest && python3 -E -s -m agent_guest.sandbox.settings --output /etc/claude-code/managed-settings.json)

log "system files"
(cd "$FILES" && find etc usr -type f) | while read -r path; do
  mode=0644
  case $path in *.sh) mode=0755 ;; esac
  install -D -m "$mode" -o root -g root "$FILES/$path" "/$path"
done
rm -f /etc/nftables.d/agent-sessions.test.nft
if [ -n "$TEST_MODEL_PORT" ]; then
  gateway=$(getent ahostsv4 host.lima.internal | awk 'NR == 1 { print $1 }' || true)
  [ -n "$gateway" ] || die "host.lima.internal does not resolve"
  sed -e "s/@GATEWAY@/$gateway/" -e "s/@PORT@/$TEST_MODEL_PORT/" "$FILES/fragments/agent-sessions.test.nft.in" \
    >/etc/nftables.d/agent-sessions.test.nft
  chmod 0644 /etc/nftables.d/agent-sessions.test.nft
  log "TEST_MODE: model double port $TEST_MODEL_PORT on the host gateway"
fi
nft -c -f /etc/nftables.conf

log "session mount"
install -d -m 0711 -o root -g root /srv/sessions
fstab_line=$(grep -v '^#' "$FILES/fragments/fstab")
grep -qxF "$fstab_line" /etc/fstab || echo "$fstab_line" >>/etc/fstab
systemctl daemon-reload
mountpoint -q /srv/sessions || mount /srv/sessions
for option in noexec nosuid nodev; do
  findmnt -n -o OPTIONS /srv/sessions | tr ',' '\n' | grep -qx "$option" || die "/srv/sessions lacks $option"
done

log "session folder encryption"
# ADR-776 section 4: the guest encrypts each session directory with an fscrypt v2 policy under a key of the session
# (agent_guest/fscrypt.py), so the root file system the session mount lies on needs ext4's `encrypt` feature. It is set
# on the mounted file system and kept by every clone of the golden.
root_dev=$(findmnt -n -o SOURCE /)
[ "$(findmnt -n -o FSTYPE /)" = ext4 ] || die "the root file system is not ext4"
if ! tune2fs -l "$root_dev" | grep -q '^Filesystem features:.*\bencrypt\b'; then
  tune2fs -O encrypt "$root_dev" >/dev/null
fi
tune2fs -l "$root_dev" | grep -q '^Filesystem features:.*\bencrypt\b' || die "$root_dev lacks the encrypt feature"

log "services"
# The image's kernel settings (no executable memfd, ADR-045) apply now, for the self-test of this build, and at boot.
sysctl -q -p /etc/sysctl.d/60-agent-guest.conf
[ "$(cat /proc/sys/vm/memfd_noexec)" = 2 ] || die "vm.memfd_noexec is not 2"
systemd-tmpfiles --create /etc/tmpfiles.d/agent-guest.conf
# enabled for every boot and loaded now by the restart; no `--now`, which needs a running service manager, so the same
# step also runs in the chroot of a build VM (agent_runner.vm.golden_chroot), where the restart is a no-op
systemctl enable nftables.service
systemctl restart nftables.service
systemctl enable agent-guest-harden.service agent-guest-control.service agent-guest-api.service

python3 -I - "$claude_version" "$codex_version" "$agy_version" "$node_version" "$TEST_MODEL_PORT" \
  >/var/lib/agent-golden/install.json <<'PY'
import json, sys
port = sys.argv[5]
print(json.dumps({"agy": sys.argv[3], "claude_code": sys.argv[1], "codex": sys.argv[2], "node": sys.argv[4],
                  "test_mode": bool(port), "test_model_port": int(port) if port else None}, sort_keys=True))
PY
rm -rf "$CACHE"
apt-get clean
touch "$GUARD"
log "done"
