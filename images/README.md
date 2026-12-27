# Golden image definition

Declarative definition of the golden Lima VM of the platform runner (docs/platform/spec/05-runner.md sections 3.1,
4.1–4.3, 5.1, 8 and 15; ADR-008, ADR-009).
The build itself is `agent-runner image build` (VM-01); this directory is
its input.

- Path: `golden.yaml`
  - Content: Lima template: Lima ≥ 2.3.0, `vz`, aarch64, Ubuntu 24.04 arm64 pinned by URL and digest, no mounts, no containerd, only the control-socket forward, parameter `AGENT_GUEST_CONTROL_TOKEN`, Lima provisioning (slim step, token hand-over)
- Path: `versions.json`
  - Content: Pins: Claude Code version and the sha256 of its npm wrapper and native linux-arm64 tarballs, Codex version and exact linux-arm64 musl archive member name/size/URL/sha256, `agy` version and exact linux-arm64 archive member name/size/URL/sha256 (`agy_*`, ADR-1027), Node LTS version and tarball sha256, Ubuntu image URL and digest,
    URL and sha256 of every wheel of the main orchestrator's agent tool (`tool_wheel_<name>_url`, `tool_wheel_<name>_sha256`), the whisper.cpp version with the URL and sha256 of its source tarball and of the model `ggml-small.bin` (`whisper_cpp*`, `whisper_model_*`; ADR-835)
- Path: `files/usr/local/lib/agent-transcribe/transcribe.sh`
  - Content: The transcription of a Telegram voice message (ADR-835; below), run by the guest in a transient unit of its own
- Path: `provision/10-slim.sh`
  - Content: Lima system provisioning: slim steps of Spike A, guarded by `/var/lib/agent-golden/slim.done`
- Path: `provision/install.sh`
  - Content: Stage-2 installer (below), guarded by `/var/lib/agent-golden.done`
- Path: `provision/chroot-build.sh`
  - Content: The builder of the golden in a Linux build VM without KVM (ML-05 part 2 step 3, `agent_runner.vm.golden_chroot`): the pinned base image as a raw disk, the two steps above run unchanged in a chroot of it, a compressed qcow2 with its SHA-256 and size; called by nothing yet
- Path: `files/etc/…`, `files/usr/…`
  - Content: Installed verbatim (root, 0644, scripts 0755): nftables, systemd units, tmpfiles, the harden script and its sudoers template
- Path: `files/fragments/`
  - Content: Fragments the installer merges: fstab line of `/srv/sessions`, TEST_MODE nftables rule
- Path: `mcp.json`, `harness/RULES.md`
  - Content: Installed to `/opt/agent-guest/`
- Path: `harness/topics/<topic>.md`, `harness/operations/<operation type>.md`
  - Content: The reference of the rules (ADR-2944), installed beside `RULES.md`; a session reads one file at a time with the platform tool `get_reference`.
    Each file starts with the line `<!-- when: ... -->`, which says when to read it.
- Path: `mcp-orchestrator.json`
  - Content: The second MCP server of the main orchestrator's session (`/mcp-orchestrator`), installed to `/opt/agent-guest/`; the guest adds it to that session only after the claim (05-runner.md §17.5)
- Path: `orchestrator/agent-platform`
  - Content: Launcher of the agent tool in the guest (`/opt/agent-orch/bin/agent-platform`, isolated interpreter)

## Build contract

```sh
limactl create -y --name=<prefix>golden-build-<hex> [--cpus N --memory GiB --disk GiB] images/golden.yaml
limactl start -y <prefix>golden-build-<hex>                    # runs provision/10-slim.sh
COPYFILE_DISABLE=1 tar -cf - images src/agent_guest src/agent_platform src/agent_runner src/agent_cli/__init__.py \
  src/agent_cli/keys.py | limactl shell --workdir / <vm> sudo bash -c \
  'mkdir -p /tmp/agent-golden && tar -xf - -C /tmp/agent-golden --no-same-owner'
limactl shell --workdir / <vm> sudo bash /tmp/agent-golden/images/provision/install.sh [--test-model-port PORT]
```

The installer installs `tmux nftables acl` (+ `libatomic1` for Node), Node from the pinned tarball to `/opt/node`,
Claude Code from both pinned npm tarballs (offline `npm install --global` into a scratch prefix) to
`/opt/claude/claude` (`/opt/claude/install.json` records path, source package and sha256), and the further agent
programs of ADR-1027 (`install_runtime`) from their checksum-verified official archives by copying each archive's sole
exact regular member: Codex to `/opt/codex/codex`, `agy` to `/opt/agy/agy` (`<dir>/install.json` records the archive
provenance and binary digest; no symlink or extra archive member is accepted; no automatic update is ever run).
It
copies `src/agent_guest` to `/opt/agent-guest/agent_guest` (root, directories 0755,
files 0644), generates
`/etc/claude-code/managed-settings.json` with `agent_guest.sandbox.settings`, creates the `platform` user and the
`agent-ctl` group (Lima default user only), mounts `/srv/sessions` (`noexec,nosuid,nodev`, fstab), loads the
nftables rules (`nft -c` first) and enables `agent-guest-harden`, `agent-guest-control` and `agent-guest-api`.
`--test-model-port` builds a TEST_MODE golden: the `platform` user may also reach that port on the Lima host gateway
(resolved from `host.lima.internal` at build time); `/var/lib/agent-golden/install.json` records the mode.

The installer does not start the guest services.
Every clone starts them at boot after
`agent-guest-harden.service`, which replaces cloud-init's sudo grant by the image's own rule (the Lima default user -
the runner account on the host - may only restart the guest services, `sudoers.in`; it has root, `sudoers-operator-root.in`,
only when the runner hands over the parameter `AGENT_GUEST_OPERATOR_ROOT=on`: its setting `GUEST_OPERATOR_ROOT`, on by
default only on platform devices; ADR-465 section 6 and its addendum) and moves
the control token from the Lima parameter to `/etc/agent-guest/control-token` (root 0600); both services require
the harden unit, so a failed hardening leaves them stopped.
During the build the installer writes the flag
`/run/agent-golden-build`, which skips the harden unit until the next boot: a build that needs the services for its
smoke tests writes a temporary token to `/etc/agent-guest/control-token`, starts them with `systemctl start`, keeps
its own sudo, and stops them and deletes that token before `limactl stop`.
The installer refuses to run before the slim
step finished and deletes AppleDouble files (`._*`) a macOS `tar` may add to the bundle.

`agent-runner image build` (VM-01) follows this contract with a bundle that also carries the JSON contracts the
guest validates against (copied to `/opt/agent-guest/contracts` after the installer), writes `exec-paths.json` and
`build.json`, probes each installed further program's version and server subcommand (`app-server`, `acp`), runs the
smoke tests, and removes the empty `sock/` directory Lima leaves in the stopped instance
(`limactl clone` cannot copy it); docs/platform/decisions/VM-01.md.

Only a successful probe adds the program's attestation to `build.json` (`codex_app_server`, `antigravity_cli`:
capability `<program>-<pinned version>` and the full verified archive digest); a missing pin fails the build at the
program's step.
On every WebSocket connection the runner announces `agent.codex-app-server` and
`agent.antigravity-cli` only when the current `ready` row still names the same image as its host-side build record and
that record has the exact attestation for the checkout's current pins of that program - an announcement of what the
device can run, never a choice (ADR-1027).
Missing, stale or malformed optional metadata omits the feature, so older or
unattested devices stay unavailable.
ADR-021: the record must also name the program in `atk_passed`, which the build
copies from `atk-gate.json` only for a program whose attack-suite acceptance run passed for exactly its pins
(`docs/platform/atk/PROGRAMS.md`; today only `codex_app_server` has, ADR-1911).

Clones: `limactl start -y --set '.param.AGENT_GUEST_CONTROL_TOKEN="<token>"' <clone>`; the runner then removes the
parameter from the instance configuration on the host (05-runner.md section 3.2).

## The transcription of Telegram voice messages (ADR-835)

The hosted orchestrator's guest transcribes a voice message of a linked Telegram account offline
(`src/agent_guest/transcribe.py`).
The image carries for it, readable by every account:

- `/opt/agent-transcribe/whisper-cli`: whisper.cpp (MIT) of `whisper_cpp` in `versions.json`, built by `install.sh` from
  its pinned source tarball (`GGML_NATIVE=OFF`; whisper and ggml linked into it with `BUILD_SHARED_LIBS=OFF`, while it
  still links the system's C and C++ libraries and `libgomp1` dynamically; only the target `whisper-cli`).
  The build
  tools leave the image again: `install.sh` records the installed packages before and after it installs
  `build-essential` and `cmake`, purges exactly that difference by name after the build (the compiler, `make`, `cmake`
  and their dependencies; no `--autoremove`) and fails when one of them is left or when the purge took a package the
  image had before the build tools' install;
- `/opt/agent-transcribe/ggml-small.bin`: the multilingual Whisper model `small` (MIT), pinned by URL and sha256;
- `opusdec` of the Ubuntu package `opus-tools` (BSD), for the OGG/Opus audio;
- `/usr/local/lib/agent-transcribe/transcribe.sh` (from `files/`, 0755): reads the length from the Ogg data with
  `/opt/agent-guest/agent_guest/ogg.py`, refuses more than 10 minutes (exit 3, its only use of that code), decodes to
  16 kHz WAV of two channels (`opusdec --force-stereo`: a family-1 stream, up to 8 channels, is mixed down to two; a
  family-255 stream is refused by the decoder, no transcript), checks the length again and prints the transcript.

The guest runs the script in a transient unit whose root is an empty directory of its own
(`/run/agent-transcribe/root`, made by the guest): of the image the unit sees, read-only, only `/usr/bin`, `/usr/lib`,
`/bin`, `/lib` (and `/usr/lib64`, `/lib64` where they exist), the script, `/opt/agent-transcribe` and
`/opt/agent-guest/agent_guest/ogg.py` - not `/etc`, `/var`, `/home`, `/usr/local`, `/usr/share` or the rest of
`/opt/agent-guest`.
A program the script needs lives in `/usr/bin` and its libraries in `/usr/lib`; anything elsewhere
must be added to `transcribe.SYSTEM_PATHS` or `LinuxTranscriber.visible` (ADR-835 section 3).
A program of `/usr/bin`
that is a link through `/etc/alternatives` (`awk`, `editor`, ...) does not run in the unit, since it sees no `/etc`; the
script uses none, and a Linux test checks that each of its programs resolves without such a link.
The script and the
Ogg reader are bound as required: without the reader the unit does not start, a failed call (`transcriber_unavailable`,
the voice message is handed over again), never the final `untranscribable`.

The unit writes only what is its own and gone with it: its work directory in RAM and the fresh `/run` that
`MountAPIVFS` mounts in its root (a file system in RAM of mode 1777 without a size of its own; private - the guest's
`/run` is not in it -, every file bound by `LimitFSIZE`), both counted to the unit's `MemoryMax`.
The `/tmp` and
`/var/tmp` of `PrivateTmp`, which `DynamicUser` forces on the disk without a total size, are made inaccessible
(`InaccessiblePaths=/tmp /var/tmp`) and each is an empty, read-only, `noexec` `tmpfs` of the unit's own
(`TemporaryFileSystem=/tmp:ro,noexec /var/tmp:ro,noexec`), so the unit cannot fill the guest's disk or run anything
from them.
The script writes neither `/tmp`, `/var/tmp` nor `/run`.
Its root,
`/etc`, `/var` and the bound system are read-only.

`install.sh` fails the build when `whisper-cli --help` does not run or `opusdec` is missing.
Measured with this step in a
clean `ubuntu:24.04` on aarch64: the image grows by 492.2 MB - the model 487.6 MB, the engine 2.8 MB, `opus-tools` and
`libgomp1` with their libraries 1.8 MB -, and no compiler, `make` or `cmake` is left (a purge of only the two named
packages had left 56 packages of the build, the compiler, `make` and `binutils` among them: 822.1 MB in all).

## The agent tool of the main orchestrator

The user's main orchestrator may run inside a platform session (ADR-082 §6 and §9.7; 05-runner.md §17).
Its agent tool
is part of the golden image, used only by the system account `agent-orch` (key-model.md KM-37 states the exception):

- `install.sh` creates the group and user `agent-orch` (no login, no home), unpacks the pinned wheels of
  `versions.json` (`TOOL_WHEELS`: `httpx`, `cryptography` and their dependencies, each verified against its sha256
  before use; the image has no `pip`) and copies `src/agent_platform`, `src/agent_runner` and
  `src/agent_cli/{__init__,keys}.py` of the bundle to `/opt/agent-orch/lib`, compiles them and makes the tree
  `root:agent-orch` with directories `0750` and files `0640`; then it imports the tool and draws a test key as
  `agent-orch`, so a build with a broken tool fails.
- `tmpfiles.d/agent-guest.conf` creates `/var/lib/agent-orch` (`0700`, the tool's state with the key) and
  `/run/agent-orch` (`agent-orch:platform 0710`, the tool's MCP socket for the API process only);
  `agent-sessions.nft` drops everything `agent-orch` sends (its hub requests go through the runner's relay).

**Who rebuilds the golden image.**
A change of the tool (`src/agent_platform`), of the runner modules it imports
(`src/agent_runner/crypto`, `src/agent_runner/sync`) or of a pinned wheel reaches a VM only with a new golden image:
the operator of the platform devices runs `agent-runner image build` after the release that changed them (the bundle
digest in `build.json` changes; the shared cache tag of the work-package tools does not include the tool's sources, so
a work package that changes the tool must build its golden itself).
Order of a release that changes the protocol
between them (ADR-082 Consequences): hub and web first, then the runners, then the golden image.
To move a wheel to a
new version, take the `aarch64` (or `py3-none-any`) wheel of `files.pythonhosted.org` for CPython 3.12, write its URL
and sha256 into `versions.json` and keep `TOOL_WHEELS` in `install.sh` the complete set of the tool's third-party
imports (checked by `tests/platform/images/test_provisioning.py`).

## The cryptography library of the guest agent's boot key

The guest's control process draws an X25519 boot key at each of its starts and opens items sealed to it (ADR-538
section 3, step P3; 05-runner.md §5.1; key-model.md KM-37 states the exception).
X25519 and HPKE are not in the
standard library, so the golden gives that process - and nothing else - pyca `cryptography`:

- `install.sh` unpacks the pinned wheels `cryptography`, `cffi` and `pycparser` (`GUEST_WHEELS`: the same pins of
  `versions.json` the agent tool uses, each verified against its sha256 again) into `/opt/agent-guest/crypto`,
  compiles the tree and makes it root's with no access for group or others (directories `0700`, files `0600`).
  The control process runs as root (`agent-guest-control.service`); the API process (`platform`), the agent
  tool (`agent-orch`) and every session account get no access, so none of them can import the library from there or
  read it.
  `/opt/agent-orch/lib` keeps its own copy for the agent tool.
- The build then makes a boot key as the control process does (`python3 -E -s` in `/opt/agent-guest`), checks that
  the library it loaded is the one of `/opt/agent-guest/crypto` and that the key opens an item sealed to it, and
  fails when `platform`, `agent-orch` or `nobody` can read or enter the directory.
- A wheel moved to a new version in `versions.json` moves for both uses; keep `GUEST_WHEELS` the complete set of
  `cryptography` with its dependencies (checked by `tests/platform/images/test_provisioning.py`).

## Node.js runtimes

The work image (work, test and CI VMs) carries more than one Node.js runtime.
The default runtime (`versions.json` `node`) stays the one on `PATH` (`/usr/local/bin/node`); its callers do not change.
Every further runtime is pinned in `versions.json` by version, URL and SHA-256 (today `node24`), installed by `workvm/provision.sh` after the digest check into `/opt/node-v<version>` and never put on `PATH`.
Its directory keeps the checked digest in `.workvm-tarball.sha256`, so a consumer that pins the same version and digest can compare both before it skips its own download.
A job chooses a runtime explicitly with `workvm-node`:

- `workvm-node dir 24` prints the directory of the newest runtime of that major; `24.24` and `24.24.0` select more narrowly, `default` names the default.
- `workvm-node exec 24 -- npm ci` runs a command with that runtime first on `PATH`.
- `workvm-node list` names every runtime with its version.
- A spec the image does not carry ends with exit 3, and a spec that is no version (`lts/*`, a range, a path) ends with exit 2; the caller then takes its own verified download, as an image without `workvm-node` does.
- Only a directory owned by root that nobody else may write counts, and only when its node answers with the version of the directory's name.
- The places and the owner it trusts are constants of the script, never read from the environment.
- A node that is a link, an npm that resolves outside its runtime and a node that fails, hangs or answers no version make that runtime unusable; the others stay listed and selectable.
- `exec` runs npm on the chosen runtime, because npm starts with `env node`.

The pins are part of the work image's source tag (`agent_runner.workvm.image.SOURCE_PINS`), so a changed pin builds a new image, and the smoke test runs `workvm-node selftest`.
The consumer in this repository is the Node.js step of `scripts/agent_ci_check.py` for `web/.nvmrc`.
A consumer elsewhere that pins the same version and tarball digest compares them with `.workvm-tarball.sha256` before it uses the runtime.

## CI toolchains

The work image carries the toolchains the CI of this repository installed in every run before, so a job only checks and uses them; every job is still its own VM from the image, and nothing of one job reaches another.

- PostgreSQL (`versions.json` `postgresql`, today 16) with contrib from Ubuntu's archive, without any cluster and with its service disabled: no server runs in an idle VM, and a job creates its own fresh cluster (`PG_CLUSTER_SCRIPT` of `scripts/agent_ci_check.py`).
- Rust (`versions.json` `rust`) from `rustup-init` after its SHA-256 check (`rustup_init_url`, `rustup_init_sha256`).
- rustup checks each toolchain component against the SHA-256 in the release manifest it fetches over TLS from static.rust-lang.org; it checks no signature of that manifest (removed in rustup 1.26.0), so unlike Node.js and the Python wheels the toolchain's components are not pinned by a hash of this repository.
- The toolchain lies in `/opt/rust/toolchain`, root's and read-only; a job puts its `bin` on `PATH`, keeps its own `CARGO_HOME` and builds the OPAQUE binding from its checked-out sources as before.
- Python: `workvm/python-ci.txt` is a lock of the CI's extras of `pyproject.toml` and of the build backend (`workvm/python-ci-build.in`) with SHA-256 hashes; the build checks every download against the lock and keeps the wheels in `/opt/workvm-python/wheels`.
- The build installs the locked setuptools and wheel first, by their hashes, and prepares and builds the one source distribution (pyaes) with them and without build isolation, so no build dependency comes from the index unchecked.
- A job installs from these wheels into its own virtual environment without the network and falls back to the index when the head needs other versions.
- `scripts/agent_ci_check.py` uses each toolchain only when it is complete, root's and writable by nobody else: PostgreSQL only with its server binaries, the cluster tools and a server of the pinned major; Rust only when `rustc` and `cargo` name the head's pin; otherwise, as on an older image, it installs as before.
- The pins and `python-ci.txt` are part of the source tag, and the smoke test checks the toolchains (`image.TOOLCHAINS_CHECK`).
- Regenerate the lock with pip-tools on the image's Python: `pip-compile --generate-hashes --allow-unsafe --strip-extras --extra test,platform,platform-test,login -o images/workvm/python-ci.txt pyproject.toml images/workvm/python-ci-build.in`.
