"""Update one platform runner device to a release commit (docs/platform/runbooks/platform-release.md).

Runs as root on the device (`sudo -n <python> - <phase> --commit <sha>`; the release command pipes this file of the
release commit in). Standard library only: it runs before the release's own environment exists. Every runner step runs
as the runner account named in the installed LaunchDaemon (`Device.as_user`); its `agent-runner` commands and the
programs it runs from the daemon's `PATH` get the daemon's environment as launchd builds it: the account's `HOME`,
`USER`, `LOGNAME` and `SHELL`, the plist's `EnvironmentVariables` over them (`Device.with_env`). Every command runs
in `/` (`RUN_DIR`), never in the caller's working directory, which the runner account may not read.

Layout below `RELEASE_BASE` (the runner account's): `repo.git` (a bare clone), `releases/<sha>/` (a worktree of the
commit with its own `.venv`, complete once `.release-prepared` exists), `current`, a link to the active release, and
`previous`, a link to the release before it (the way back by hand: switch `current` to it and restart). The
LaunchDaemon starts `<RELEASE_BASE>/current/.venv/bin/python -m agent_runner run`, so a release is one atomic switch of
`current`. No setting is kept on a device: the base and the Python come from the installed LaunchDaemon, the rest
has defaults, and only the release command overrides them, the same for every device (`--set`, `load_conf`,
KONZEPT E-50).

Phases (`all` runs them in this order; each prints `release.<phase> … seconds=<n>`):

- `adopt`: a device whose LaunchDaemon still starts its installation's venv is switched over to this layout once,
  without a restart (`adopt`); on a switched-over device nothing (`state=adopted`). Every other phase refuses a device
  not switched over (`not_switched_over`).

- `plan`: which parts of this device the release changes - the runner (everything the daemon loads, against `current`)
  and each configured image (its bundle, against the commit it was last built from, `BUILT`) - decided by
  `scripts/release/components.py` of the release commit; one `release.component` line each with the first changed path,
  then `release.plan runner=<switch|keep> golden=<build|keep> workvm=<build|keep> host=<do|keep>` (`host`: a host part
  differs, `host_wanted`; a device with only that runs `images` and nothing else). The later phases act on it. A
  runner the plan keeps whose daemon does not run is exit 3 (`current_not_running`): nothing would switch it. A plan
  without a decision is red `plan_failed` after one line `release.plan.output <cause>` (`plan_cause`).
- `preflight`: configuration, plist, `current`, free space, `agent-runner status` (a hub connection) and `doctor`
  (no `fail`, except a `workvm_queue` `stuck` whose `granted_s` is at most `QUEUE_MOVES_S`: normal load, counted as a
  warning, `queue_moves`, ADR-953).
- `prepare` (only when the plan changes something): fetch the commit, worktree, venv, `pip install -e .[<EXTRAS>]`,
  Chromium of the login extra (`login` and Chromium only where the device has its login browser, `Device.extras`),
  `--version`. The daemon is not touched; a release without its marker is prepared again, except `current`'s.
- `switch` (`state=unchanged` when the plan keeps the runner, which it never does with `--exact` before `current` is
  the release: no drain, no restart; exit 3 `current_not_running`
  when the daemon of `current` does not run): drain the
  operations (`agent-runner operations drain`, when the running release has it; a `busy` drain
  still switches, and what still executes ends with `timeout` as before), stop the daemon and its PostgreSQL, clone
  the store (APFS `cp -c`), switch `current`, start the daemon, wait for a new hub connection (`HEALTH_TIMEOUT_S`, the
  window of `install/update.py`), then end the drain and point `previous` at the old release. The drain lasts across
  the restart: the new daemon executes nothing before it is healthy.
  On a device with work VMs whose installation changes (`workvm_host`, or fewer slots by the settings), it runs
  `workvm install` between the stop and the start (`workvm_between`), and the way back runs the previous release's.
  Red before the clone is done (drain, stop, store): the old release runs on, started again if needed, its drain ended;
  exit 1 (3 when the daemon did not stop or cannot be started again). Red after it (link, start, health): the way back
  - old `current`, start, health, drain ended - and exit 2; the store goes back to the clone only when the new daemon
  was never started (else it stays: forward-only, the clone kept for a restore by hand; a release that adds runner
  store migrations then has no way back - exit 3 `way_back_migrated`, the new daemon stopped while its drain
  holds); a failed way back exits 3. A
  switch to the commit `current` already names is green only when the daemon runs and its store records a hub
  connection (it then ends a drain left behind); otherwise exit 3 (`current_not_running`). From the stop of
  a runner for a work VM installation, else from the store clone, until it ended green or went back, a switch keeps
  `SWITCH_PENDING`; while that exists every switch is exit 3
  (`switch_unfinished`). The phase on its own ends, on a device with work VMs whose `current` is the release, with
  the proof of the work VMs (`workvm_proof`, exit 4 without it): the release command switches the other devices
  before any device runs `images`.
- `images`: `agent-runner image build` and `agent-runner workvm image build` (`IMAGES`) with the release's runner
  command, each only when the plan builds it, then recorded in `BUILT`; only once `current` is the release (its switch
  ended; a switch left unfinished is refused) or when the release keeps the runner (`not_switched`). The daemon serves
  with the ready golden meanwhile; a failed build keeps it and records nothing, so the next release builds it again
  (exit 4), and prints the last lines of the build's own output, one `release.images.<name>.output <line>` each
  (`output_tail`). A work image build the runner refuses with `workvm_image_exists` (an image of the same source tag
  was built the same day) counts as built only when `workvm image list` of the release says the ready image carries
  the release's source tag (`work_image_current`): `release.images.workvm state=current build=exists image=<name>`,
  recorded in `BUILT`, green; any other refusal stays red. Then the host parts (`host`; in `all` only on a device the
  plan changes, and the release command
  calls `images` only on those): `workvm install` as root with the daemon's settings when the device has work VMs
  (`WORKVM_QUOTA` set, the volume of the slot homes mounted at `WORKVM_HOME`, or the wrapper `WORKVM_WRAPPER`
  installed) and the installation's own code
  (`workvm_host`) changed since the release it last ran with (`--exact`: always) - without any quota: the work volume
  has none any more (#1855), and an existing volume with one is moved to a volume without it by `workvm unquota` -,
  and Claude Code
  on the host (`npm install -g` as the administrator `sudo` names) when its version is not the release's pin or, on a
  device of the legacy path (its login browser exists), when it is missing; a stripped host without it gets none (rule
  E-62, a device stripped per ADR-538 has none); and the login program of the second agent program (`program_login`,
  by the same rule: its login takes the first program's paths only, so a stripped host without it gets none) when the
  host's copy is not the release's pin for the device's architecture (`scripts/macos-package/lock.json` `codex`, the
  pin the package installs as well), downloaded, checked against its SHA-256 and installed root-owned at
  `HOST_TOOLS/bin/codex`, the runner's fixed login command (`config.PROGRAM_LOGIN_ARGV`, no device setting); and on a
  Mac the update service (`update_service`, ADR-1821 section 14), the script `self_update.py` of the release beside
  this one with a Python of its own that only root can change (`install_python`), once a release command named the
  approval keys (`RELEASE_APPROVERS`); a failure is exit 4. A `workvm
  install` that is due here, beside a runner that runs on, and changes the slot accounts runs while that runner is
  stopped (`restart`, line `release.restart`; not with `--exact`, which refuses such a change). Last, on a device
  with work VMs, the runner proves that its network boundary holds and that a real work VM starts (`workvm_proof`,
  line `release.proof workvm=proven`, or `occupied` when running test runs hold the room, else exit 4
  `workvm_proof_<cause>`).
- `cleanup`: release directories other than `current`, `previous`, `--previous` and `--commit` go.

**The central executor on the hub host** (central-executor.md §2, ADR-538 sections 1 and 2): a Linux aarch64 VM whose
runner runs as the systemd unit `UNIT` (`agent-runner service install`, `agent_runner.service.unit_text`) under an
unprivileged service account with `LOGIN_SANDBOX=container`. On Linux (`System.system_name`) the script reads that unit
instead of the LaunchDaemon (`--unit`, `read_unit`: `User=`, `Environment=`, `ExecStart=`) and runs the same phases with
these differences only (`Device.systemd`):

- the daemon is stopped, started and read with `systemctl` (`stop`, `start`, `service_state`); `adopt` rewrites the
  unit's `ExecStart=` to `current` and runs `systemctl daemon-reload`, without a restart;
- the store clone is `cp -a --reflink=auto` (no APFS clone), and `pg_ctl` is found as the runner finds it there
  (`pg_ctl`: `AGENT_PG_BIN`, the daemon's `PATH`, `PG_LINUX_DIRS`);
- no image and no work VM (the host runs no VM of any kind): `images` is `unchanged` and `workvm=not_installed`;
- the login parts belong to the central executor (ADR-538 section 2, never a legacy path): the `login` extra stays,
  without a Chromium on the host (the browser of a login runs in its container), Claude Code follows the pin and is
  installed when missing (without npm, which the host does not have: the native package `images/versions.json` pins,
  checked against its SHA-256, as root at `HUB_CLAUDE`, whose directory the unit's `PATH` searches first; a red names
  its cause, or the program and version the `PATH` finds instead), and the second agent program's login
  program follows the release's `linux-arm64` pin (the golden's musl build, `images/versions.json` `codex_tarball_*`)
  like a Mac's, installed at the same fixed path; a release without a Linux pin reports `not_pinned` (`hub_host_pin`);
- before anything changes, a switch checks that the login container image the release will run with carries the
  release's Playwright version in its label `agent.login.playwright`, which the runner requires of it
  (`login_image`): `login_image_stale` (exit 1) otherwise. A release that changes that version names the image built
  for it with the setting `LOGIN_CONTAINER_IMAGE` of the release command (`--set`): the switch writes it into the
  unit after the old daemon stopped and before the new one starts (`move_login_image`), and the way back puts the
  former image back (`back_login_image`), so neither release ever runs with an image of another version.

One run at a time on a device (`LOCK_PATH`): another run while one goes on is red `busy` (exit 1) and changes nothing.
Exit codes: 0 green, 1 red before the switch (the old release runs on, at most stopped and started again), 2 red
after the switch (previous release runs again), 3 the way back failed, is not possible or the state is not known
(look at the device; also any unexpected fault during a switch), 4 an image build failed (new runner runs on the
previous golden), or a step after a green switch failed - in `all`, or `images`/`cleanup` run on their own while
`current` is the release (the new runner runs) -, 64 usage.
Run as a program it ignores SIGHUP and writes every line to `/var/log/agent-runner-release.log` as well: when the SSH
connection of the release command drops, the step runs to its end and the log says how it ended.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import io
import json
import os
import platform
import plistlib
import posixpath
import pwd
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zlib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit

DEFAULT_BASE = "agent-release"
"""The release layout of a device `adopt` switches over: this directory beside the runner home (`AGENT_RUNNER_HOME`)."""
LOG_PATH = Path("/var/log/agent-runner-release.log")
LOCK_PATH = Path("/var/run/agent-runner-release.lock")
"""One run at a time on a device (`lock`): a run started while one still goes on (after a dropped SSH connection) is
red with `busy` instead of switching, cleaning up or restoring beside it."""
PLIST = "/Library/LaunchDaemons/swiss.dfx.agent-runner.plist"
LABEL = "swiss.dfx.agent-runner"
UNIT = "/etc/systemd/system/agent-runner.service"
"""The central executor's systemd unit on the hub host (`agent_runner.service.UNIT_NAME` below the system unit
directory)."""
UNIT_NAME = "agent-runner.service"
LINUX = "Linux"
"""`platform.system()` of the hub host: the script reads `UNIT` there, the LaunchDaemon everywhere else."""
ACTIVE = frozenset({"active", "activating", "reloading", "deactivating"})
"""The `ActiveState` values of a unit whose daemon may still run (`loaded`); only `active` with the `SubState`
`running` is a running daemon (`running`)."""
PG_LINUX_DIRS = ("/usr/lib/postgresql/16/bin", "/usr/lib/postgresql/15/bin")
"""Where the runner finds PostgreSQL on Linux after `AGENT_PG_BIN` and its `PATH` (`agent_cli.pg.HARDCODED_PG_BIN_DIRS`;
this script cannot import it): `pg_ctl` of the release looks there in the same order."""
LOGIN_IMAGE = "AGENT_RUNNER_LOGIN_CONTAINER_IMAGE"
PLAYWRIGHT_LABEL = "agent.login.playwright"
"""The label of the login container image that names its Playwright version (`agent_runner.login.container`)."""
SCREEN_LABEL = "agent.login.screen"
SCREEN_WINDOW = "window"
"""The label of a login container image whose browser runs with a window (`agent_runner.login.container.LABEL_SCREEN`);
the runner refuses an image without it."""
PLAYWRIGHT_VERSION = "import importlib.metadata as m, sys; sys.stdout.write(m.version('playwright'))"
REPO_URL = "https://github.com/DFXswiss/agent.git"
IMAGE_COMMANDS = {"golden": ("image", "build"), "workvm": ("workvm", "image", "build")}
WORKVM_IMAGE_EXISTS = "runner.error code=workvm_image_exists"
"""The line `agent-runner workvm image build` prints on stderr when the image of its name (`wimg-<yyyymmdd>-<source
tag>`) is already there (`agent_runner.workvm.image.Builder.build`): the release then asks `workvm image list` whether
the ready image is the one of the release's sources (`work_image_current`). The golden has no such refusal on the
release's path: a build without `--tag` takes the next free version (`golden.Builder._version`)."""
WORKVM_SLOTS = re.compile(r"runner\.error code=(workvm_slots_busy|workvm_slots_changed)(?: |$)")
"""The line `agent_runner.workvm.cli` `main` prints when the device has another number of slots now and going on would
end a VM that runs (`workvm_slots_busy`), or leave the runner that runs on with a boundary it does not know
(`workvm_slots_changed`): nobody asked for that, so the update waits for a person (`own_workvm`)."""
OUTPUT_LINES = 40
OUTPUT_WIDTH = 400
"""A failed image build prints the last `OUTPUT_LINES` lines of its own output, each cut to `OUTPUT_WIDTH` characters
(`images`, `output_tail`): a build refused before its first Lima step writes no `image.log`, so its error would be
lost."""
TEMPLATES = {"GOLDEN_TEMPLATE": "golden.yaml", "WORKVM_TEMPLATE": "workvm.yaml"}
"""The runner settings (`AGENT_RUNNER_<key>`) that name the templates an image is built from; `images` sets them to the
release's own `images/`, so a build is the one `BUILT` records."""
WORKVM_QUOTA = "AGENT_RUNNER_WORKVM_DISK_QUOTA_GIB"
"""The retired setting of the work volume's quota (#1855): still set on devices installed before, it only says that
the device has work VMs (`Device.workvms`); `host` runs `workvm install` without any quota."""
WORKVM_HOME = Path("/var/agent-workvm")
"""Where the volume of the slot homes hangs (`workvm.accounts.HOME_ROOT`): a device where it is mounted has work VMs
also when its daemon's settings lack `WORKVM_QUOTA`, so its work image is built and its installation kept current."""
WORKVM_SOURCES = ("images/workvm.yaml", "images/workvm", "images/no-auto-updates-check.sh", "images/versions.json")
"""The runner's tree files (`components.py` `RUNNER_TREE_FILES` and `RUNNER_PINS_FILE`), read by its work VM service
alone: on a device without work VMs a change of them alone is no runner change (`plan`)."""
BROWSERS = "ms-playwright"
"""Below the runner home: the Chromium of the `login` extra (`login.profile.BROWSERS_DIR`). A device that has none was
stripped (rule E-62, ADR-538): a release gives it neither the extra nor the browser back (`Device.extras`)."""
WORKVM_INSTALLED = ".workvm-installed"
"""Below the base: the release `workvm install` last ran with (`host`)."""
WORKVM_WRAPPER = Path("/usr/local/libexec/agent-runner-workvm-limactl")
"""The wrapper `workvm install` writes (`agent_runner.workvm.accounts.WRAPPER_PATH`; this script cannot import it):
its table names the slot accounts, and the runner counts them once, at its start (`installed_slots`)."""
WORKVM_SLOT = re.compile(r"^ *([0-9]+)\) user=([a-z_][a-z0-9_-]*) ;;$", re.MULTILINE)
WORKVM_INSTALL_S = 300
"""How long `workvm install` may take while no runner runs (`install_between`): creating the accounts and the checked
reload of the watcher take well under a minute or two. In a switch at most what the drain leaves (`install_between`)."""
UNPROVEN = ".workvm-unproven"
"""Below the base, on a device with work VMs: an update began and its runner has not proven its work VMs since
(`workvm_proof`). While it exists the device has something to do (`host_wanted`), so no later run passes it by."""
PROOF_MODULE = "src/agent_runner/workvm/proof.py"
"""A release whose runner proves its work VMs (`workvm_proof`)."""
PROOF_S = 960
"""How long the answer of `agent-runner workvm prove` may take: its own wait (`proof.WAIT_S`) and a minute."""
PROOF_CAUSES = frozenset({"starting", "slots", "image", "volume", "boundary", "no_room", "start", "delete", "silent"})
"""Why a runner could not prove its work VMs (`agent_runner.workvm.proof.CAUSES`): the red is `workvm_proof_<cause>`."""
CLAUDE_PACKAGE = "@anthropic-ai/claude-code"
UPDATE_BASE = Path("/Library/Application Support/DFXAgentRunner/update")
"""The root-owned directory of the update service (`self_update.py` `BASE`): its script, its trusted configuration and
its result."""
UPDATE_LABEL = "swiss.dfx.agent-runner.update"
UPDATE_PLIST = Path("/Library/LaunchDaemons/swiss.dfx.agent-runner.update.plist")
UPDATE_SCRIPT = "scripts/release/self_update.py"
UPDATE_URL = "https://raw.githubusercontent.com/DFXswiss/agent/{sha}/" + UPDATE_SCRIPT
"""Where the script comes from: this repository at the release commit, never the runner account's clone."""
UPDATE_LOG = "/var/log/agent-runner-update.log"
UPDATE_PYTHON = (
    "https://releases.astral.sh/github/python-build-standalone/releases/download/20261123/"
    "cpython-3.12.16%2B20261123-aarch64-apple-darwin-install_only.tar.gz",
    "4068a8a2355083e29f84138c1c6ce70654e5833424bbe79e63289031a11fd8b2",
)
"""The update service's own Python (`install_python`): address and SHA-256 of the build the runner's package ships
(`scripts/macos-package/lock.json` `python`, a test keeps both equal), here from the server of its publisher: a device
gets nothing but its own release from GitHub (KONZEPT E-93 point 11). It stands in this script, which the release
command takes from the release commit itself: the device's clone is the runner account's and could name another."""
UPDATE_PYTHON_CHECK = (
    "import argparse, base64, binascii, contextlib, dataclasses, datetime, errno, fcntl, hashlib, io, json, os, "
    "pathlib, platform, plistlib, posixpath, pwd, re, shutil, signal, ssl, stat, struct, subprocess, sys, tarfile, "
    "tempfile, time, typing, urllib.parse, urllib.request, zlib; sys.exit(sys.version_info < (3, 11))"
)
"""What the service needs of its interpreter (`python_fault`): Python 3.11, the lowest version of this package
(`requires-python`), whose `workvm install` it runs as well, and these modules of the standard library, all that this
script and `self_update.py` import (a test compares them); no other package."""
UPDATE_EVERY_S = 60
ADMIN_GROUPS = (0, 80)
"""`wheel` and `admin` of macOS: whoever is in them is root by `sudo` anyway (`foreign_python`)."""
MAX_LINKS = 40
MAX_SCRIPT = 1024 * 1024
MAX_CONFIG = 256 * 1024
"""The largest configuration the update service reads (`self_update.py` `MAX_ORDER`)."""
MAX_APPROVERS = 100
"""The most approval keys a release command names, so the configuration it writes stays far below `MAX_CONFIG`."""
UPDATE_FLOOR = "floor"
"""Below `UPDATE_BASE`: the last release a release command started to install (`self_update.py` `Place.floor`)."""
INSTALLATION = "installation"
"""Below `UPDATE_BASE`: `<release> <current>`, the approved release whose work VM installation the device has, and
the commit its runner ran then (`note_installation`). Root alone writes it, so a way back runs no other code."""
UPDATE_NOT_READY, UPDATE_RESULT = "not-ready", "result.json"
"""Below `UPDATE_BASE`: what the service leaves when it cannot trust or read its own files, and its last result."""
UPDATE_ORDER = Path("release/order.json")
"""Below the runner home: the order the runner wrote from the hub's answer (`agent_runner.install.release_order`)."""
APPROVER = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")
DEVICE_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
HUB_CLAUDE = Path("/usr/local/bin/claude")
"""Where Claude Code goes on the hub host: its unit's `PATH` searches `/usr/local/bin` first
(`agent_runner.service.unit_text`), so no program elsewhere hides it."""
CLAUDE_MEMBER = "package/claude"
"""The program in the native package of Claude Code (`claude_code_native_tarball_url` of `images/versions.json`, the
Linux arm64 build the golden installs as well)."""
HOST_TOOLS = Path("/Library/Application Support/DFXAgentRunner/host")
"""The login programs of the host (`install/layout.py` `Layout.host_tools`; this script cannot import the runner): the
second agent program goes to `<HOST_TOOLS>/codex-<sha12>/codex`, linked as `<HOST_TOOLS>/bin/codex`, the absolute
path of the runner's fixed login command (`config.PROGRAM_LOGIN_ARGV`), as `install/hosttools.py` puts it."""
PROGRAM = "codex"
"""The second agent program: its binary, its directory prefix and its entry of `PROGRAM_LOCK`."""
PROGRAM_LOCK = "scripts/macos-package/lock.json"
"""The pinned builds of the second agent program per system and architecture (`{version, <system>-<arch>: {url,
sha256}}`), read from the release commit: the same pin the package installs (`install/build.py` `program_builds`);
its `linux-arm64` build, the central executor's, is the golden's (`images/versions.json`, a test keeps both equal)."""
PROGRAM_SUFFIX = ".tar.gz"
PROGRAM_MEMBER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
"""The one member of a release tarball: its file name without `.tar.gz` (`install/hosttools.py` `program_member`)."""
ARCHITECTURES = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86-64", "amd64": "x86-64"}
"""`platform.machine()` -> the architecture of a pinned build (`install/hosttools.py` `ARCHITECTURES`)."""
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_TARBALL = 512 * 1024 * 1024
"""The largest download of a login program (`install/hosttools.py` `MAX_TARBALL`)."""
FETCH_TIMEOUT_S = 300
VERSION = re.compile(r"[0-9]+(\.[0-9]+){1,3}")
ACCOUNT = re.compile(r"[a-z_][a-z0-9_.-]*")
MARKER = ".release-prepared"
DRAIN_MODULE = "src/agent_runner/operations/drain.py"
"""A release that has the operations drain (`drain_supported`)."""
BUILT = "components.json"
"""Below the base: the commit each image was last built from, `{"golden": <sha>, "workvm": <sha>}` (`record_built`).
An image without an entry has an unknown base and is built by the next release that plans it."""
COMPONENTS_SCRIPT = "scripts/release/components.py"
GIT = "/usr/bin/git"
GIT_ENV = (
    "PATH=/usr/bin:/bin:/usr/sbin:/sbin",
    "HOME=/var/empty",
    "GIT_CONFIG_NOSYSTEM=1",
    "GIT_CONFIG_GLOBAL=/dev/null",
    "GIT_TERMINAL_PROMPT=0",
    "GIT_NO_REPLACE_OBJECTS=1",
)
"""Git as root in the update service's own clone (`own_git`), as the service itself runs it."""
GIT_SETTINGS = ("core.hooksPath=/dev/null", "http.lowSpeedLimit=1000", "http.lowSpeedTime=60")
"""No hook, and a transfer from GitHub that stalls for a minute ends."""
OWN_TRIES = 3
OWN_PAUSE_S = 20
INSTALL_BOOT = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from agent_runner.workvm.cli import main; sys.exit(main(sys.argv[2:]))"
)
"""`workvm install` from a source tree alone (`workvm_install`)."""
PLAN_BOOT = (
    "import subprocess, sys; repo, sha = sys.argv[1:3]; "
    "source = subprocess.run(['git', '-C', repo, 'show', sha + ':' + sys.argv[3]], check=True, capture_output=True)"
    ".stdout; sys.argv = ['components.py', *sys.argv[4:]]; "
    "exec(compile(source, 'components.py', 'exec'), {'__name__': '__main__'})"
)
"""Runs `components.py` of the release commit (the rules of the release decide) as the runner account."""
STORE_CLONE = "pg.before-release"
STORE_ASIDE = "pg.after-release"
"""Where the way back puts the store while the clone moves in (`restore_clone`)."""
SWITCH_PENDING = ".switch-pending"
"""Below the base: a switch moved (or was about to move) `current` and has not ended green or gone back, or the runner
was stopped for a work VM installation that has not ended well (`stop_idle`). While it exists every switch is red
`switch_unfinished` (exit 3): the store may still carry the old daemon's hub connection, so no health check can tell
whether the new runner ever connected (runbook, faults), and a runner that starts could end the work VMs that run."""
MIN_FREE_GIB = 5
QUEUE_MOVES_S = 900
"""A work VM queue whose oldest request waited longer than the runner's alarm bound still moves while it granted a
request its VM within this many seconds (`queue_moves`, ADR-953): the runner's default request time-out
(`agent_runner/config.py` `workvm_queue_seconds`; this script cannot import the runner) - a queue that granted
nothing within a whole request's wait does not move and stops the release."""
MAX_DRAIN_S = 1200
"""How long a drain marker holds (`agent_runner/operations/drain.py` `MAX_DRAIN_S`; this script runs before the
release's own environment exists and cannot import it)."""
MAX_DRAIN_WAIT_S = 900
"""The largest `--wait` of `agent-runner operations drain` (`operations/cli.py` `MAX_WAIT_S`)."""
STOP_S = 30
"""How long `stop` waits for the daemon to unload (the daemon ends within 10 s of SIGTERM). The same wait as the
installer's (`install/root.py` `UNLOAD_POLLS` x `UNLOAD_POLL_S`, 30 x 1 s); a constant of its own because this script
cannot import the runner, and it counts in the drain marker's budget (`load_conf`)."""
PG_STOP_S = 30
"""How long `pg_ctl stop` waits for the cluster (`-t`). The own-device updater stops it the same way
(`install/update.py` `stop_store_argv`, `-m fast -w`) with `pg_ctl`'s default wait, 60 s; here the wait is named and
half that, because it counts in the drain marker's budget (`load_conf`) and a fast shutdown of the runner's small
cluster takes seconds."""
MARGIN_S = 60
"""Clone, link, start and one health probe (a window of this script). `DRAIN_WAIT_S` + `STOP_S` + `PG_STOP_S` +
`HEALTH_TIMEOUT_S` + this stay below `MAX_DRAIN_S` (`load_conf`), and the health check of a switch also ends early
enough for the way back - `STOP_S` + `PG_STOP_S` + this - to stop the new daemon before the marker expires
(`switch`)."""
START_ROOM_S = 120
"""The new daemon starts only while at least this much (or the whole `HEALTH_TIMEOUT_S`, when that is shorter) is left
for its health check; otherwise the switch goes back without ever starting it (`room`)."""
PROBE_S = MARGIN_S / 2
"""The longest one health probe may take (`healthy`), bounded further by the time left before the deadline."""
HEALTH_POLL_S = 5
"""The pause between two health probes of a switch. The own-device updater waits 30 s (`install/update.py`
`HEALTH_POLL_S`) in a nightly window when no session works; here the drained operations of every session on the
device wait for the first good probe, so a shorter pause ends the drain up to 25 s earlier per device."""
SWITCH_BY_S = 60 * 60
"""How long after its start a run with `--exact` may still begin a switch; the start is the one of the update service
(`--began`), which may have waited for another release run since, and the hub gives an update up ten minutes later
(`agent_hub.release.update.END_MAX`). The service ends such a run after two hours (`self_update.py` `INSTALL_S`), and
every command of a switch ends within `STEP_S`, `workvm install` within `WORKVM_INSTALL_S`, so a switch with its way
back ends before that."""
START_TRIES = 3
"""How often the old daemon is started again while its service manager does not answer (`start_old`)."""
STEP_S = 60
"""The longest one command of a switch or its way back may take in a run with `--exact` (`timed`), except the drain,
which waits `DRAIN_WAIT_S` longer, and `workvm install` (`WORKVM_INSTALL_S`): one that hangs fails like any
other, and the switch starts the old runner again. As much as `MARGIN_S` plans for the clone, the link and the start
together."""
KILLED_S = 5
NOT_LOADED = 113
"""What `launchctl print` answers for a service launchd does not know (`update_loaded`)."""
TIMED_OUT = 124
"""The return code of a command that gave no answer: it did not end in time or could not start (`_probe`, `_run`)."""
SHA = re.compile(r"^[0-9a-f]{40}$")
RUN_DIR = "/"
"""The working directory of every command a step runs (`_run`, `_probe`), as root or as the runner account: never the
caller's. The release command starts the script over SSH in the administrator's home, which the runner account cannot
read, and Python as the runner account then fails in its import machinery (`PermissionError`, the plan of 2026-12-21).
`/` is readable by every account, exists on every device and holds nothing an account can write: no step reads a
relative path, and a `python -c` there imports nothing from a directory of the runner account or the administrator."""
URL_USERINFO = re.compile(r"(?<=://)[^/@\s]+@")
"""The credentials of a URL (`https://<user>:<token>@host`): a cause line shows `***@` instead (`plan_cause`)."""
EXIT_OK, EXIT_RED, EXIT_ROLLED_BACK, EXIT_BROKEN, EXIT_IMAGES, EXIT_USAGE = 0, 1, 2, 3, 4, 64
DEFAULTS = {
    "REPO_URL": REPO_URL,
    "EXTRAS": "platform,login",
    "IMAGES": "golden workvm",
    "HEALTH_TIMEOUT_S": "600",  # the window of `install/update.py` `HEALTH_TIMEOUT_S`
    "DRAIN_WAIT_S": "300",  # the drain's default wait, `operations/cli.py` `WAIT_S` (needed for the marker budget)
}


class Red(Exception):
    """A step failed; `code` is the exit code, `reason` a short code for the line."""

    def __init__(self, reason: str, code: int = EXIT_RED) -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = code


class Stopped(Red):
    """The runner is stopped, or was told to stop, and nothing starts it (exit 3): a work VM runs that any runner
    started now would end."""


@dataclass
class Done:
    returncode: int
    stdout: str = ""
    stderr: str = ""


def not_started(error: OSError) -> Done:
    """A command whose process could not start (no memory, no process left) gave no answer, like one that hung: the
    step fails and its way back runs, never an unexpected fault beside a stopped runner."""
    return Done(TIMED_OUT, "", f"not_started errno={error.errno}")


def _probe(argv: Sequence[str], timeout: float) -> Done:
    """A command that must end within `timeout` seconds (a health probe); a probe that does not is exit 124, and its
    whole process group is killed (`sudo` passes no SIGKILL on to the command it runs). It runs in `RUN_DIR`. One that
    cannot start is `not_started`; a byte of its output that is no UTF-8 is replaced."""
    try:
        started = subprocess.Popen(
            list(argv),
            cwd=RUN_DIR,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    except OSError as error:
        return not_started(error)
    with started as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # macOS may refuse the signal for a group whose processes all ended
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):  # a child in a session of its own may hold the output
                process.communicate(timeout=KILLED_S)
            return Done(TIMED_OUT, "", "timeout")
    return Done(process.returncode, stdout, stderr)


def _run(argv: Sequence[str]) -> Done:
    """A command of a step, in `RUN_DIR`: never in the caller's working directory. As with `_probe`, neither a start
    that fails nor its output is an unexpected fault."""
    try:
        found = subprocess.run(
            list(argv),
            cwd=RUN_DIR,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as error:
        return not_started(error)
    return Done(found.returncode, found.stdout, found.stderr)


def _account(name: str) -> dict[str, str]:
    """What launchd gives a job with `UserName` from the account database, below the plist's `EnvironmentVariables`
    (which win): `HOME`, `USER`, `LOGNAME` and `SHELL` of the account. The installers write none of them into the
    plist, and `env -i` (`Device.with_env`) drops the `HOME` that `sudo -H` sets, so a runner step gets them from here:
    without `HOME` Lima's `limactl` stops at once and the doctor reports `lima_missing` and `vz_unavailable`."""
    try:
        entry = pwd.getpwnam(name)
    except KeyError:
        raise Red("account_unknown") from None
    return {"HOME": entry.pw_dir, "USER": entry.pw_name, "LOGNAME": entry.pw_name, "SHELL": entry.pw_shell}


FETCH_AGENT = "release-installer/1"
"""The name a download gives itself: the server of `UPDATE_PYTHON` answers `urllib`'s own name with 403."""


def _fetch(url: str, limit: int) -> bytes:
    """The body of an `https` download of at most `limit` bytes; anything else is red `program_download` (exit 4)."""
    if not url.startswith("https://"):
        raise Red("program_download", EXIT_IMAGES)
    try:
        asked = urllib.request.Request(url, headers={"User-Agent": FETCH_AGENT})  # https only (above)
        with urllib.request.urlopen(asked, timeout=FETCH_TIMEOUT_S) as response:
            body: bytes = response.read(limit + 1)
    except (OSError, ValueError):
        raise Red("program_download", EXIT_IMAGES) from None
    if len(body) > limit:
        raise Red("program_download", EXIT_IMAGES)
    return body


def _out(line: str) -> None:
    """A line to the device's release log (`LOG_PATH`) and to the caller. A caller that went away (the SSH connection
    of the release command dropped) costs nothing: the step goes on and its lines stay in the log."""
    with contextlib.suppress(OSError), LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    with contextlib.suppress(OSError):
        print(line, flush=True)


_HELD: list[int] = []
"""The descriptor of the lock this run holds: the lock lasts until the process ends."""


def lock() -> None:
    """Take `LOCK_PATH` exclusively for this run; held by another run: red `busy`."""
    try:
        handle = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        raise Red("lock_failed") from None
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(handle)
        raise Red("busy") from None
    _HELD.append(handle)


def detach() -> None:
    """Run on when the caller's session ends: a switch stopped between `bootout` and `bootstrap` would leave the device
    without a runner."""
    signal.signal(signal.SIGHUP, signal.SIG_IGN)


def mounted(path: Path) -> bool:
    """Whether a file system is mounted at `path` (its device differs from its parent's); a missing path is none, one
    that cannot be read is red `workvm_volume_unreadable` (never taken for absent)."""
    try:
        return path.stat().st_dev != path.parent.stat().st_dev
    except FileNotFoundError:
        return False
    except OSError:
        raise Red("workvm_volume_unreadable") from None


def passed(path: Path) -> Iterator[tuple[Path, os.stat_result]]:
    """Every place the system passes on the way to `path`, with its own state: each directory, each link, also one
    between two directories, and the end. A place that is not there is a `FileNotFoundError` after all before it; a
    relative path and more than `MAX_LINKS` links are an `OSError`."""
    if not path.is_absolute():
        raise OSError("not an absolute path")
    place, rest, links = Path("/"), list(path.parts[1:]), 0
    yield place, place.lstat()
    while rest:
        name = rest.pop(0)
        if name == "..":
            place = place.parent  # `place` is never a link
            continue
        state = (place / name).lstat()
        yield place / name, state
        if not stat.S_ISLNK(state.st_mode):
            place = place / name
            continue
        links += 1
        if links > MAX_LINKS:
            raise OSError("too many links")
        target = Path(os.readlink(place / name))
        rest[:0] = target.parts[1:] if target.is_absolute() else target.parts
        place = Path("/") if target.is_absolute() else place


def guarded(paths: Sequence[str], home: Path, admin: str | None, *, missing: bool = False) -> bool:
    """Whether root may use these paths: every place on the way to them (`passed`) belongs to root or to the
    administrator the release command names, and nobody else can write there. Homebrew's own directories are writable
    by the group of the administrators; such a group is accepted only while the runner account (the owner of `home`)
    is not in it. With `missing` a path may be absent: only those same accounts could make it."""
    runner = pwd.getpwuid(home.stat().st_uid)
    owners, groups = {0}, set(os.getgrouplist(runner.pw_name, runner.pw_gid))
    with contextlib.suppress(KeyError):
        owners |= {pwd.getpwnam(admin).pw_uid} if admin else set()
    if runner.pw_uid in owners:
        return False
    for path in paths:
        try:
            for _place, found in passed(Path(path)):
                shared = found.st_mode & 0o020 and (found.st_gid not in ADMIN_GROUPS or found.st_gid in groups)
                # the modes of a link say nothing: whoever can write its directory can replace it
                writable = not stat.S_ISLNK(found.st_mode) and (found.st_mode & 0o002 or shared)
                if found.st_uid not in owners or writable:
                    return False
        except FileNotFoundError:
            if not missing:
                return False
        except OSError:
            return False
    return True


def foreign_python(python: str, home: Path, admin: str | None) -> bool:
    """Whether root may start this Python (`guarded`)."""
    return guarded([python], home, admin)


def foreign_path(value: str, home: Path, admin: str | None) -> bool:
    """Whether root may look programs up in every directory of this `PATH` (`guarded`); one that is not there is none
    of the runner account either."""
    return guarded(value.split(":"), home, admin, missing=True)


def uptime() -> float:
    """Seconds since the device started, also those it slept, which macOS leaves out of `time.monotonic`: the hub's
    limits go on meanwhile. The same for every process and untouched by a corrected time."""
    return time.clock_gettime(time.CLOCK_MONOTONIC_RAW)


@dataclass
class System:
    """What the script does to the device; tests replace every member."""

    run: Callable[[Sequence[str]], Done] = _run
    probe: Callable[[Sequence[str], float], Done] = _probe
    clock: Callable[[], float] = uptime
    sleep: Callable[[float], None] = time.sleep
    free_gib: Callable[[Path], float] = lambda path: shutil.disk_usage(path).free / 1024**3
    out: Callable[[str], None] = _out
    lock: Callable[[], None] = lock
    admin: Callable[[], str | None] = lambda: os.environ.get("SUDO_USER")
    """The administrator the release command signs in as (`sudo` names it): Claude Code on the host is theirs."""
    account: Callable[[str], dict[str, str]] = _account
    """What launchd sets for the runner account before the plist's variables (`_account`)."""
    fetch: Callable[[str, int], bytes] = _fetch
    """A download of a pinned login program (`program_login`)."""
    machine: Callable[[], str] = platform.machine
    system_name: Callable[[], str] = platform.system
    """The device's architecture and system: which pinned build of the second program it gets (`program_build`)."""
    host_tools: Path = HOST_TOOLS
    hub_claude: Path = HUB_CLAUDE
    mounted: Callable[[Path], bool] = mounted
    """Whether the volume of the slot homes hangs at `WORKVM_HOME` (`Device.workvms`)."""
    workvm_wrapper: Path = WORKVM_WRAPPER
    update_base: Path = UPDATE_BASE
    update_plist: Path = UPDATE_PLIST
    update_python: tuple[str, str] = UPDATE_PYTHON
    python: Callable[[], str] = lambda: sys.executable
    """The Python this script runs with (`service_python`)."""
    foreign_python: Callable[[str, Path, str | None], bool] = foreign_python
    foreign_path: Callable[[str, Path, str | None], bool] = foreign_path
    executable: Callable[[Path], bool] = lambda path: os.path.isfile(path) and os.access(path, os.X_OK)
    """Whether a program lies at `path` (`pg_ctl` on the hub host)."""


@dataclass
class Conf:
    base: Path | None
    """`RELEASE_BASE`; none: from the installed LaunchDaemon (`load_device`)."""
    python: str | None
    """`PYTHON`, for the venvs of new releases alone (the update service has its own, `service_python`); none: the
    interpreter of the running daemon's venv (`venv_python`)."""
    repo_url: str
    extras: str
    images: list[str]
    health_timeout_s: int
    drain_wait_s: int
    login_image: str | None = None
    """`LOGIN_CONTAINER_IMAGE`: on the hub host, the ID of the login container image the release runs with (an image
    of its Playwright version, central-executor.md §12); none: the image the unit names. A Mac has no such image and
    ignores it."""
    approvers: list[str] = field(default_factory=list)
    """`RELEASE_APPROVERS`: the fingerprints of the approval keys whose releases the update service of a Mac installs,
    separated by commas (`update_service`); none: the list a device has stays, and a device without one gets no
    service."""


IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
"""The form of a login container image's ID (`docker image inspect --format '{{.Id}}'`), as the runner takes it."""

CONF_LINE = re.compile(r"""([A-Z_][A-Z0-9_]*)=(?:"([^"$`\\]*)"|([^\s"'$`\\;&|<>()~]*))""")
"""One setting (`--set`): the subset of `KEY=VALUE` a POSIX shell reads the same way (no space around `=`, a value with
spaces in double quotes, no expansion, tilde or quoting characters), so it means the same here and in the release
command's settings, which a shell reads. A control character anywhere is refused (`CONTROL`)."""
CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
NUMBER = re.compile(r"[0-9]+")


def load_conf(settings: Sequence[str]) -> Conf:
    """`DEFAULTS` with the overrides the release command passes (`--set KEY=VALUE`, `CONF_LINE`), the same for every
    device. Nothing is read from or written on a device: every setting has a default or comes from the installed
    LaunchDaemon (`RELEASE_BASE`, `PYTHON`; `load_device`), so no device has a setting of its own (KONZEPT E-50)."""
    values = dict(DEFAULTS)
    for raw in settings:
        if CONTROL.search(raw):
            raise Red("conf_invalid")  # a CR or a line break would end up in the value
        line = raw.strip(" \t")
        found = CONF_LINE.fullmatch(line)
        if not found:
            raise Red("conf_invalid")
        key, quoted, plain = found.groups()
        values[key] = quoted if quoted is not None else plain
    for key in ("RELEASE_BASE", "PYTHON"):
        if key in values and not values[key]:
            raise Red("conf_invalid")
    images = values["IMAGES"].split()
    numbers = (values["HEALTH_TIMEOUT_S"], values["DRAIN_WAIT_S"])
    if any(name not in IMAGE_COMMANDS for name in images) or not all(NUMBER.fullmatch(n) for n in numbers):
        raise Red("conf_invalid")
    health, wait = int(values["HEALTH_TIMEOUT_S"]), int(values["DRAIN_WAIT_S"])
    if wait > MAX_DRAIN_WAIT_S or wait + STOP_S + PG_STOP_S + health + MARGIN_S >= MAX_DRAIN_S:
        raise Red("conf_invalid")  # the marker must still hold while the new runner is checked (`drain.py`)
    image = values.get("LOGIN_CONTAINER_IMAGE")
    if image is not None and not IMAGE_ID.fullmatch(image):
        raise Red("conf_invalid")
    approvers = values.get("RELEASE_APPROVERS", "")  # empty as in the release command's default: it names no key
    keys = approvers.split(",") if approvers else []
    if len(keys) > MAX_APPROVERS or not all(APPROVER.fullmatch(key) for key in keys):
        raise Red("conf_invalid")
    return Conf(
        base=Path(values["RELEASE_BASE"]) if "RELEASE_BASE" in values else None,
        python=values.get("PYTHON"),
        repo_url=values["REPO_URL"],
        extras=values["EXTRAS"],
        images=images,
        health_timeout_s=health,
        drain_wait_s=wait,
        login_image=image,
        approvers=keys,
    )


@dataclass
class Device:
    """The installed runner: its account, the daemon's environment and the release layout."""

    system: System
    conf: Conf
    user: str
    env: dict[str, str]
    plist: Path
    base: Path
    """`RELEASE_BASE`: the setting, else the directory of `current` the plist starts from, else (a device not adopted
    yet) `DEFAULT_BASE` beside the runner home."""
    python: str
    """`PYTHON`: the setting, else the interpreter of the running daemon's venv."""
    legacy: Path | None = None
    """The interpreter the plist starts when it does not start `current` (a device `adopt` has not switched over)."""
    account: dict[str, str] = field(default_factory=dict)
    """What launchd sets for the runner account below `env` (`System.account`): `HOME`, `USER`, `LOGNAME`, `SHELL`."""
    facts: dict[str, str] = field(default_factory=dict)
    plans: dict[str, Plan] = field(default_factory=dict)
    exact: bool = False
    """`--exact`: the runner ends on the release commit itself, also when the release changes nothing it loads. The
    device's own update service asks for it, so the hub proves an update by the commit alone."""
    began: float = 0.0
    """The clock time this run started at, or the update service's update it is a try of (`SWITCH_BY_S`)."""
    floor: str | None = None
    """`--floor`: the release the update service found noted when it checked its order (`update_floor`)."""
    systemd: bool = False
    """The central executor on the hub host (module docstring): `plist` is its systemd unit (`UNIT`), not a
    LaunchDaemon."""

    @property
    def quota(self) -> str | None:
        """`WORKVM_QUOTA` of the daemon's settings (retired, #1855: only a sign of work VMs); None when not set or 0."""
        found = self.env.get(WORKVM_QUOTA, "")
        return None if found in ("", "0") else found

    @property
    def workvms(self) -> bool:
        """The device has work VMs: their quota in the daemon's settings, or their installation - the volume of the slot
        homes mounted at `WORKVM_HOME` (a device installed without the setting, whose daemon serves them all the
        same), or the installed wrapper, also while that volume is away: such a device starts no work VM, and it must
        not pass for one that has none. The hub host runs no VM of any kind: none."""
        if self.systemd:
            return False
        if self.quota is not None or self.system.mounted(WORKVM_HOME):
            return True
        return present(self.system.workvm_wrapper, "workvm_wrapper_unreadable")

    @property
    def images(self) -> list[str]:
        """The configured images this device has: the work image only on a device with work VMs (its build needs
        their installation, `workvm_not_installed` otherwise); none on the hub host, which runs no VM."""
        if self.systemd:
            return []
        return [name for name in self.conf.images if name != "workvm" or self.workvms]

    @property
    def login_path(self) -> bool:
        """The device still carries the login function of the legacy path (runner-installation.md §1): its login
        browser (`BROWSERS`) exists. A device without it was stripped (rule E-62, ADR-538) and gets none of the login
        parts back (`extras`, `claude_code`); a browser directory that cannot be read is red, never absent. On the hub
        host the login programs belong to the central executor (ADR-538 section 2), which has no browser on the host:
        always."""
        if self.systemd:
            return True
        return present(Path(self.env["AGENT_RUNNER_HOME"]) / BROWSERS, "browsers_unreadable")

    @property
    def extras(self) -> str:
        """`EXTRAS` for this device: without `login` on a device that has no login browser (`login_path`) - a runner
        device is only hardware (rule E-62), and a release never brings back what the strip of ADR-538 removed."""
        wanted = [extra for extra in self.conf.extras.split(",") if extra]
        if "login" in wanted and not self.login_path:
            wanted.remove("login")
        return ",".join(wanted)

    @property
    def current(self) -> Path:
        return self.base / "current"

    @property
    def repo(self) -> Path:
        return self.base / "repo.git"

    def release(self, sha: str) -> Path:
        return self.base / "releases" / sha

    @property
    def store(self) -> Path:
        return Path(self.env["AGENT_RUNNER_HOME"]) / "pg"

    def say(self, phase: str, started: float, **fields: object) -> None:
        text = " ".join(f"{key}={value}" for key, value in fields.items())
        seconds = int(self.system.clock() - started)
        self.system.out(f"release.{phase} {text}{' ' if text else ''}seconds={seconds}")

    def as_user(self, argv: Sequence[str]) -> list[str]:
        return ["sudo", "-u", self.user, "-H", "--", *argv]

    def must(self, argv: Sequence[str], reason: str, code: int = EXIT_RED) -> Done:
        done = self.system.run(argv)
        if done.returncode != 0:
            raise Red(reason, code)
        return done

    def with_env(self, argv: Sequence[str], extra: dict[str, str] | None = None) -> list[str]:
        """`argv` as the runner account with the daemon's environment only, as launchd builds it: the account's
        variables (`account`, among them `HOME`, which Lima needs), the plist's over them (its `PATH` finds PostgreSQL
        and Lima), `extra` over both."""
        merged = {**self.account, **self.env, **(extra or {})}
        assignments = [f"{key}={value}" for key, value in sorted(merged.items())]
        return self.as_user(["/usr/bin/env", "-i", *assignments, *argv])

    def runner(
        self, release: Path, args: Sequence[str], extra: dict[str, str] | None = None, timeout: float | None = None
    ) -> Done:
        """`agent-runner <args>` of `release` as the runner account with the daemon's environment (a probe that must
        end within `timeout` when given)."""
        argv = self.with_env([str(release / ".venv/bin/python"), "-m", "agent_runner", *args], extra)
        return self.system.run(argv) if timeout is None else self.system.probe(argv, timeout)

    def document(self, release: Path, args: Sequence[str], timeout: float | None = None) -> dict[str, object]:
        """The JSON document of a runner command. Red when it printed none (`unreadable`) or the command was refused
        (`failed`: the document carries an `error`, `agent_runner/cli.py` `Output.finish`); a document with `ok`
        false but without an `error` is a result (a failed doctor check, a busy drain)."""
        done = self.runner(release, [*args, "--json"], timeout=timeout)
        lines = done.stdout.strip().splitlines()
        try:
            found = json.loads(lines[-1]) if lines else None
        except ValueError:
            found = None
        if not isinstance(found, dict) or not isinstance(found.get("facts"), list):
            raise Red(f"runner_{args[0]}_unreadable")
        if found.get("error") is not None:
            raise Red(f"runner_{args[0]}_failed")
        return found


def facts(document: dict[str, object], name: str) -> list[dict[str, object]]:
    found = document["facts"]
    assert isinstance(found, list)
    return [fact for fact in found if isinstance(fact, dict) and fact.get("fact") == f"runner.{name}"]


def read_plist(plist: Path) -> dict[str, Any]:
    try:
        with plist.open("rb") as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException):
        raise Red("plist_missing") from None
    user, env, program = data.get("UserName"), data.get("EnvironmentVariables"), data.get("ProgramArguments")
    if not isinstance(user, str) or not isinstance(env, dict) or not isinstance(program, list) or not program:
        raise Red("plist_invalid")
    if "AGENT_RUNNER_HOME" not in env or not isinstance(program[0], str) or not program[0].startswith("/"):
        raise Red("plist_invalid")
    return dict(data)


def unit_words(value: str) -> list[str]:
    """The words of an `ExecStart=` or `Environment=` value in exactly the form `agent_runner.service._unit_quote`
    writes them, which systemd reads the same way: a word is one double-quoted span in which `\\` appears only as `\\\\`
    or `\\"` and `%` only as `%%`, followed by a blank or the end; or a word without quotes that holds none of `"`,
    `'`, `\\` and `%`. Everything else - single quotes, a quote inside a word, text after the closing quote, another
    escape or a `%` specifier, an open quote - systemd reads with its own unquoting, C escapes and specifiers, so it is
    refused (`unit_invalid`) rather than read differently: a unit edited by hand into such a form changes nothing.
    `Environment=` expands no `$`; for `ExecStart=`, which does, `program_words` refuses it."""
    words: list[str] = []
    index = 0
    while index < len(value):
        if value[index].isspace():
            index += 1
            continue
        chars: list[str] = []
        if value[index] == '"':
            index += 1
            while True:
                if index >= len(value):
                    raise Red("unit_invalid")
                char = value[index]
                pair = value[index : index + 2]
                if char in {"\\", "%"}:
                    if pair not in ("\\\\", '\\"', "%%"):
                        raise Red("unit_invalid")
                    chars.append(pair[1])
                    index += 2
                    continue
                index += 1
                if char == '"':
                    break
                chars.append(char)
            if index < len(value) and not value[index].isspace():
                raise Red("unit_invalid")  # text after the closing quote
        else:
            while index < len(value) and not value[index].isspace():
                if value[index] in "\"'\\%":
                    raise Red("unit_invalid")
                chars.append(value[index])
                index += 1
        words.append("".join(chars))
    return words


def program_words(value: str) -> list[str]:
    """The words of an `ExecStart=` value (`unit_words`): systemd also replaces `$NAME` and `${NAME}` there, inside
    quotes as well, so a word with a `$` is refused (`unit_invalid`) rather than read differently."""
    words = unit_words(value)
    if any("$" in word for word in words):
        raise Red("unit_invalid")
    return words


def unit_quote(value: str) -> str:
    """One word of a unit's `ExecStart=` (`agent_runner.service._unit_quote`; this script cannot import it)."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'


def read_unit(unit: Path) -> dict[str, Any]:
    """The installed systemd unit of the central executor (module docstring) in the form of `read_plist`: `UserName`
    from `User=`, `EnvironmentVariables` from the `Environment=` lines, `ProgramArguments` from `ExecStart=`."""
    try:
        text = unit.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise Red("unit_missing") from None
    user: str | None = None
    env: dict[str, str] = {}
    program: list[str] = []
    for line in text.splitlines():
        key, separator, value = line.strip().partition("=")
        if not separator:
            continue
        if key == "User":
            user = value.strip()
        elif key == "Environment":
            for word in unit_words(value):
                name, assigned, setting = word.partition("=")
                if not assigned or not name:
                    raise Red("unit_invalid")
                env[name] = setting
        elif key == "ExecStart":
            program = program_words(value)
    if not user or not ACCOUNT.fullmatch(user) or not program or not program[0].startswith("/"):
        raise Red("unit_invalid")
    if "AGENT_RUNNER_HOME" not in env:
        raise Red("unit_invalid")
    return {"UserName": user, "EnvironmentVariables": env, "ProgramArguments": program}


def unit_lines(device: Device) -> list[str]:
    """The lines of the installed unit."""
    try:
        return device.plist.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        raise Red("unit_missing") from None


def write_unit(device: Device, lines: Sequence[str], reason: str) -> None:
    """The unit as `lines`, written beside and renamed with the unit's mode, then `systemctl daemon-reload`, which
    loads the definition without touching a running daemon; red `reason` when either fails. A reload that fails puts
    the former text back, so the unit on disk is again the one systemd holds and a red means nothing changed."""
    try:
        former = device.plist.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise Red("unit_missing") from None
    fresh = device.plist.with_name(f".{device.plist.name}.new")

    def put(text: str) -> None:
        fresh.write_text(text, encoding="utf-8")
        os.chmod(fresh, device.plist.stat().st_mode & 0o777)
        os.replace(fresh, device.plist)

    try:
        put("\n".join(lines) + "\n")
    except OSError:
        raise Red(reason) from None
    if device.system.run(["systemctl", "daemon-reload"]).returncode != 0:
        with contextlib.suppress(OSError):
            put(former)
        raise Red(reason)


def rewrite_unit(device: Device, program: Sequence[str]) -> None:
    """The unit with `ExecStart=` set to `program` (`write_unit`): systemd keeps the running daemon until the next start
    (`adopt`)."""
    written = "ExecStart=" + " ".join(unit_quote(word) for word in program)
    lines = [written if line.strip().startswith("ExecStart=") else line for line in unit_lines(device)]
    write_unit(device, lines, "adopt_unit")


def set_login_image(device: Device, image: str, reason: str) -> None:
    """The unit's `LOGIN_IMAGE` set to `image`, or removed for an empty `image` (`write_unit`), and in the daemon's
    environment of this run. Only that assignment changes: on an `Environment=` line that holds others as well (systemd
    allows several, and a person may write them so) the others stay, each written again with `unit_quote`; a line left
    without any assignment goes. Without an assignment of it the image goes on a line of its own after the last
    `Environment=` line."""
    wanted = f"{LOGIN_IMAGE}={image}"
    lines: list[str] = []
    placed = not image
    for line in unit_lines(device):
        key, separator, value = line.strip().partition("=")
        words = unit_words(value) if separator and key == "Environment" else []
        if not any(word.startswith(f"{LOGIN_IMAGE}=") for word in words):
            lines.append(line)
            continue
        kept: list[str] = []
        for word in words:
            if not word.startswith(f"{LOGIN_IMAGE}="):
                kept.append(word)
            elif not placed:
                kept.append(wanted)
                placed = True
        if kept:
            lines.append("Environment=" + " ".join(unit_quote(word) for word in kept))
    if not placed:
        last = [index for index, line in enumerate(lines) if line.strip().startswith("Environment=")]
        lines.insert(last[-1] + 1 if last else len(lines), "Environment=" + unit_quote(wanted))
    write_unit(device, lines, reason)
    if image:
        device.env[LOGIN_IMAGE] = image
    else:
        device.env.pop(LOGIN_IMAGE, None)


LOGIN_BACK = "login_image_back"
"""`Device.facts`: the login image the unit named before a switch moved it (`move_login_image`), empty when it named
none; the way back puts it back (`back_login_image`)."""


def move_login_image(device: Device) -> None:
    """On the hub host, when the release command names a login image (`Conf.login_image`) that the unit does not: the
    unit names it from now on - after the old daemon stopped, before the new one starts, so the old release never runs
    with an image of another Playwright version (its doctor would refuse it, `image_version`). The image the unit named
    is kept for the way back (`LOGIN_BACK`)."""
    image = device.conf.login_image
    if not device.systemd or image is None or image == device.env.get(LOGIN_IMAGE):
        return
    former = device.env.get(LOGIN_IMAGE, "")
    device.facts[LOGIN_BACK] = former
    # the former image on the same line: the way back by hand takes it from the release log (central-executor.md §12)
    device.system.out(f"release.switch login_image_set={image} former={former or 'none'}")
    set_login_image(device, image, "login_image_set")


def back_login_image(device: Device) -> None:
    """The way back: the unit names the login image it named before the switch again (`move_login_image`); nothing when
    the switch moved none."""
    image = device.facts.pop(LOGIN_BACK, None)
    if image is not None:
        set_login_image(device, image, "login_image_back")
        device.system.out(f"release.switch login_image_back={image or 'none'}")


def venv_python(interpreter: Path) -> str:
    """The Python a venv was made with (`pyvenv.cfg` of the venv `interpreter` lives in): new releases get their venv
    from the same Python as the running daemon. `home` first - the directory the venv was made from, stable across
    upgrades (Homebrew's `opt/python@3.12/bin`) - with `python<major>.<minor>` of `version` (else `python3`); then
    `executable`, which is resolved to the versioned folder an upgrade removes (Homebrew's `Cellar/.../3.12.3`)."""
    try:
        text = (interpreter.parent.parent / "pyvenv.cfg").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise Red("python_unknown") from None
    pairs = (line.partition("=") for line in text.splitlines())
    values = {key.strip(): value.strip() for key, sep, value in pairs if sep}
    if values.get("home", "").startswith("/"):
        minor = re.match(r"([0-9]+\.[0-9]+)(\.|$)", values.get("version", ""))
        return str(Path(values["home"]) / (f"python{minor.group(1)}" if minor else "python3"))
    if values.get("executable", "").startswith("/"):
        return values["executable"]
    raise Red("python_unknown")


def load_device(system: System, conf: Conf, plist: Path, *, adopting: bool = False, systemd: bool = False) -> Device:
    """The runner account and environment of the installed LaunchDaemon (on the hub host: of its systemd unit,
    `read_unit`). It starts `<base>/current/.venv/bin/python` (the base follows from it); a definition that starts
    anything else is a device not adopted yet - only `adopt` takes it (`not_switched_over` otherwise)."""
    data = read_unit(plist) if systemd else read_plist(plist)
    program = Path(data["ProgramArguments"][0])
    env = {str(key): str(value) for key, value in data["EnvironmentVariables"].items()}
    legacy = None
    if program.parts[-4:-1] == ("current", ".venv", "bin"):
        base = program.parents[3]
        if conf.base is not None and conf.base != base:
            raise Red("conf_invalid")  # the setting names another layout than the daemon starts from
    elif not adopting:
        raise Red("not_switched_over")
    else:
        base, legacy = conf.base or Path(env["AGENT_RUNNER_HOME"]).parent / DEFAULT_BASE, program
    python = conf.python or venv_python(program)
    account = system.account(data["UserName"])
    return Device(system, conf, data["UserName"], env, plist, base, python, legacy, account, systemd=systemd)


def adopt(device: Device) -> None:
    """Switch a device over to the release layout without a step by hand (KONZEPT E-50): the commit the running daemon
    loads (the checkout of its editable install, clean) is prepared as `releases/<sha>` like any release, `current`
    points to it and the plist starts `current` from now on. Nothing restarts: launchd keeps the loaded definition until
    the next switch starts the daemon again, and both paths run the same commit. A device adopted already: nothing."""
    started = device.system.clock()
    if device.legacy is None:
        device.say("adopt", started, state="adopted")
        return
    where = "import agent_runner, sys; sys.stdout.write(agent_runner.__file__)"
    source = device.must(device.with_env([str(device.legacy), "-c", where]), "adopt_source").stdout.strip()
    git = ["git", "-C", str(Path(source).parents[2])]
    sha = device.must(device.as_user([*git, "rev-parse", "HEAD"]), "adopt_source").stdout.strip()
    if not SHA.fullmatch(sha):
        raise Red("adopt_source")
    if device.must(device.as_user([*git, "status", "--porcelain", "--untracked-files=no"]), "adopt_source").stdout:
        raise Red("adopt_dirty")  # the daemon does not run that commit: no release of it
    device.must(device.as_user(["/bin/mkdir", "-p", str(device.base / "releases")]), "adopt_layout")
    fetch(device, sha)
    if not present(device.release(sha) / MARKER, "marker_unreadable"):
        build(device, sha)
    switch_link(device, sha)
    if device.systemd:
        program = read_unit(device.plist)["ProgramArguments"]
        rewrite_unit(device, [str(device.current / ".venv/bin/python"), *program[1:]])
        device.legacy = None
        device.say("adopt", started, commit=sha[:12], state="switched_over")
        return
    data = read_plist(device.plist)
    data["ProgramArguments"] = [str(device.current / ".venv/bin/python"), *data["ProgramArguments"][1:]]
    fresh = device.plist.with_name(f".{device.plist.name}.new")
    try:
        with fresh.open("wb") as handle:
            plistlib.dump(data, handle)
        os.chmod(fresh, device.plist.stat().st_mode & 0o777)
        os.replace(fresh, device.plist)
    except OSError:
        raise Red("adopt_plist") from None
    device.legacy = None
    device.say("adopt", started, commit=sha[:12], state="switched_over")


def active(device: Device) -> str:
    """The commit `current` points to."""
    try:
        target = os.readlink(device.current)
    except OSError:
        raise Red("current_missing") from None
    name = Path(target).name
    if not SHA.fullmatch(name):
        raise Red("current_invalid")
    return name


def last_connect(device: Device, release: Path, timeout: float | None = None) -> str:
    document = device.document(release, ["status"], timeout)
    if document.get("ok") is not True:
        raise Red("runner_status_failed")
    hub = next(iter(facts(document, "status.hub")), {})
    return str(hub.get("last_connect", "never"))


def queue_moves(device: Device, fact: dict[str, object]) -> bool:
    """A failed `workvm_queue` of a queue that still moves (ADR-953): a request has waited longer than the runner's
    alarm bound, but the queue granted a request its VM (new, pooled or resumed) within `QUEUE_MOVES_S` - normal load,
    which stops no release. The device reports the facts (`granted_s` of the check's value); the judgement is the
    release's, not the device's (E-76). Such a check is logged and counted as a warning."""
    if fact.get("name") != "workvm_queue" or fact.get("detail") != "stuck":
        return False
    parts = dict(part.partition("=")[::2] for part in str(fact.get("value") or "").split(","))
    granted = parts.get("granted_s", "")
    if not granted.isdigit() or int(granted) > QUEUE_MOVES_S:
        return False
    device.system.out(f"release.preflight workvm_queue_busy {fact.get('value')}")
    return True


def preflight(device: Device) -> None:
    started = device.system.clock()
    commit = active(device)
    current = device.release(commit)
    if device.system.free_gib(device.base) < MIN_FREE_GIB:
        raise Red("disk_low")
    if last_connect(device, current) == "never":
        raise Red("hub_never_connected")
    doctor = device.document(current, ["doctor"])
    checks = facts(doctor, "doctor.check")
    busy = [fact for fact in checks if fact.get("result") == "fail" and queue_moves(device, fact)]
    failed = [str(fact.get("name")) for fact in checks if fact.get("result") == "fail" and fact not in busy]
    if failed:
        device.system.out(f"release.preflight doctor_fail={','.join(failed)}")
        raise Red("doctor_failed")
    warned = sum(1 for fact in checks if fact.get("result") == "warn") + len(busy)
    device.say("preflight", started, active=commit[:12], doctor_warn=warned)


def fetch(device: Device, sha: str) -> None:
    """The release commit in the device's bare clone (cloned once), fetched from `REPO_URL` of this run (not the URL
    the clone was made from, so a changed setting applies to every device at once)."""
    git = ["git", "-C", str(device.repo)]
    if not present(device.repo, "clone_unreadable"):
        # a device that updates itself loads its release alone, never the other branches (KONZEPT E-93 point 11)
        empty = ["git", "init", "--bare", "--quiet", str(device.repo)]
        clone = empty if device.exact else ["git", "clone", "--bare", "--quiet", device.conf.repo_url, str(device.repo)]
        device.must(device.as_user(clone), "clone")
    if device.system.run(device.as_user([*git, "cat-file", "-e", f"{sha}^{{commit}}"])).returncode != 0:
        device.must(device.as_user([*git, "fetch", "--quiet", device.conf.repo_url, sha]), "fetch")
        device.must(device.as_user([*git, "cat-file", "-e", f"{sha}^{{commit}}"]), "commit_unknown")


def own_git(device: Device, *args: str, env: Sequence[str] = (), tries: int = OWN_TRIES) -> Done:
    """Git as root in the update service's own clone, which holds the commit the service proved. That clone loads a
    file from GitHub only when it is asked for, so a failed call is tried again (`tries`)."""
    settings = [word for setting in GIT_SETTINGS for word in ("-c", setting)]
    argv = ["/usr/bin/env", "-i", *GIT_ENV, *env, GIT, *settings]
    argv += ["--git-dir", str(device.system.update_base / "repo.git"), *args]
    done = device.system.run(argv)
    for _ in range(tries - 1):
        if done.returncode == 0:
            break
        device.system.sleep(OWN_PAUSE_S)
        done = device.system.run(argv)
    return done


def release_git(device: Device, *args: str) -> Done:
    """Git about a file of the release that decides what root does. A device that updates itself asks root's own clone
    (`own_git`): the runner account's could name another version or checksum."""
    if device.exact:
        return own_git(device, *args)
    return device.system.run(device.as_user(["git", "-C", str(device.repo), *args]))


def built_from(device: Device) -> dict[str, str]:
    """The commit each image was last built from (`BUILT`); unreadable or missing entries are unknown."""
    try:
        found = json.loads((device.base / BUILT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    return {
        name: sha
        for name, sha in found.items()
        if name in IMAGE_COMMANDS and isinstance(sha, str) and SHA.fullmatch(sha)
    }


def record_built(device: Device, name: str, sha: str) -> None:
    """Note that image `name` is built from `sha` (as the runner account, written beside and renamed)."""
    built = {**built_from(device), name: sha}
    script = "import os,sys; open(sys.argv[1],'w').write(sys.argv[2]); os.replace(sys.argv[1],sys.argv[3])"
    target = device.base / BUILT
    fresh = str(device.base / f".{BUILT}.new")
    argv = [device.python, "-c", script, fresh, json.dumps(built, sort_keys=True), str(target)]
    device.must(device.as_user(argv), "built_record", EXIT_IMAGES)


@dataclass
class Plan:
    """What the release changes on this device (`components.py` of the release commit)."""

    runner: bool
    images: dict[str, bool]
    store: bool
    """The release adds runner store migrations (`runner_migrations`): a daemon of the release that started
    migrated the store, and the previous release cannot run on it."""
    workvm_host: bool = False
    """On a device with work VMs: the installation's own code (`workvm_host` of `components.py`) changed since the
    release it last ran with (`WORKVM_INSTALLED`). Always with `--exact`: the runner account answers that question and
    keeps that record, and root does not let it leave the part out."""
    host: bool = False
    """A host part differs (`host_wanted`): the release runs `images` (which runs `host`) on the device, also when
    nothing else changes there - a release again after an exit 4 of a host part finishes it."""

    @property
    def needed(self) -> bool:
        """The runner or an image changes: preflight and prepare (the host parts need neither)."""
        return self.runner or any(self.images.values())


def plan_cause(done: Done) -> str:
    """Why `components.py` gave no decision, for the line `release.plan.output <cause>` right before the red line
    `plan_failed`: the last non-empty line of its stderr (of its stdout when stderr has none; a traceback ends with the
    exception), the credentials of a URL hidden (`URL_USERINFO`), as one line of printable ASCII of at most
    `OUTPUT_WIDTH` characters (`output_tail`); `exit=<code>` when it wrote nothing."""
    for text in (done.stderr, done.stdout):
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if lines:
            return output_tail(Done(done.returncode, URL_USERINFO.sub("***@", lines[-1])))[-1]
    return f"exit={done.returncode}"


def plan(device: Device, sha: str, *, say: bool = False) -> Plan:
    """Which of the runner and the configured images the release commit changes, each against the commit it runs or
    was built from: the runner against `current`, an image against `BUILT`. Nothing else is decided here."""
    started = device.system.clock()
    if "previous" not in device.facts and switch_pending(device):
        # a device an earlier switch left unfinished is never `keep`: the release must not pass it by as unchanged
        # (a switch that ended green in this run set `previous`: a record it could not remove is no unfinished switch)
        raise Red("switch_unfinished", EXIT_BROKEN)
    cached = device.plans.get(sha)
    if cached is None:
        fetch(device, sha)
        base = active(device)
        built = built_from(device)
        args = ["--repo", str(device.repo), "--to", sha, "--base", f"runner={base}", "--extras", device.extras]
        for name in device.images:
            args += ["--base", f"{name}={built.get(name, 'unknown')}"]
        named = ["runner", *device.images]
        if device.workvms:  # the installation against the release it last ran with
            args += ["--base", f"workvm_host={recorded(device, WORKVM_INSTALLED) or 'unknown'}"]
            named.append("workvm_host")
        argv = [device.python, "-c", PLAN_BOOT, str(device.repo), sha, COMPONENTS_SCRIPT, *args, "--json"]
        done = device.system.run(device.as_user(argv))
        if done.returncode != 0:
            device.system.out(f"release.plan.output {plan_cause(done)}")
            raise Red("plan_failed")
        reasons = []  # why: the first changed path of each component, against its base
        try:
            found: dict[str, Any] = json.loads(done.stdout)
            runner_paths = [str(path) for path in found["runner"]["paths"]]
            # the work VM service alone reads the work image sources: on a device without work VMs a change of them
            # alone is no runner change (an unknown base, with no paths, stays one)
            only_template = bool(runner_paths) and all(
                any(path == top or path.startswith(top + "/") for top in WORKVM_SOURCES) for path in runner_paths
            )
            cached = Plan(
                runner=(bool(found["runner"]["change"]) and (device.workvms or not only_template))
                or (device.exact and base != sha),
                images={name: bool(found[name]["change"]) for name in device.images},
                store=bool(found["runner_migrations"]["change"]),
                workvm_host=device.workvms and (device.exact or bool(found["workvm_host"]["change"])),
            )
            for name in named:
                paths, base_of = list(found[name]["paths"]), str(found[name]["base"] or "unknown")
                state = "change" if found[name]["change"] else "keep"
                first = f" first={paths[0]}" if paths else ""
                reasons.append(f"release.component {name} {state} base={base_of[:12]} paths={len(paths)}{first}")
        except (ValueError, TypeError, KeyError) as exc:
            device.system.out(f"release.plan.output answer_unreadable {type(exc).__name__}")
            raise Red("plan_failed") from None
        cached.host = host_wanted(device, sha, cached.workvm_host)
        device.plans[sha] = cached
        if say:
            for reason in reasons:
                device.system.out(reason)
    if say and not cached.runner and not running(device):
        # a runner the release keeps is never switched, so this read is its only check: a daemon an earlier exit 3 left
        # stopped is never passed by as unchanged (`unchanged`)
        raise Red("current_not_running", EXIT_BROKEN)
    if say:
        fields = {"runner": "switch" if cached.runner else "keep"}
        fields.update({name: "build" if value else "keep" for name, value in cached.images.items()})
        fields["host"] = "do" if cached.host else "keep"
        device.say("plan", started, commit=sha[:12], **fields)
    return cached


def prepare(device: Device, sha: str) -> None:
    started = device.system.clock()
    target = device.release(sha)
    if not plan(device, sha).needed:
        device.say("prepare", started, commit=sha[:12], state="not_needed")
        return
    if present(target / MARKER, "marker_unreadable"):
        device.say("prepare", started, commit=sha[:12], state="ready")
        return
    if active(device) == sha:  # the plan needs it (images to build with the running release)
        raise Red("current_not_prepared")  # never remove the release the daemon runs from (runbook, faults)
    build(device, sha)
    device.say("prepare", started, commit=sha[:12], state="prepared")


def build(device: Device, sha: str) -> None:
    """`releases/<sha>` from the fetched commit: worktree, venv, `pip install -e .[<EXTRAS>]`, Chromium of the login
    extra (both only where the device still has its login browser, `Device.extras`), `--version`, then the marker;
    whatever an earlier run left without its marker is removed first."""
    target = device.release(sha)
    git = ["git", "-C", str(device.repo)]
    # whatever an earlier prepare left (a worktree without its marker) goes; nothing there is no failure
    device.system.run(device.as_user([*git, "worktree", "remove", "--force", str(target)]))
    device.must(device.as_user(["/bin/rm", "-rf", str(target)]), "stale_release")
    device.must(device.as_user([*git, "worktree", "prune"]), "worktree")
    device.must(device.as_user([*git, "worktree", "add", "--detach", "--quiet", str(target), sha]), "worktree")
    venv = target / ".venv"
    device.must(device.as_user([device.python, "-m", "venv", str(venv)]), "venv")
    python = str(venv / "bin/python")
    extras = device.extras  # without `login` on a device that has no login browser (rule E-62)
    spec = f"{target}[{extras}]" if extras else str(target)
    device.must(device.as_user([python, "-m", "pip", "install", "--quiet", "-e", spec]), "pip")
    # the hub host has no browser of its own: a login's browser runs in its container (central-executor.md §2)
    if "login" in extras.split(",") and not device.systemd:
        browsers = Path(device.env["AGENT_RUNNER_HOME"]) / BROWSERS
        install = ["/usr/bin/env", f"PLAYWRIGHT_BROWSERS_PATH={browsers}", python, "-m", "playwright", "install"]
        device.must(device.as_user([*install, "chromium"]), "chromium")
    device.must(device.as_user([python, "-m", "agent_runner", "--version"]), "version")
    device.must(device.as_user(["/usr/bin/touch", str(target / MARKER)]), "marker")


def drain_supported(device: Device, release: Path) -> bool:
    """Whether `release` has `agent-runner operations drain`, from its content (`DRAIN_MODULE`): only a release from
    before the drain is `unsupported`; a release that has it but whose command fails is red (`drain`, `keep_old`)."""
    try:
        (release / DRAIN_MODULE).stat()
    except FileNotFoundError:
        return False
    except OSError:
        raise Red("runner_operations_unreadable") from None
    return True


def present(path: Path, reason: str) -> bool:
    """Whether `path` exists; one that cannot be read is red `reason` (never `Path.exists`, `is_file` or `is_dir`,
    which read an `OSError` as absent on newer Pythons; CONTRIBUTING.md, Python versions)."""
    try:
        path.stat()
    except FileNotFoundError:
        return False
    except OSError:
        raise Red(reason) from None
    return True


def switch_pending(device: Device) -> bool:
    """Whether `SWITCH_PENDING` exists; unreadable counts as an unfinished switch (never `Path.exists`, which reads an
    `OSError` as absent)."""
    try:
        (device.base / SWITCH_PENDING).stat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def drain(device: Device, release: Path) -> str:
    """Drain the operations of the running daemon with its own release: `drained` or `busy`."""
    wait = device.conf.drain_wait_s
    limit = wait + STEP_S if device.exact else None
    document = device.document(release, ["operations", "drain", "--wait", str(wait)], timeout=limit)
    found = next(iter(facts(document, "operations.drain")), {})
    state = str(found.get("state", "unknown"))
    if state not in ("drained", "busy"):
        raise Red("runner_operations_failed")  # no drain that answered: the marker is unknown, `keep_old` ends it
    if state == "busy":
        device.system.out(f"release.drain busy executing={found.get('executing')} types={found.get('types')}")
    return state


def link(device: Device, sha: str, name: str = "current") -> Done:
    """Point the link `name` below the base at release `sha` atomically (a new link renamed over the old one), as the
    runner account."""
    script = "import os,sys; os.symlink(sys.argv[1], sys.argv[2]); os.replace(sys.argv[2], sys.argv[3])"
    fresh = str(device.base / f".{name}.new")
    device.system.run(device.as_user(["/bin/rm", "-f", fresh]))
    python = str(device.release(sha) / ".venv/bin/python")
    return device.system.run(
        device.as_user([python, "-c", script, str(device.release(sha)), fresh, str(device.base / name)])
    )


def switch_link(device: Device, sha: str) -> None:
    if link(device, sha).returncode != 0:
        raise Red("link")


def recorded_previous(device: Device) -> str | None:
    """The release before `current` (the link `previous`, written by a successful switch); none when the link is
    missing. An unreadable link is red (`previous_unreadable`): `cleanup` must never take it for absent and remove the
    way back."""
    try:
        name = Path(os.readlink(device.base / "previous")).name
    except FileNotFoundError:
        return None
    except OSError:
        raise Red("previous_unreadable") from None
    return name if SHA.fullmatch(name) else None


def service_state(device: Device) -> list[str]:
    """The command that reads the daemon's state: `launchctl print`, on the hub host `systemctl show` of its unit's
    `ActiveState` and `SubState`."""
    if device.systemd:
        return ["systemctl", "show", UNIT_NAME, "--property=ActiveState,SubState"]
    return ["launchctl", "print", f"system/{LABEL}"]


def state_loaded(device: Device, state: Done) -> bool:
    """The answer of `service_state` says the daemon may still run: loaded in launchd, or a unit whose `ActiveState`
    is one of `ACTIVE`. A `systemctl show` that failed and a `launchctl print` that did not end in time say nothing, so
    neither ever counts as a stopped daemon."""
    if device.systemd:
        words = state.stdout.split()
        return state.returncode != 0 or any(f"ActiveState={value}" in words for value in ACTIVE)
    return state.returncode in (0, TIMED_OUT)


def state_running(device: Device, state: Done) -> bool:
    """The answer of `service_state` says the daemon runs: launchd's `state = running`, or `ActiveState=active` with
    `SubState=running`."""
    if device.systemd:
        words = state.stdout.split()
        return state.returncode == 0 and "ActiveState=active" in words and "SubState=running" in words
    return state.returncode == 0 and "state = running" in state.stdout


def stop(device: Device) -> None:
    device.facts["stopped"] = "asked"  # until a start: an unexpected fault meanwhile is exit 3 (`main`)
    if device.systemd:
        device.system.run(["systemctl", "stop", UNIT_NAME])
    else:
        device.system.run(["launchctl", "bootout", f"system/{LABEL}"])
    until = device.system.clock() + STOP_S
    for _ in range(STOP_S):  # the daemon ends within 10 s of SIGTERM (05-runner.md section 1.1)
        if not loaded(device):
            return
        if device.system.clock() >= until:  # the answers themselves take long
            break
        device.system.sleep(1)
    # the stop was sent: the service manager may still end the daemon later, so the state is not known (exit 3)
    raise Red("daemon_did_not_stop", EXIT_BROKEN)


def loaded(device: Device) -> bool:
    return state_loaded(device, device.system.run(service_state(device)))


def running(device: Device) -> bool:
    """The daemon is loaded and its service manager reports it running."""
    return state_running(device, device.system.run(service_state(device)))


def start(device: Device) -> None:
    if device.systemd:
        # systemd starts the definition it loaded, not the unit on disk: a start always loads the unit first, so a
        # reload an earlier run could not do never lets the old runner start under the new release's name
        device.must(["systemctl", "daemon-reload"], "bootstrap")
        device.must(["systemctl", "start", UNIT_NAME], "bootstrap")
    else:
        device.must(["launchctl", "bootstrap", "system", str(device.plist)], "bootstrap")
    device.facts.pop("stopped", None)


def stop_store(device: Device) -> None:
    """Stop the runner's PostgreSQL before its files are copied or replaced: it can outlive the daemon
    (`store/cluster.py` `restart_inherited`). Pattern of `install/update.py` `stop_store_argv`; its failure is ignored
    (a stopped cluster makes `pg_ctl` fail) and `postmaster.pid` decides."""
    data = device.store / "data"
    stop_argv = [pg_ctl(device), "-D", str(data), "-m", "fast", "-w", "-t", str(PG_STOP_S), "stop"]
    device.system.run(device.with_env(stop_argv))
    try:
        (data / "postmaster.pid").stat()
    except FileNotFoundError:
        return
    except OSError:
        pass  # unreadable: not known to be stopped
    raise Red("store_running")


def pg_ctl(device: Device) -> str:
    """The `pg_ctl` the runner's cluster is stopped with: on a Mac the one the daemon's `PATH` finds, as before; on the
    hub host the first of `AGENT_PG_BIN`, the daemon's `PATH` and `PG_LINUX_DIRS` that holds one, as the runner looks
    for it (the unit's `PATH` names no PostgreSQL directory). None there: the bare name, and `stop_store` judges by
    `postmaster.pid`."""
    if not device.systemd:
        return "pg_ctl"
    folders = [device.env.get("AGENT_PG_BIN", ""), *device.env.get("PATH", "").split(":"), *PG_LINUX_DIRS]
    for folder in folders:
        if folder.startswith("/") and device.system.executable(Path(folder) / "pg_ctl"):
            return str(Path(folder) / "pg_ctl")
    return "pg_ctl"


def store_clone_argv(device: Device, clone: Path) -> list[str]:
    """The copy of the store before a switch: an APFS clone on a Mac (`cp -c`), on the hub host's Linux a copy that
    shares blocks where the file system can (`--reflink=auto`), modes and times kept either way."""
    if device.systemd:
        return ["/bin/cp", "-a", "--reflink=auto", str(device.store), str(clone)]
    return ["/bin/cp", "-cpR", str(device.store), str(clone)]


def login_image(device: Device, sha: str) -> str:
    """On the hub host, before a switch changes anything: the login container image the release will run with - the
    release command's `LOGIN_CONTAINER_IMAGE` (`Conf.login_image`), else the one the unit names (`LOGIN_IMAGE`) - must
    carry the Playwright version of the release's `login` extra in its label `PLAYWRIGHT_LABEL`, because the runner
    refuses an image of another version (`image_version`) and every login would fail after the switch, and its browser
    must run with a window (`SCREEN_LABEL` `window`), because the runner refuses an image without one (`image_screen`,
    2026-12-24). `unset` without
    either (the doctor names `image_unset`), `current` when the label matches; red `login_image_stale` (exit 1, nothing
    changed) otherwise - build the image of the release and name it with `LOGIN_CONTAINER_IMAGE` (central-executor.md
    §12) -, `login_image_unreadable` when either version cannot be read. The image is read through the service
    account's own rootless engine (`XDG_RUNTIME_DIR` of its unit)."""
    image = device.conf.login_image or device.env.get(LOGIN_IMAGE, "")
    if not image:
        return "unset"
    python = str(device.release(sha) / ".venv/bin/python")
    wanted = device.system.run(device.with_env([python, "-c", PLAYWRIGHT_VERSION])).stdout.strip()
    runtime = device.env.get("XDG_RUNTIME_DIR", "")
    if not VERSION.fullmatch(wanted) or not runtime.startswith("/"):
        raise Red("login_image_unreadable")
    label = "|".join("{{index .Config.Labels " + json.dumps(name) + "}}" for name in (PLAYWRIGHT_LABEL, SCREEN_LABEL))
    inspect = ["docker", "image", "inspect", "--format", label, image]
    found = device.system.run(device.with_env(inspect, {"DOCKER_HOST": f"unix://{runtime}/docker.sock"}))
    if found.returncode != 0:
        raise Red("login_image_unreadable")
    version, _, screen = found.stdout.strip().partition("|")
    if version != wanted:
        device.system.out(f"release.switch login_image={version or 'none'} wanted={wanted}")
        raise Red("login_image_stale")
    if screen != SCREEN_WINDOW:
        device.system.out(f"release.switch login_image_screen={screen or 'none'} wanted={SCREEN_WINDOW}")
        raise Red("login_image_stale")
    return "current"


def resume(device: Device, release: Path, drained: str) -> None:
    """End the drain with `release`. A failure is reported and the release goes on: the runner then executes the held
    operations once the marker expires (`MAX_DRAIN_S` after the drain began)."""
    if drained != "unsupported" and device.runner(release, ["operations", "resume"]).returncode != 0:
        device.system.out(f"release.drain resume_failed release={release.name[:12]} expires_s={MAX_DRAIN_S}")


def healthy(device: Device, sha: str, before: str, until: float | None = None) -> bool:
    """The daemon runs and reports a hub connection newer than `before` within `HEALTH_TIMEOUT_S` (the rule and the
    window of `install/update.py` `wait_healthy`, ADR-074 section 6), and not after `until` (clock time): every probe
    must end within the time left (at most `PROBE_S`), so a probe that hangs cannot hold the switch past the drain."""
    deadline = device.system.clock() + device.conf.health_timeout_s
    if until is not None:
        deadline = min(deadline, until)

    def left() -> float:
        return max(1.0, min(PROBE_S, deadline - device.system.clock()))

    while True:
        state = device.system.probe(service_state(device), left())
        if state_running(device, state) and device.system.clock() < deadline:
            try:
                if last_connect(device, device.release(sha), left()) not in ("never", before):
                    return True
            except Red:
                pass
        if device.system.clock() >= deadline:
            return False
        device.system.sleep(HEALTH_POLL_S)


def unchanged(device: Device, sha: str, previous: str, started: float) -> None:
    """Nothing the daemon loads changed: no drain, no restart, running operations go on (`components.py`) - green only
    for a daemon that runs (an earlier exit 3 may have left it stopped without a switch record)."""
    if not running(device):
        raise Red("current_not_running", EXIT_BROKEN)
    device.say("switch", started, commit=sha[:12], runner=previous[:12], state="unchanged")


def checked(device: Device, sha: str) -> bool:
    """What a switch reads before anything changes: on the hub host the login image (`login_image`, red when every
    login would fail after the switch), then whether the release migrates the store (`Plan.store`, read before the
    switch record exists: `plan` refuses it), on a device that updates itself whether the new runner would end a work
    VM (`workvm_check`), and whether this run may still begin a switch (`switch_too_late`, `SWITCH_BY_S`). Last it notes
    the release for the update service (`update_floor`)."""
    if device.systemd:
        login_image(device, sha)
    migrates = plan(device, sha).store
    if device.exact and device.workvms:
        workvm_check(device, sha)
    in_time(device)
    update_floor(device, sha)
    return migrates


def in_time(device: Device) -> None:
    """Red `switch_too_late` when an update the device began itself may begin no switch any more (`SWITCH_BY_S`)."""
    if device.exact and device.system.clock() > device.began + SWITCH_BY_S:
        raise Red("switch_too_late")


def link_release(device: Device, sha: str) -> None:
    """The switch itself, once the old daemon stopped and its store was copied: on the hub host the release's login
    image first (`move_login_image`, never while the old daemon may run), then `current` to the release."""
    move_login_image(device)
    switch_link(device, sha)


@contextlib.contextmanager
def timed(device: Device) -> Iterator[None]:
    """In a run with `--exact`, which the update service ends at its own limit: every command ends within `STEP_S`, one
    with a limit of its own (`probe`) within that."""
    system = device.system
    if device.exact:
        device.system = replace(system, run=lambda argv: system.probe(argv, STEP_S))
    try:
        yield
    finally:
        device.system = system


def switch(device: Device, sha: str) -> None:
    started = device.system.clock()
    if switch_pending(device):
        raise Red("switch_unfinished", EXIT_BROKEN)
    previous = active(device)
    if previous != sha and not plan(device, sha).runner:
        unchanged(device, sha, previous, started)
        return
    if not present(device.release(sha) / MARKER, "marker_unreadable"):
        raise Red("not_prepared")
    if previous == sha:
        # a run after one that ended with exit 3 may find the link switched but the daemon stopped, unhealthy or
        # still drained: green only for a running, connected daemon, and the drain is ended
        if not loaded(device) or not healthy(device, sha, "never"):
            raise Red("current_not_running", EXIT_BROKEN)
        # a release from before the drain has no `operations resume` (and nothing to end)
        release = device.release(sha)
        resume(device, release, "unknown" if drain_supported(device, release) else "unsupported")
        if device.exact and device.workvms:  # `host` installs the work VM part under the runner that runs on
            workvm_check(device, sha, restarts=False)
        device.say("switch", started, commit=sha[:12], state="current")
        return
    migrates = checked(device, sha)
    with timed(device):
        exchange(device, sha, previous, started, migrates=migrates)


def exchange(device: Device, sha: str, previous: str, started: float, *, migrates: bool) -> None:
    """The switch from `previous` to `sha` once every check passed: drain, stop, store clone, link, the work VM
    installation (`workvm_between`), start and health check, or the way back."""
    old = device.release(previous)
    before = "never"
    clone = device.store.with_name(STORE_CLONE)
    # `unknown` until the drain answered: a drain whose answer is unreadable may have set its marker, so it is ended
    drained = "unknown" if drain_supported(device, old) else "unsupported"
    ends = drain_supported(device, device.release(sha))  # read before anything changes: unreadable is red, exit 1
    slots = workvm_between(device, sha, previous)  # likewise: once the switch record exists, `plan` refuses
    in_time(device)  # once more: what was read since `checked` may have taken long, or the Mac slept
    # the marker holds MAX_DRAIN_S from here: the health check ends in time for the way back to stop the new daemon
    until = None if drained == "unsupported" else device.system.clock() + MAX_DRAIN_S - STOP_S - PG_STOP_S - MARGIN_S
    try:
        owe_proof(device)
        if drained == "unknown":
            drained = drain(device, old)
        drained_idle(device, sha, slots)
        stop_idle(device, sha, slots)
        # the old daemon's last hub connection, read after its stop (its PostgreSQL still runs): one during the drain
        # or the stop is no sign of the new runner (pattern of `install/update.py` `check`)
        before = last_connect(device, old, PROBE_S)  # bounded: no runner runs until the switch ends
        stop_store(device)
        device.must(device.as_user(["/bin/rm", "-rf", str(clone)]), "store_clone")
        device.must(device.as_user(store_clone_argv(device, clone)), "store_clone")
        set_pending(device)
    except Stopped:
        raise
    except Red as red:
        keep_old(device, old, drained, red)
    reason, started_new = "unhealthy", False
    try:
        link_release(device, sha)
        if slots is not None:
            install_between(device, sha, until)
        room(device, until)
        started_new = True  # from here the new daemon may run and reach the hub, also when its bootstrap is refused
        start(device)
        ok = healthy(device, sha, before, until)
    except Red as red:
        ok, reason = False, red.reason
    if ok:
        switched(device, sha, previous, drained, started, ends=ends)
        return
    if started_new and migrates:
        no_way_back(device, sha, previous, reason)
    device.system.out(f"release.switch commit={sha[:12]} state={reason} way_back={previous[:12]}")
    # only an installation that began is taken back: a switch that failed before it changed none
    tried = slots if device.facts.get("workvm_began") == sha else None
    rollback(device, sha, previous, clone, before, rewind=not started_new, slots=tried)
    resume(device, old, drained)
    clear_pending(device)  # the way back is complete
    raise Red(reason, EXIT_ROLLED_BACK)


def set_pending(device: Device) -> None:
    """Record that nobody but a person starts the runner once it stopped (`SWITCH_PENDING`)."""
    device.must(device.as_user(["/usr/bin/touch", str(device.base / SWITCH_PENDING)]), "switch_record")


def clear_pending(device: Device) -> None:
    """Drop that record. One left behind makes the next switch red `switch_unfinished` (runbook): never a wrong
    green."""
    pending = device.base / SWITCH_PENDING
    if device.system.run(device.as_user(["/bin/rm", "-f", str(pending)])).returncode != 0:
        device.system.out(f"release.switch record_left={pending}")


def stop_idle(device: Device, sha: str, slots: int | None) -> None:
    """Stop the runner and look once more for work VMs (`stopped_idle`). When an installation follows (`slots`), the
    record comes first: whatever ends this run from the stop on, `Stopped`, a fault or a signal, neither the update
    service nor a later release command starts a runner beside a boundary that may be half changed. It goes only where a
    runner may start (`keep_old`, `restart`, the end of a switch). A stop nobody confirmed is red as before, but where a
    start could end a work VM (`start_ends`) the same look comes first: `keep_old` tries that start, and the runner may
    have stopped."""
    if slots is not None:
        set_pending(device)
    try:
        stop(device)
    except Red:
        if start_ends(device, slots):
            stopped_idle(device, sha, slots)
        raise
    stopped_idle(device, sha, slots)


def room(device: Device, until: float | None) -> float | None:
    """How long the switch may still take before it starts the new daemon; None without a drain. Red
    `switch_out_of_time` when too little is left for the health check (`START_ROOM_S`): a daemon started that late could
    execute held operations after the drain marker expired, and nobody could take it back in time."""
    if until is None:
        return None
    left = until - min(START_ROOM_S, device.conf.health_timeout_s) - device.system.clock()
    if left <= 0:
        raise Red("switch_out_of_time")
    return left


def install_between(device: Device, sha: str, until: float | None) -> None:
    """The work VM installation of a switch (`workvm_between`), within the time the drain leaves (`room`). On a device
    that updates itself from root's own source; one that refused before it changed the boundary has not begun."""
    left = room(device, until)
    seconds = WORKVM_INSTALL_S if left is None else min(WORKVM_INSTALL_S, left)
    device.facts["workvm_began"] = sha
    if device.exact:
        try:
            own_workvm(device, sha, [], "workvm_install", EXIT_RED, seconds=seconds)
        except Red as red:
            if red.reason != "workvm_install":
                del device.facts["workvm_began"]
            raise
    else:
        release_workvm(device, sha, seconds)
    device.facts["workvm"] = sha


def switched(device: Device, sha: str, previous: str, drained: str, started: float, *, ends: bool) -> None:
    """The new release is healthy: end the drain, drop the clone and the switch record, point `previous` back.
    `drained` is the drain of the old release (the line reports it); `ends` says whether the new release can end it."""
    # only now: nothing ran twice if the way back had come (a release from before the drain has no `operations
    # resume`: `ends` is then false, decided by `switch` before it changed anything; the line still names the drain)
    resume(device, device.release(sha), drained if ends else "unsupported")
    device.system.run(device.as_user(["/bin/rm", "-rf", str(device.store.with_name(STORE_CLONE))]))
    link(device, previous, "previous")  # kept by `cleanup`; a failure here costs only that
    clear_pending(device)
    device.facts["previous"] = previous
    if device.facts.get("workvm") == sha:
        with contextlib.suppress(Red):  # without its record `host` installs once more, which changes nothing
            record(device, WORKVM_INSTALLED, sha)
    with contextlib.suppress(Red):  # `host` notes it again
        note_installation(device, sha)
    device.say("switch", started, commit=sha[:12], previous=previous[:12], drain=drained, state="running")


def no_way_back(device: Device, sha: str, previous: str, reason: str) -> NoReturn:
    """The started new daemon migrated the store: the previous release refuses it (`migration_unknown`), so there is
    no automatic way back. The new release stays `current`, stopped while its drain still holds (the health check ends
    in time for that), so it executes nothing once the marker expires and a restore of the clone by hand runs no held
    operation twice; then a fix forward or that restore (runbook). The line names the release the switch came from
    (`from=`): the link `previous` is written only by a green switch. Exit 3."""
    device.system.out(
        f"release.switch commit={sha[:12]} state={reason} way_back=none store=migrated from={previous[:12]}"
    )
    try:
        stop(device)
    except Red as red:
        raise Red(f"way_back_migrated+{red.reason}", EXIT_BROKEN) from None
    raise Red("way_back_migrated", EXIT_BROKEN)


def keep_old(device: Device, old: Path, drained: str, red: Red) -> NoReturn:
    """Red before anything was switched: the old release runs on (started again if the stop got that far, `start_old`)
    and executes again. Exit 1; exit 3 when the old daemon cannot be started again: its drain is ended all the same,
    because a daemon whose state nobody could read may still run."""
    clear_pending(device)  # nothing was changed: the update service may start the old daemon as well
    try:
        start_old(device)
    except Red as failed:
        red = Red(f"{red.reason}+{failed.reason}", EXIT_BROKEN)
    resume(device, old, drained)
    raise red


def start_old(device: Device) -> None:
    """Start the unchanged old daemon unless it is loaded. A service manager that did not answer in time says neither
    (`state_loaded`), so the start is tried - launchd refuses it for a loaded daemon - and then the state is asked
    again, `START_TRIES` times."""
    for left in reversed(range(START_TRIES)):
        state = device.system.run(service_state(device))
        unknown = state.returncode == TIMED_OUT
        if not unknown and state_loaded(device, state):
            device.facts.pop("stopped", None)
            return
        try:
            start(device)
            return
        except Red:
            if not unknown or left == 0:
                raise
        device.system.sleep(1)


def rollback(
    device: Device, sha: str, previous: str, clone: Path, before: str, *, rewind: bool, slots: int | None
) -> None:
    """The way back after the switch: old `current`, start, health. A new daemon that was started may have reached the
    hub (its WebSocket, or pushes and registrations over HTTP), so its store stays - the runner store is forward-only
    (ADR-504 section 8) - and the previous release starts on it; the clone (`STORE_CLONE`) stays for a restore by hand.
    Only when the new daemon was never started (`rewind`) does the clone go back, the store moved aside first.
    After a work VM installation of the new release that began (`slots`, `workvm_between`; also one that failed
    halfway) the previous release installs its own before it starts; when that fails its runner runs, but nobody knows
    its boundary (exit 3, `way_back_workvm`). That installation never ends a work VM: when one runs in a slot it would
    take away - only a new daemon that was started can have started one there - the way back stops before it and no
    runner runs (exit 3, `workvm_slots_busy`). None runs either when the previous installation failed and a work VM
    runs: the boundary may be the new release's, also with the same slots, and the runner would end it
    (`all_idle`)."""
    boundary = True
    try:
        stop(device)
        if slots is not None and not rewind and not device.exact:  # there the installation itself refuses
            workvm_idle(device, sha, slots)
        base = before if rewind else connection(device, previous, sha)
        stop_store(device)
        if rewind:
            restore_clone(device, clone)
        switch_link(device, previous)
        back_login_image(device)  # the hub host: the previous release with the image it ran with
        if slots is not None:
            try:
                back_workvm(device, previous)
            except Red:
                boundary = False
                all_idle(device, sha)
        start(device)
    except Red as red:
        raise Red(red.reason, EXIT_BROKEN) from None
    if not healthy(device, previous, base):
        raise Red("way_back_unhealthy", EXIT_BROKEN)
    if not boundary:
        raise Red("way_back_workvm", EXIT_BROKEN)


def restart(device: Device, sha: str, slots: int) -> None:
    """The work VM installation of `sha`, which changes the slot accounts, while the runner that runs `sha` is stopped:
    a runner counts its slots at its start and would take the new boundary for a broken one - it ends its work VMs and
    starts none. No work VM runs beyond the first `slots` meanwhile (`slots_kept`), so none ends either when the
    installation fails: the runner starts again and the next run installs again. The drain lasts until the new hub
    connection, as in a switch. Exit 4 while the runner runs on, exit 3 when it does not come back, also because a work
    VM runs that it would end (`Stopped`)."""
    started = device.system.clock()
    release = device.release(sha)
    drained = "unknown" if drain_supported(device, release) else "unsupported"
    table = slot_table(device)
    try:
        if drained == "unknown":
            drained = drain(device, release)
        drained_idle(device, sha, slots)
        stop_idle(device, sha, slots)
        before = last_connect(device, release, PROBE_S)
    except Stopped:
        raise
    except Red as red:
        code = EXIT_BROKEN if red.code == EXIT_BROKEN else EXIT_IMAGES
        keep_old(device, release, drained, Red(red.reason, code))
    failed: Red | None = None
    try:
        release_workvm(device, sha)
    except Red as red:
        failed = red
        # the installation writes the slot accounts before the boundary: the same ones say it changed neither
        if slot_table(device) != table:
            all_idle(device, sha)
    clear_pending(device)  # no work VM can end by a start any more
    try:
        start(device)
    except Red as red:
        raise Red(red.reason, EXIT_BROKEN) from None
    if not healthy(device, sha, before):
        raise Red("restart_unhealthy", EXIT_BROKEN)
    resume(device, release, drained)
    device.say("restart", started, commit=sha[:12], drain=drained, state="running")
    if failed is not None:
        raise failed


def connection(device: Device, previous: str, sha: str) -> str:
    """The last hub connection in the store, read after the new daemon's stop (its PostgreSQL still runs): the base the
    previous release must connect past. Read with the previous release, else the new one; neither: exit 3."""
    for release in (previous, sha):
        with contextlib.suppress(Red):
            return last_connect(device, device.release(release), PROBE_S)
    raise Red("way_back_unknown", EXIT_BROKEN)


def restore_clone(device: Device, clone: Path) -> None:
    """The clone as the store; the store moves aside first and comes back when the clone does not move in."""
    aside = device.store.with_name(STORE_ASIDE)
    device.must(device.as_user(["/bin/rm", "-rf", str(aside)]), "store_restore")
    device.must(device.as_user(["/bin/mv", str(device.store), str(aside)]), "store_restore")
    if device.system.run(device.as_user(["/bin/mv", str(clone), str(device.store)])).returncode != 0:
        device.system.run(device.as_user(["/bin/mv", str(aside), str(device.store)]))
        raise Red("store_restore")
    device.system.run(device.as_user(["/bin/rm", "-rf", str(aside)]))


def output_tail(done: Done) -> list[str]:
    """The last `OUTPUT_LINES` non-empty lines of a command's output (stdout, then stderr), each as one line of
    printable ASCII (any other character `?`) of at most `OUTPUT_WIDTH` characters."""
    lines = [line for text in (done.stdout, done.stderr) for line in text.splitlines() if line.strip()]
    shown = ("".join(char if " " <= char <= "~" else "?" for char in line) for line in lines[-OUTPUT_LINES:])
    return [line[:OUTPUT_WIDTH] for line in shown]


def refused_as_exists(done: Done) -> bool:
    """The work image build failed only because the image of its name is already there (`WORKVM_IMAGE_EXISTS`)."""
    return done.returncode != 0 and WORKVM_IMAGE_EXISTS in done.stderr.splitlines()


def work_image_current(device: Device, sha: str, templates: dict[str, str]) -> str | None:
    """The name of the ready work image when it carries the source tag of the release's own `images/`, else None:
    `workvm image list` of the release with the release's templates (`TEMPLATES`) reads the store's newest `ready` image
    and the tag of those sources (`workvm.image.source state=current`, as the root maintenance reads it,
    `install.root.ensure_work_image`). An image that is not `ready` (a build that failed or never registered), one of
    other sources and a list that cannot be read are None: the refused build stays red."""
    done = device.runner(device.release(sha), ["workvm", "image", "list", "--json"], templates)
    lines = done.stdout.strip().splitlines()
    try:
        found = json.loads(lines[-1]) if done.returncode == 0 and lines else None
    except ValueError:
        return None
    if not isinstance(found, dict) or found.get("ok") is not True or not isinstance(found.get("facts"), list):
        return None
    source = next(iter(facts(found, "workvm.image.source")), None)
    if source is None or source.get("state") != "current":
        return None
    ready, tag = source.get("ready"), source.get("tag")
    if not isinstance(ready, str) or not isinstance(tag, str) or not ready.endswith(f"-{tag}"):
        return None
    return ready


def images(device: Device, sha: str) -> None:
    """Build each configured image whose bundle the release changes against the commit it was last built from
    (`plan`, `BUILT`), with the release's own runner command, and record it; an image the release does not change is
    not built. A failed build records nothing, so the next release builds it again. A work image build refused because
    the image of the release's sources was already built that day counts as built (`work_image_current`)."""
    started = device.system.clock()
    wanted = plan(device, sha)
    if not any(wanted.images.values()):
        device.say("images", started, commit=sha[:12], state="unchanged")
        return
    # the build registers the image in the store the release's runner serves from: only once `current` is the release,
    # or when the release does not change the runner (then its code is the running code)
    if wanted.runner and active(device) != sha:
        raise Red("not_switched")
    if not present(device.release(sha) / MARKER, "marker_unreadable"):
        raise Red("not_prepared")
    # from the templates of the release itself, whatever the daemon's settings name: the build is what `BUILT` records
    tree = device.release(sha) / "images"
    templates = {f"AGENT_RUNNER_{key}": str(tree / file) for key, file in TEMPLATES.items()}
    for name, build in wanted.images.items():
        step = device.system.clock()
        if not build:
            device.say(f"images.{name}", step, state="unchanged")
            continue
        done = device.runner(device.release(sha), list(IMAGE_COMMANDS[name]), templates)
        existing = work_image_current(device, sha, templates) if name == "workvm" and refused_as_exists(done) else None
        if existing is not None:
            # built before (the same sources, the same day): the ready image is the release's, so it counts as built
            device.say(f"images.{name}", step, state="current", build="exists", image=existing)
            record_built(device, name, sha)
            continue
        device.say(f"images.{name}", step, state="ready" if done.returncode == 0 else "failed")
        if done.returncode != 0:
            for line in output_tail(done):
                device.system.out(f"release.images.{name}.output {line}")
            raise Red(f"image_{name}_failed", EXIT_IMAGES)
        record_built(device, name, sha)
    device.say("images", started, commit=sha[:12], state="built")


def images_and_host(device: Device, sha: str, *, planned: bool) -> None:
    """`images`, then `host` - also after a failed image build (exit 4): the host parts do not depend on the images,
    so a failed golden never leaves the work VM installation or Claude Code behind the switched runner. The build's
    failure is reported after them. A host part red with exit 4 as well is named on its own line (`release.host
    state=red reason=<reason>`) and the build's failure stays the red line; a host red with another exit code wins.
    First the release is noted for the update service (`update_floor`): one that keeps the runner made no switch. On a
    device that updates itself a work VM installation its switch did not run comes before the image builds, which take
    long."""
    if not plan(device, sha).runner or active(device) == sha:
        update_floor(device, sha)
    if device.exact and plan(device, sha).workvm_host and active(device) == sha:
        owe_proof(device, EXIT_IMAGES)
        workvm_part(device, sha, sha)
    try:
        images(device, sha)
    except Red as failed:
        if failed.code != EXIT_IMAGES:
            raise
        try:
            host(device, sha, planned=planned)
        except Red as part:
            if part.code != EXIT_IMAGES:
                raise  # a host red of another exit code wins over the build's exit 4
            device.system.out(f"release.host state=red reason={part.reason}")
        raise
    host(device, sha, planned=planned)


def host(device: Device, sha: str, *, planned: bool = False) -> None:
    """The host parts that follow the runner and the golden (no step by hand, KONZEPT E-50), each only when it differs:
    the work VM installation (`workvm install`, work-vms.md §3) on a device with work VMs (`Device.workvms`) when its
    own code changed since the release it last ran with (`Plan.workvm_host`, `WORKVM_INSTALLED`), with the command of
    `current` (on a device that updates itself always, from a source of root's own, `workvm_install`)
    and without any quota (#1855: the work volume has none; `workvm unquota` moves an older one), and
    Claude Code on the host (runner-installation.md §1) when its version is not the golden's pin of the release or,
    on a device of the legacy path (`Device.login_path`), when it is missing; a stripped host without it
    gets none (`claude_code`); and the second agent program's login program by the same rule when it is not the
    release's pin of the device's build (`program_login`); then the update service of a Mac (`update_service`). A
    failure is exit 4: the runner runs.

    A switch ran the work VM installation before the new runner started (`workvm_between`). Here it
    runs beside a runner that runs on - one the release keeps, or the release again (`workvm_part`). Last, on a device
    with work VMs, the runner proves that the network boundary holds and that a work VM starts (`workvm_proof`)."""
    started = device.system.clock()
    if planned and not (plan(device, sha).needed or plan(device, sha).host):
        # `all` decided before its switch: a device the release does not change keeps its host as it is (the release
        # command calls `images` only on devices that change)
        device.say("host", started, state="not_needed")
        return
    # otherwise not gated on the plan: run on its own after the switch, the plan keeps the runner it just switched
    # to; each part checks itself whether it differs, so a call again after an exit 4 does what is left
    wanted = plan(device, sha)
    if wanted.runner and active(device) != sha:
        raise Red("not_switched")  # the host follows the runner the release switches to
    running = active(device)
    owe_proof(device, EXIT_IMAGES)
    if not device.workvms:
        workvm = "not_installed"
    elif not wanted.workvm_host:
        workvm = "current"
    else:
        workvm_part(device, sha, running)
        workvm = "installed"
    claude = claude_code(device, sha)
    program = program_login(device, sha)
    update = update_service(device, sha)
    if update != "not_configured":
        device.system.out(f"release.host update={update}")
    note_installation(device, sha)
    if device.workvms:
        workvm_proof(device, running)
    device.say("host", started, workvm=workvm, claude=claude, program=program)


def workvm_part(device: Device, sha: str, running: str) -> None:
    """`workvm install` as root with the daemon's settings beside the runner that runs `running`, unless this run did it
    already, and its record. A device that updates itself runs it from root's own source (`own_workvm`), which keeps
    the number of slots. The release command runs it from the release's directory; when it changes the slot accounts -
    their number, or one is made anew - the runner is stopped for it (`restart`). An account the installed wrapper
    names and that is gone answers like a lookup that failed: `workvm_slots_busy`, and a person installs."""
    if device.facts.get("workvm") != running:
        if device.exact:
            own_workvm(device, sha, [], "workvm_install", EXIT_IMAGES)
        else:
            slots, created = planned_slots(device, running, EXIT_IMAGES)
            kept = slots_kept(device, slots)
            workvm_idle(device, running, kept, EXIT_IMAGES)
            if slots == installed_slots(device) and not created:
                release_workvm(device, running)
            else:
                restart(device, running, kept)
        device.facts["workvm"] = running
    record(device, WORKVM_INSTALLED, running)


def root_workvm(device: Device, sha: str, words: Sequence[str], seconds: float) -> Done:
    """`agent-runner workvm <words>` of the release `sha` as root with the daemon's settings, within `seconds`."""
    assignments = [f"{key}={value}" for key, value in sorted(device.env.items())]
    argv = [str(device.release(sha) / ".venv/bin/python"), "-m", "agent_runner", "workvm", *words]
    return device.system.probe(["/usr/bin/env", "-i", *assignments, *argv], seconds)


def release_workvm(device: Device, sha: str, seconds: float = WORKVM_INSTALL_S) -> None:
    """`workvm install` with the command of the release `sha`, within `seconds`."""
    done = root_workvm(device, sha, ["install", "--runner-account", device.user], seconds)
    if done.returncode != 0:
        device.system.out(f"release.host workvm_install_output {plan_cause(done)}")
        raise Red("workvm_install", EXIT_IMAGES)


def back_workvm(device: Device, previous: str) -> None:
    """The work VM installation of the previous release on the way back; on a device that updates itself the one root
    noted (`workvm_between`), never one the runner account names."""
    if device.exact:
        own_workvm(device, device.facts["way_back"], [], "workvm_install", EXIT_RED, seconds=WORKVM_INSTALL_S)
    else:
        release_workvm(device, previous)


def planned_slots(device: Device, sha: str, code: int = EXIT_RED) -> tuple[int, int]:
    """How many slots `workvm install` of the release `sha` would set up and how many of their accounts it would make,
    by its own `--plan`, which changes nothing; red `workvm_slots_unknown` without an answer."""
    done = root_workvm(device, sha, ["install", "--runner-account", device.user, "--plan", "--json"], STEP_S)
    try:
        found = facts(json.loads(done.stdout.strip().splitlines()[-1]), "workvm.plan")
        fact = next(fact for fact in found if fact.get("step") == "accounts")
        return int(str(fact["count"])), int(str(fact["create"]))
    except (ValueError, TypeError, KeyError, IndexError, StopIteration):
        device.system.out(f"release.host workvm_plan_output {plan_cause(done)}")
        raise Red("workvm_slots_unknown", code) from None


def workvm_idle(device: Device, sha: str, slots: int, code: int = EXIT_RED) -> None:
    """Red `workvm_slots_busy` while a slot account beyond the first `slots` runs a work VM, also when that cannot be
    told (`agent-runner workvm idle` of `sha`): an installation with that many slots would end it. A device that
    updates itself asks from root's own source, and always about every slot."""
    if device.exact:
        own_workvm(device, sha, ["--idle"], "workvm_idle", code, tries=1)
        return
    done = root_workvm(device, sha, ["idle", "--from", str(slots)], STEP_S)
    if done.returncode != 0:
        device.system.out(f"release.host workvm_idle_output {plan_cause(done)}")
        raise Red("workvm_slots_busy", code)


def workvm_between(device: Device, sha: str, previous: str) -> int | None:
    """Whether a switch installs the work VM part between the stop of the old runner and the start of the new one: None,
    or the number of slots whose work VMs may run on meanwhile (`slots_kept`), after a look that none runs beyond them
    (`workvm_idle`); the way back installs the previous release's part again, so both releases count. A runner counts
    its slots once, at its start, and knows only the boundary of its own release: an installation after its start leaves
    it with one it does not know (`anchor_mismatch`), and it ends its work VMs and starts none until its next restart
    (2026-12-26, every device). With fewer slots than installed, because the settings on disk changed, it is due also
    when its code did not change: the runner that starts counts the fewer ones. A device that updates itself asks
    about the slots on its own (`workvm_check`); here it only finds the release root noted as installed (red
    `way_back_unapproved` without one) and loads its source, so that a way back needs nothing from GitHub."""
    if not device.workvms:
        return None
    if device.exact:
        noted = noted_installation(device)
        if noted is None:
            raise Red("way_back_unapproved")
        device.facts["way_back"] = noted
        with own_source(device, noted, EXIT_RED):
            return installed_slots(device)
    slots = planned_slots(device, sha)[0]
    if slots >= installed_slots(device) and not plan(device, sha).workvm_host:
        return None
    slots = slots_kept(device, min(slots, planned_slots(device, previous)[0]))
    workvm_idle(device, sha, slots)
    return slots


def noted_installation(device: Device) -> str | None:
    """The approved release whose work VM installation the device has (`INSTALLATION`); None without a note of root's
    own or when `current` moved since: the note then says nothing of the runner a way back would start."""
    try:
        words = read_trusted(device.system.update_base / INSTALLATION).decode("ascii").split()
    except (OSError, ValueError):
        return None
    known = len(words) == 2 and all(SHA.fullmatch(word) for word in words) and words[1] == active(device)
    return words[0] if known else None


def note_installation(device: Device, sha: str) -> None:
    """Note `sha`, the release this run was told to install, as the one whose work VM installation the device has: it
    was installed, or `plan` found the same one. Only beside the update service, whose way back reads it. Red
    `installation_record` is exit 4."""
    base = device.system.update_base
    if not device.workvms or not (device.exact or present(base / "config.json", "installation_record")):
        return
    try:
        replace_file(base / INSTALLATION, f"{sha} {active(device)}\n".encode("ascii"), 0o644)
    except OSError:
        raise Red("installation_record", EXIT_IMAGES) from None


def installation_unnoted(device: Device) -> bool:
    """Whether a device with the update service lacks that note, without which it begins no update of its own."""
    service = device.workvms and present(device.system.update_base / "config.json", "installation_record")
    return service and noted_installation(device) is None


def slots_kept(device: Device, slots: int) -> int:
    """How many slots may run a work VM while an installation with `slots` slots begins: these, or none with fewer slots
    than are installed. A runner that starts counts the fewer ones also when the installation failed; beside the old
    boundary it would end every work VM, also in a slot that stays (`agent_runner.workvm.cli` `check_slots` refuses the
    same on a device that updates itself)."""
    return slots if slots >= installed_slots(device) else 0


def drained_idle(device: Device, sha: str, slots: int | None) -> None:
    """Once more after the drain, right before the stop: an operation it waited for may have started a work VM, and the
    runner still runs on."""
    if device.exact:
        if device.workvms:
            workvm_check(device, sha, tries=1)  # `checked` read the same files, so nothing has to come from GitHub
    elif slots is not None:
        workvm_idle(device, sha, slots)


def stopped_idle(device: Device, sha: str, slots: int | None) -> None:
    """And once the runner stopped, so no work VM starts any more. One that started in between, in a slot that goes,
    would end with any runner started now when the number shrinks (`slots_kept`): then none starts (`Stopped`). A
    device that updates itself is asked only about that (`workvm_check`)."""
    ends = start_ends(device, slots)
    if device.exact:
        if device.workvms:
            asked_again(device, lambda: workvm_check(device, sha, tries=1), ends=ends)
    elif slots is not None:
        asked_again(device, lambda: workvm_idle(device, sha, slots), ends=ends)


def start_ends(device: Device, slots: int | None) -> bool:
    """Whether a runner that starts before the installation could end a work VM: with fewer slots than are installed
    (`slots_kept` is 0 then), and always on a device that updates itself, which does not say how many stay."""
    return device.workvms if device.exact else slots == 0


def all_idle(device: Device, sha: str) -> None:
    """After an installation that failed and before a runner starts: nobody knows whether the boundary is the one that
    runner will look for, and beside another one it ends every work VM. `Stopped` unless none runs."""
    asked_again(device, lambda: workvm_idle(device, sha, 0), ends=True)


def asked_again(device: Device, ask: Callable[[], None], *, ends: bool) -> None:
    """`ask` while the runner is stopped, `START_TRIES` times: a lookup without an answer may have one a second later.
    `ends`: a runner started now would end the work VM, so none starts (`Stopped`) and `SWITCH_PENDING`, written before
    the stop (`stop_idle`), stays: beside it neither the update service (`self_update.py` `start_runner`) nor a release
    command starts one."""
    for left in reversed(range(START_TRIES)):
        try:
            ask()
            return
        except Red as red:
            if left == 0 and not ends:
                raise
            if left == 0:
                raise Stopped(red.reason, EXIT_BROKEN) from None
        device.system.sleep(1)


def slot_table(device: Device) -> str:
    """The slot accounts with their UIDs, as the installed wrapper names them; empty without one."""
    try:
        text = device.system.workvm_wrapper.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    return " ".join(f"{account}={uid}" for uid, account in WORKVM_SLOT.findall(text))


def installed_slots(device: Device) -> int:
    """The number of slot accounts the installed wrapper names; 0 without a wrapper or one without a table."""
    return len(slot_table(device).split())


def owe_proof(device: Device, code: int = EXIT_RED) -> None:
    """Note, before an update changes a device with work VMs, that its runner owes the proof (`UNPROVEN`)."""
    if device.workvms:
        device.must(device.as_user(["/usr/bin/touch", str(device.base / UNPROVEN)]), "proof_record", code)


def proof_of_switch(device: Device, sha: str, phase: str) -> None:
    """The proof at the end of the phase `switch` on its own, also when `current` was the release before; `all` proves
    last (`host`). It is owed before it is asked for: when it fails on a device whose `current` was the release and that
    had nothing else to do, the next plan does not pass it by."""
    if phase == "switch" and device.workvms and active(device) == sha:
        owe_proof(device, EXIT_IMAGES)
        workvm_proof(device, sha)


def workvm_proof(device: Device, sha: str) -> None:
    """The runner of `sha`, which runs, proves its work VMs (`agent-runner workvm prove`, `agent_runner.workvm.proof`):
    a fresh look at the network boundary, a work VM that really starts and answers, and the boundary once more. Test
    runs that outlived the restart may hold the room for that VM while the boundary holds: `occupied`, no fault of the
    release, so the update goes on, but the proof stays owed (`UNPROVEN`). Anything else is red `workvm_proof_<cause>`
    (exit 4) and stays owed as well; no answer at all is `workvm_proof_unanswered`. A release from before the proof has
    none: its commit says so (`release_git`), never the release directory, which may be damaged."""
    started = device.system.clock()
    release, owed = device.release(sha), str(device.base / UNPROVEN)
    known = release_git(device, "ls-tree", "--name-only", sha, "--", PROOF_MODULE)
    if known.returncode != 0:
        raise Red("release_unreadable", EXIT_IMAGES)
    if not known.stdout.strip():
        device.system.run(device.as_user(["/bin/rm", "-f", owed]))
        device.say("proof", started, workvm="unsupported")
        return
    try:
        found = next(iter(facts(device.document(release, ["workvm", "prove"], PROOF_S), "workvm.proof")), {})
    except Red:
        found = {}
    state = found.get("state")
    if state not in ("proven", "occupied"):
        cause = str(found.get("cause"))
        raise Red(f"workvm_proof_{cause if cause in PROOF_CAUSES else 'unanswered'}", EXIT_IMAGES)
    if state == "proven":
        device.system.run(device.as_user(["/bin/rm", "-f", owed]))  # one left behind costs one more proof
    device.say("proof", started, workvm=state)


def workvm_check(device: Device, sha: str, *, restarts: bool = True, tries: int = OWN_TRIES) -> None:
    """Before the switch, and again after its drain: `workvm_slots_busy` while the new runner would end a running work
    VM, because the settings on disk give the device other slots than its boundary serves (`agent_runner.workvm.cli`
    `check_slots`). `restarts` false, when the runner already runs the release: `workvm_slots_changed` for any other
    number of slots, because the runner that runs on would not know the boundary of the installation."""
    own_workvm(device, sha, ["--check" if restarts else "--check-running"], "workvm_check", EXIT_RED, tries=tries)


def own_workvm(
    device: Device,
    sha: str,
    words: Sequence[str],
    reason: str,
    code: int,
    *,
    tries: int = OWN_TRIES,
    seconds: float | None = None,
) -> None:
    """The work VM installation of `sha` on a device that updates itself, from root's own source (`own_source`) with the
    Python of this script and nothing of the release's environment (`agent_runner.workvm.cli` `main`), within `seconds`
    when given. Red `reason` with `code`, or one of `WORKVM_SLOTS` and `workvm_source`."""
    assignments = [f"{key}={value}" for key, value in sorted(device.env.items())]
    with own_source(device, sha, code, tries) as source:
        argv = [sys.executable, "-I", "-c", INSTALL_BOOT, str(source), "--runner-account", device.user, *words]
        argv = ["/usr/bin/env", "-i", *assignments, *argv]
        done = device.system.run(argv) if seconds is None else device.system.probe(argv, seconds)
    if done.returncode != 0:
        device.system.out(f"release.host {reason}_output {plan_cause(done)}")
        named = [found.group(1) for found in map(WORKVM_SLOTS.match, done.stderr.splitlines()) if found]
        raise Red(named[-1] if named else reason, code)


@contextlib.contextmanager
def own_source(device: Device, sha: str, code: int, tries: int = OWN_TRIES) -> Iterator[Path]:
    """The runner's source of `sha` for a device that updates itself, which never runs a file of the runner account as
    root: from the update service's own clone, which holds the commit the service proved, in a directory of root's.
    Red `workvm_source` with `code`."""
    base = device.system.update_base
    try:
        for left in base.glob(".source.*"):  # a run that was killed or could not remove it
            shutil.rmtree(left, ignore_errors=True)
        # one that cannot be removed says nothing about the installation; the next run tries again
        folder = tempfile.TemporaryDirectory(dir=base, prefix=".source.", ignore_cleanup_errors=True)
        source = Path(folder.name) / "src"
        source.mkdir()
    except OSError:
        raise Red("workvm_source", code) from None
    with folder:
        tree = ["--work-tree", str(source), "read-tree", "-u", "--reset", f"{sha}:src"]
        if own_git(device, *tree, env=[f"GIT_INDEX_FILE={folder.name}/index"], tries=tries).returncode != 0:
            raise Red("workvm_source", code)
        yield source


def host_wanted(device: Device, sha: str, workvm_host: bool) -> bool:
    """Whether `host` has something to do for this release (part of `plan`): the work VM installation's own code
    changed (`workvm_host`, only on a device with work VMs), the second program's login program is not the release's
    pin (`program_wanted`), or the host's Claude Code is not the release's pin - also a missing one on a device of the
    legacy path (an unreadable pin counts: `host` reports it; a stripped host without Claude Code needs none,
    `claude_code`), or the update service is not the release's (`update_wanted`) or lacks the note of the work VM
    installation (`installation_unnoted`), or the runner still owes the proof of its work VMs (`UNPROVEN`)."""
    if device.workvms and present(device.base / UNPROVEN, "proof_unreadable"):
        return True
    if workvm_host or program_wanted(device, sha) or update_wanted(device, sha) or installation_unnoted(device):
        return True
    found = host_claude(device)
    if found is None and not device.login_path:
        return False
    try:
        return found != claude_pin(device, sha)
    except Red:
        return True


def read_trusted(path: Path, limit: int = MAX_SCRIPT) -> bytes:
    """A file of the update service by the service's own rule (`self_update.py` `read_trusted`): a plain file of root,
    never through a link, that nobody else can write, of at most `limit` bytes; else an `OSError`."""
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(handle, "rb") as opened:
        found = os.fstat(opened.fileno())
        if not stat.S_ISREG(found.st_mode) or found.st_uid != os.geteuid() or found.st_mode & 0o022:
            raise OSError("not a trusted file")
        content = opened.read(limit + 1)
    if len(content) > limit:
        raise OSError("too large")
    return content


def kept_config(path: Path) -> bytes:
    """The configuration a device has, by the rules of the service that reads it (`read_trusted`, `self_update.py`
    `load_config`), in the form a release command writes. Anything else is an `OSError` or a `ValueError`: nobody knows
    whose approval keys it names."""
    content = read_trusted(path, MAX_CONFIG)
    document = json.loads(content)
    if not isinstance(document, dict) or set(document) != {"approvers", "device_id", "order", "current"}:
        raise ValueError("config")
    keys, words = document["approvers"], [document[name] for name in ("device_id", "order", "current")]
    if not isinstance(keys, list) or not keys or not all(isinstance(word, str) for word in (*keys, *words)):
        raise ValueError("config")
    if not all(APPROVER.fullmatch(key) for key in keys) or not DEVICE_ID.fullmatch(words[0]):
        raise ValueError("config")
    if not all(word.startswith("/") for word in words[1:]):
        raise ValueError("config")
    return content


def update_config(device: Device) -> bytes | None:
    """The trusted configuration of the update service (`self_update.py`): a new one when the release command names the
    approval keys, with the device's ID and where the runner keeps its order and its active release; else the one the
    device has, None without one. A run the update service started names no keys, so a release never changes whom the
    device trusts. One the service itself would not trust is never written again as root's (`update_config_untrusted`):
    only a release command that names the keys replaces it."""
    if not device.conf.approvers:
        try:
            return kept_config(device.system.update_base / "config.json")
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise Red("update_config_untrusted", EXIT_IMAGES) from None
    home = Path(device.env["AGENT_RUNNER_HOME"])
    try:
        found = json.loads((home / "device.json").read_text(encoding="utf-8"))["device_id"]
    except (OSError, ValueError, KeyError, TypeError):
        found = None
    if not isinstance(found, str) or not DEVICE_ID.fullmatch(found):
        raise Red("update_device_unknown", EXIT_IMAGES)
    document = {
        "approvers": sorted(set(device.conf.approvers)),
        "device_id": found,
        "order": str(home / UPDATE_ORDER),
        "current": str(device.current),
    }
    return json.dumps(document, sort_keys=True).encode("utf-8")


def update_path(device: Device) -> str:
    """The `PATH` of the update service: the runner daemon's, checked before the service gets it (`foreign_path`)."""
    return device.env.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")


def python_folder(device: Device) -> Path:
    """Where the update service's own Python goes: a directory of root's, named by the digest of its build."""
    return device.system.update_base / f"python-{device.system.update_python[1][:12]}"


def service_python(device: Device) -> str:
    """The Python of the update service: its own (`python_folder`), the same on every Mac, never the one of the release
    venvs (`Device.python`), which may belong to the runner account. A device that updates itself keeps the one that
    runs this script: it gets nothing but its own release from GitHub (KONZEPT E-93 point 11), so a newer build comes
    with the next release command."""
    return device.system.python() if device.exact else str(python_folder(device) / "bin/python3")


def python_fault(device: Device, python: str) -> str | None:
    """Why this Python is none for the service, None when it is one: root may start it (`not_trusted` otherwise,
    `foreign_python`, asked first) and it has what the service needs (`UPDATE_PYTHON_CHECK`, `plan_cause`)."""
    home = Path(device.env["AGENT_RUNNER_HOME"])
    if not device.system.foreign_python(python, home, device.system.admin()):
        return "not_trusted"
    done = device.system.run([python, "-I", "-c", UPDATE_PYTHON_CHECK])
    return None if done.returncode == 0 else plan_cause(done)


def prove_python(device: Device, python: str) -> None:
    """Red `update_python` for a Python that is none for the service, after the line that says why."""
    fault = python_fault(device, python)
    if fault is not None:
        device.system.out(f"release.host update_python_output {fault}")
        raise Red("update_python", EXIT_IMAGES)


def unpack(tarball: bytes, folder: Path) -> None:
    """The files and links of a gzip tarball below `folder`, without its owners and its modes for others; anything else
    in it, or a name or a link that leads out of `folder`, is a `TarError`. Of its own, because the filters of
    `tarfile` are missing before Python 3.11.4 and this package takes 3.11."""
    with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as archive:
        for member in archive:
            parts = (*Path(member.name).parts, *Path(member.linkname).parts)
            if not (member.isreg() or member.issym() or member.isdir()) or any(
                part.startswith("/") or part == ".."
                for part in parts  # `//` stays a part of its own
            ):
                raise tarfile.TarError("member")
            place = folder / member.name
            place.parent.mkdir(parents=True, exist_ok=True)
            content = archive.extractfile(member) if member.isreg() else None
            if member.issym():
                place.symlink_to(member.linkname)
            elif content is not None:
                place.write_bytes(content.read())
                place.chmod(0o755 if member.mode & 0o100 else 0o644)
                os.utime(place, (member.mtime, member.mtime))  # the compiled files beside it name this time


def install_python(device: Device) -> bool:
    """The service's own Python as root from its pinned build, refused unless its SHA-256 is the pin's
    (`update_python_digest`), there in one step and writable by root alone: the archive's owners and its modes for
    others are not taken over. Only below a directory nobody else can write (`update_python`). It is proven beside the
    one of the same build that is there, if any; that one is replaced only once the service is stopped, and comes back
    when the replacement fails. Whether it stopped the service."""
    base, target = device.system.update_base, python_folder(device)
    if not device.system.foreign_path(str(base), Path(device.env["AGENT_RUNNER_HOME"]), device.system.admin()):
        device.system.out("release.host update_python_output not_trusted")
        raise Red("update_python", EXIT_IMAGES)
    url, digest = device.system.update_python
    try:
        tarball = device.system.fetch(url, MAX_TARBALL)
    except Red:
        raise Red("update_python_download", EXIT_IMAGES) from None
    if hashlib.sha256(tarball).hexdigest() != digest:
        raise Red("update_python_digest", EXIT_IMAGES)
    try:
        base.mkdir(mode=0o755, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base, prefix=".python.") as folder:
            unpack(tarball, Path(folder))
            fresh = Path(folder) / "python"
            for place, _folders, _files in os.walk(fresh):
                os.chmod(place, 0o755)
            prove_python(device, str(fresh / "bin/python3"))
            former, stopped = Path(folder) / "former", os.path.lexists(target)
            if stopped:
                unload_service(device)
                target.rename(former)
            try:
                fresh.rename(target)
            except OSError:
                if os.path.lexists(former):
                    former.rename(target)
                raise
    except (OSError, EOFError, tarfile.TarError, zlib.error):
        raise Red("update_install", EXIT_IMAGES) from None
    return stopped


def ready_python(device: Device) -> bool:
    """The service's Python, installed first by a release command when it is not there, does not work or the service
    cannot trust its own files (`update_damaged`); red `update_python` when it still does not work. Whether that stopped
    the service (`install_python`)."""
    stopped = False
    if not device.exact and (update_damaged(device) or python_fault(device, service_python(device)) is not None):
        stopped = install_python(device)
    prove_python(device, service_python(device))
    return stopped


def update_loaded(device: Device) -> bool | None:
    """Whether launchd has the update service loaded; None when its answer says neither (no answer in time, a fault of
    `launchctl`): only launchd's own "not found" is a service that is not loaded."""
    asked = device.system.probe(["launchctl", "print", f"system/{UPDATE_LABEL}"], PROBE_S)
    if asked.returncode == 0:
        return True
    absent = asked.returncode == NOT_LOADED or "Could not find service" in asked.stdout + asked.stderr
    return False if absent else None


def unload_service(device: Device) -> None:
    """Stop the update service before anything of it changes, so a loaded one always is the one its LaunchDaemon on the
    disk names, also after a run that ended half-way. launchd answers before the service is gone: unless
    launchd says within `STOP_S` that it is not loaded, red `update_bootout`, with its files and its Python as they
    were, and the next run tries again."""
    # one not loaded yet is no failure
    device.system.probe(["launchctl", "bootout", f"system/{UPDATE_LABEL}"], STEP_S)
    until = device.system.clock() + STOP_S
    while update_loaded(device) is not False:
        if device.system.clock() >= until:
            raise Red("update_bootout", EXIT_IMAGES)
        device.system.sleep(1)


def drop_pythons(device: Device) -> None:
    """Remove the Pythons of earlier releases and what a run that was killed left, once the service is loaded with its
    current one. One that cannot be removed is tried again by the next run that installs the service."""
    base = device.system.update_base
    for left in (*base.glob("python-*"), *base.glob(".python.*")):
        if left != python_folder(device):
            shutil.rmtree(left, ignore_errors=True)


def update_plist(device: Device) -> bytes:
    """The LaunchDaemon of the update service: root, once a minute, with its own Python (`service_python`) and the
    environment `runner_update.py` needs (`PATH`, and `SUDO_USER` for Claude Code on the host, `System.admin`)."""
    env = {"PATH": update_path(device)}
    admin = device.system.admin()
    if admin and ACCOUNT.fullmatch(admin):
        env["SUDO_USER"] = admin
    return plistlib.dumps(
        {
            "Label": UPDATE_LABEL,
            "ProgramArguments": [service_python(device), "-I", str(device.system.update_base / "self_update.py")],
            "EnvironmentVariables": env,
            "StartInterval": UPDATE_EVERY_S,
            "RunAtLoad": True,
            "StandardErrorPath": UPDATE_LOG,
        }
    )


def same(path: Path, content: bytes) -> bool:
    """Whether the file holds exactly `content` and only root can change it (`read_trusted`); a missing or unreadable
    one does not."""
    try:
        return read_trusted(path) == content
    except OSError:
        return False


def update_damaged(device: Device) -> bool:
    """Whether the service says that it cannot trust or read its own files (`UPDATE_NOT_READY`): the next release
    command writes all of them anew. A run the service started itself says nothing of it: the service then works, and
    took the mark away when it had read them. A mark that cannot be read counts (never `Path.exists`, `present`)."""
    try:
        return not device.exact and present(device.system.update_base / UPDATE_NOT_READY, "update_install")
    except Red:
        return True


def update_wanted(device: Device, sha: str) -> bool:
    """Whether `update_service` has something to do. The release command compares the script in the device's clone,
    which the runner account owns: a false answer there only leaves the installed script as it is, and what is
    installed never comes from it. A device that updates itself compares it in root's own clone (`release_git`), and
    one it cannot read there counts: `update_service` reports it."""
    if device.systemd:
        return False
    try:
        config = update_config(device)
    except Red:
        return True  # `host` reports it
    if config is None:
        return False
    base = device.system.update_base
    shown = release_git(device, "show", f"{sha}:{UPDATE_SCRIPT}")
    known = shown.returncode == 0
    script = not same(base / "self_update.py", shown.stdout.encode("utf-8")) if known else device.exact
    return (
        script
        or update_damaged(device)
        or not same(base / "config.json", config)
        or not same(device.system.update_plist, update_plist(device))
        or python_fault(device, service_python(device)) is not None
        or update_loaded(device) is not True
    )


def replace_file(path: Path, content: bytes, mode: int) -> None:
    """A root-owned file in one step, whole also after a power failure: the update service never repairs its own."""
    fresh = path.with_name(f".{path.name}.new")
    fresh.unlink(missing_ok=True)
    with fresh.open("wb") as opened:
        opened.write(content)
        opened.flush()
        os.fsync(opened.fileno())
    fresh.chmod(mode)
    os.replace(fresh, path)


def blob_id(content: bytes) -> str:
    """The checksum by which a Git commit names a file of this content."""
    return hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()


def update_floor(device: Device, sha: str) -> None:
    """Note the release this command starts to install where the runner account cannot change it: the update service
    takes no release that does not hold it, whatever becomes of this one (ADR-1821 section 14). A device without the
    service gets it with the service. A device that updates itself first compares the note once more: a release command
    may have started another release after the service's checks (`Device.floor`) and before this run took the lock. A
    newer one is refused as such; after an older one, a person's way back, the update ends as `busy`: it met another
    release run."""
    base = device.system.update_base
    if device.systemd or not present(base / "config.json", "update_floor"):
        return
    try:
        noted = (base / UPDATE_FLOOR).read_text(encoding="ascii") if device.exact else sha
    except FileNotFoundError:
        noted = sha
    except (OSError, ValueError):
        raise Red("update_floor") from None
    if noted != sha:
        ask = ("merge-base", "--is-ancestor", noted, sha)
        found = own_git(device, *ask, tries=1).returncode
        if found not in (0, 1):  # Git did not answer: that says nothing of the two releases
            found = own_git(device, *ask).returncode
        if found != 0:
            raise Red("older_than_installed" if found == 1 else "update_floor")
        if device.floor not in (None, noted):
            raise Red("busy")
    try:
        replace_file(base / UPDATE_FLOOR, sha.encode("ascii"), 0o644)
    except OSError:
        raise Red("update_floor") from None


def update_service(device: Device, sha: str) -> str:
    """The update service of a Mac at the release (ADR-1821 section 14): `not_configured` until a release command names
    the approval keys (`RELEASE_APPROVERS`), `current` when nothing differs, else its script - downloaded as root at
    exactly this commit and refused unless its checksum is the one the commit names (`update_checksum`) -, its
    configuration and its LaunchDaemon are written and the service is loaded. A release command first gives the service
    its own Python when it lacks the release's or that one does not work (`ready_python`). A loaded service is stopped
    first (`unload_service`) and loaded again only when the release command names the keys or changes the LaunchDaemon:
    a run the service started would end itself. Its new script counts from its next run on, a LaunchDaemon such a run
    changed from the next start of the Mac. Red is exit 4."""
    if device.systemd:
        return "not_configured"
    config = update_config(device)
    if config is None:
        return "not_configured"
    if not update_wanted(device, sha):
        return "current"
    home, admin = Path(device.env["AGENT_RUNNER_HOME"]), device.system.admin()
    if not device.system.foreign_path(update_path(device), home, admin):
        raise Red("update_path", EXIT_IMAGES)
    try:
        script = device.system.fetch(UPDATE_URL.format(sha=sha), MAX_SCRIPT)
    except Red:
        raise Red("update_download", EXIT_IMAGES) from None
    named = release_git(device, "rev-parse", f"{sha}:{UPDATE_SCRIPT}")
    if named.returncode != 0 or named.stdout.strip() != blob_id(script):
        raise Red("update_checksum", EXIT_IMAGES)
    stopped = ready_python(device)
    base, plist = device.system.update_base, device.system.update_plist
    if not (device.exact or stopped) and (device.conf.approvers or not same(plist, update_plist(device))):
        unload_service(device)
    try:
        base.mkdir(mode=0o755, parents=True, exist_ok=True)
        replace_file(base / "self_update.py", script, 0o644)
        replace_file(base / UPDATE_FLOOR, sha.encode("ascii"), 0o644)
        replace_file(base / "config.json", config, 0o644)
        replace_file(plist, update_plist(device), 0o644)
        if update_damaged(device):  # its last result may be the damaged file; the note above holds what it said
            (base / UPDATE_RESULT).unlink(missing_ok=True)
            (base / UPDATE_NOT_READY).unlink(missing_ok=True)
    except OSError:
        raise Red("update_install", EXIT_IMAGES) from None
    if update_loaded(device) is not True:
        device.must(["launchctl", "bootstrap", "system", str(plist)], "update_bootstrap", EXIT_IMAGES)
    if not device.exact:
        drop_pythons(device)
    return "installed"


def claude_pin(device: Device, sha: str) -> str:
    """`claude_code` of `images/versions.json` of the release commit (the golden's pin), read from a clone
    (`release_git`): a device whose runner and images the release keeps has no release directory of it."""
    pin = image_pins(device, sha).get("claude_code")
    if not isinstance(pin, str) or not VERSION.fullmatch(pin):
        raise Red("claude_pin_unreadable", EXIT_IMAGES)
    return pin


def image_pins(device: Device, sha: str) -> dict[str, object]:
    """`images/versions.json` of the release commit (`release_git`); empty when it cannot be read."""
    done = release_git(device, "show", f"{sha}:images/versions.json")
    try:
        found = json.loads(done.stdout) if done.returncode == 0 else None
    except ValueError:
        found = None
    return found if isinstance(found, dict) else {}


def hub_claude_code(device: Device, sha: str, pin: str) -> None:
    """Claude Code on the hub host, which has no npm (2026-12-24: two releases ended red `claude_install`): the native
    package `images/versions.json` of the release pins, downloaded as root and refused unless its SHA-256 is the pin's
    (`claude_digest`). Its program is written beside `System.hub_claude` (root-owned 0755), must answer the pin's
    version as the runner account and only then replaces what is there, in one step: every red keeps the former
    program."""
    pins = image_pins(device, sha)
    url, digest = pins.get("claude_code_native_tarball_url"), pins.get("claude_code_native_tarball_sha256")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise Red("claude_pin_unreadable", EXIT_IMAGES)
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise Red("claude_pin_unreadable", EXIT_IMAGES)
    try:
        tarball = device.system.fetch(url, MAX_TARBALL)
    except Red:
        raise Red("claude_download", EXIT_IMAGES) from None
    if hashlib.sha256(tarball).hexdigest() != digest:
        raise Red("claude_digest", EXIT_IMAGES)
    try:
        content = program_binary(tarball, CLAUDE_MEMBER)
    except Red:
        raise Red("claude_archive", EXIT_IMAGES) from None
    target = device.system.hub_claude
    fresh = target.with_name(f".{target.name}.new")
    try:
        fresh.unlink(missing_ok=True)
        fresh.write_bytes(content)
        fresh.chmod(0o755)
        done = device.system.run(device.with_env([str(fresh), "--version"]))
        if done.returncode != 0 or done.stdout.split()[:1] != [pin]:
            device.system.out(f"release.host claude_install_output {plan_cause(done)}")
            raise Red("claude_install", EXIT_IMAGES)
        os.replace(fresh, target)
    except OSError as failed:
        device.system.out(f"release.host claude_install_output {type(failed).__name__} errno={failed.errno}")
        raise Red("claude_install", EXIT_IMAGES) from None
    finally:
        with contextlib.suppress(OSError):
            fresh.unlink(missing_ok=True)


def claude_code(device: Device, sha: str) -> str:
    """Claude Code on the host at the pin of the release (`claude_pin`): `absent` when the daemon's `PATH` finds no
    `claude` on a stripped device (no login browser, `Device.login_path`: rule E-62, a runner device is only hardware,
    and a device stripped per ADR-538 never gets one back), `current` when it already is that version, else (another
    version, one that is there and does not answer - a broken install -, or none on a device of the legacy path, which
    fails every subscription login without it) `npm install -g` as the administrator (`System.admin`) into the
    daemon's `PATH`, on the hub host the pinned native package without npm (`hub_claude_code`), checked afterwards. So
    the legacy path's login program is provisioned and follows the pin with every release, never by hand
    (runner-installation.md §1, KONZEPT E-50)."""
    found = host_claude(device)
    if found is None and not device.login_path:
        return "absent"
    pin = claude_pin(device, sha)
    if found == pin:
        return "current"
    if device.systemd:
        hub_claude_code(device, sha, pin)
    else:
        admin = device.system.admin()
        if not admin or admin == "root" or not ACCOUNT.fullmatch(admin):
            raise Red("claude_admin_unknown", EXIT_IMAGES)
        path = f"PATH={device.env.get('PATH', '')}"
        install = ["/usr/bin/env", path, "npm", "install", "-g", f"{CLAUDE_PACKAGE}@{pin}"]
        done = device.system.run(["sudo", "-u", admin, "-H", "--", *install])
        if done.returncode != 0:
            device.system.out(f"release.host claude_install_output {plan_cause(done)}")
            raise Red("claude_install", EXIT_IMAGES)
    after = host_claude(device)
    if after != pin:
        # installed, but the daemon's `PATH` finds another program first, or none: name which one, so the cause is in
        # the log
        where = device.system.run(device.with_env(["/bin/sh", "-c", "command -v claude"])).stdout.strip()
        device.system.out(f"release.host claude_found={where or 'none'} version={after or 'none'} wanted={pin}")
        raise Red("claude_install", EXIT_IMAGES)
    return f"installed_{pin}"


def host_claude(device: Device) -> str | None:
    """The version of the `claude` the daemon's `PATH` finds (as the runner account): `None` when it finds none, empty
    when one is there and does not answer with a version (a broken install is not an absent one)."""
    if device.system.run(device.with_env(["/bin/sh", "-c", "command -v claude"])).returncode != 0:
        return None
    done = device.system.run(device.with_env(["claude", "--version"]))
    words = done.stdout.split()
    return words[0] if done.returncode == 0 and words else ""


@dataclass(frozen=True)
class ProgramPin:
    """The release's pinned build of the second agent program for this device (`program_pin`)."""

    version: str
    url: str
    sha256: str
    member: str

    def binary(self, tools: Path) -> Path:
        """Where the build goes: a directory named by its digest (`install/hosttools.py` `_install`)."""
        return tools / f"{PROGRAM}-{self.sha256[:12]}" / PROGRAM


def program_build(device: Device) -> str | None:
    """`<system>-<arch>` of the device (`darwin-arm64`; `install/hosttools.py` `device_build`); None for an
    architecture no release is built for."""
    arch = ARCHITECTURES.get(device.system.machine().lower())
    return None if arch is None else f"{device.system.system_name().lower()}-{arch}"


def program_member(url: str) -> str | None:
    """The one member of a release tarball: its file name without `.tar.gz`; None for another URL."""
    name = posixpath.basename(urlsplit(url).path)
    member = name[: -len(PROGRAM_SUFFIX)] if name.endswith(PROGRAM_SUFFIX) else ""
    return member if PROGRAM_MEMBER.fullmatch(member) else None


def program_pin(device: Device, sha: str) -> ProgramPin:
    """The second agent program's build for this device in `PROGRAM_LOCK` of the release commit, read from a clone
    like `claude_pin`. Red (exit 4): `program_architecture` for an architecture no release is built
    for, `program_not_pinned` when the release has no build for it, `program_pin_unreadable` for a malformed lock."""
    build = program_build(device)
    if build is None:
        raise Red("program_architecture", EXIT_IMAGES)
    done = release_git(device, "show", f"{sha}:{PROGRAM_LOCK}")
    try:
        program = json.loads(done.stdout)[PROGRAM] if done.returncode == 0 else None
    except (ValueError, KeyError, TypeError):
        program = None
    if not isinstance(program, dict):
        raise Red("program_pin_unreadable", EXIT_IMAGES)
    item, version = program.get(build), program.get("version")
    if item is None:
        raise Red("program_not_pinned", EXIT_IMAGES)
    url = item.get("url") if isinstance(item, dict) else None
    digest = item.get("sha256") if isinstance(item, dict) else None
    member = program_member(url) if isinstance(url, str) and url.startswith("https://") else None
    if not isinstance(version, str) or not VERSION.fullmatch(version) or member is None:
        raise Red("program_pin_unreadable", EXIT_IMAGES)
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise Red("program_pin_unreadable", EXIT_IMAGES)
    assert isinstance(url, str)
    return ProgramPin(version, url, digest, member)


def host_program(device: Device, pin: ProgramPin) -> bool:
    """Whether `<HOST_TOOLS>/bin/codex` points at the pin's build (`ProgramPin.binary`), a regular file, and it answers
    `--version` as the runner account with the pin's version (a broken install is not a current one)."""
    tools = device.system.host_tools
    binary = pin.binary(tools)
    try:
        if os.readlink(tools / "bin" / PROGRAM) != str(binary) or not stat.S_ISREG(binary.lstat().st_mode):
            return False
    except OSError:
        return False
    done = device.system.run(device.with_env([str(tools / "bin" / PROGRAM), "--version"]))
    return done.returncode == 0 and pin.version in done.stdout.split()


def program_found(device: Device) -> bool:
    """Whether the host has the second program's login command at all: `<HOST_TOOLS>/bin/codex` exists, also as a
    broken link or another file (a broken install is not an absent one; a path that cannot be examined counts as
    there, never as absent)."""
    try:
        (device.system.host_tools / "bin" / PROGRAM).lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def program_wanted(device: Device, sha: str) -> bool:
    """Whether `program_login` has something to do (an unreadable or missing pin counts: `host` reports it); a stripped
    host without the program needs none, as for Claude Code (`claude_code`), and an update the device orders itself
    leaves it (`program_login`)."""
    if device.exact or (not device.login_path and not program_found(device)):
        return False
    try:
        pin = hub_host_pin(device, sha)
        return pin is not None and not host_program(device, pin)
    except Red:
        return True


def hub_host_pin(device: Device, sha: str) -> ProgramPin | None:
    """`program_pin`, except on the hub host while the release pins no build of the second program for its system
    (`program_not_pinned`): None there, so `program_login` reports `not_pinned` instead of a red host part - the runner
    then announces no `login.program` on that host, and the hub sends that login to no device of it."""
    try:
        return program_pin(device, sha)
    except Red as red:
        if device.systemd and red.reason == "program_not_pinned":
            return None
        raise


def program_binary(tarball: bytes, member: str) -> bytes:
    """The bytes of `member` in a gzip tarball, a regular file; red `program_archive` (exit 4) otherwise."""
    try:
        with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as archive:
            found = archive.getmember(member)
            handle = archive.extractfile(found) if found.isreg() else None
            if handle is None:
                raise Red("program_archive", EXIT_IMAGES)
            return handle.read()
    except (KeyError, tarfile.TarError, OSError, EOFError, zlib.error):
        raise Red("program_archive", EXIT_IMAGES) from None


def install_program(tools: Path, pin: ProgramPin, content: bytes) -> None:
    """`content` as the pin's binary (root-owned 0755: this script runs as root), `bin/codex` pointed at it
    atomically, older builds removed (`install/hosttools.py` `_install`). Red `program_install` (exit 4)."""
    binary = pin.binary(tools)
    link = tools / "bin" / PROGRAM
    try:
        binary.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        temporary = binary.with_name(f".{PROGRAM}.tmp")
        temporary.write_bytes(content)
        temporary.chmod(0o755)
        os.replace(temporary, binary)
        link.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        fresh = link.with_name(f".{PROGRAM}.link")
        fresh.unlink(missing_ok=True)
        fresh.symlink_to(binary)
        os.replace(fresh, link)
        for old in tools.iterdir():
            if old.name.startswith(f"{PROGRAM}-") and old != binary.parent:
                shutil.rmtree(old)
    except OSError:
        raise Red("program_install", EXIT_IMAGES) from None


def program_login(device: Device, sha: str) -> str:
    """The second agent program's login program on the host at the release's pin for the device's build
    (`program_pin`), on the devices where the first program's login program is provisioned (decision A of the
    ADR-1027 amendment: the login takes the first program's paths only, `claude_code`): `absent` when a stripped device
    (no login browser, `Device.login_path`: rule E-62, a device stripped per ADR-538 never gets a login part back) has
    none (`program_found`), `current` when the host has it (`host_program`), else downloaded, its SHA-256 checked
    against the pin (`program_digest` otherwise: nothing is installed), the member extracted and installed
    (`install_program`), checked afterwards. `left` with `--exact` when the host has another one: a device that updates
    itself gets nothing but its own release from GitHub (KONZEPT E-93 point 11). So the login program follows
    the pin with every run of the release command, never by hand (KONZEPT E-50), as the package installs it
    (`install/hosttools.py` `ensure_program`)."""
    if not device.login_path and not program_found(device):
        return "absent"
    pin = hub_host_pin(device, sha)
    if pin is None:
        return "not_pinned"
    if host_program(device, pin):
        return "current"
    if device.exact:
        return "left"
    tarball = device.system.fetch(pin.url, MAX_TARBALL)
    if hashlib.sha256(tarball).hexdigest() != pin.sha256:
        raise Red("program_digest", EXIT_IMAGES)
    install_program(device.system.host_tools, pin, program_binary(tarball, pin.member))
    if not host_program(device, pin):
        raise Red("program_install", EXIT_IMAGES)
    return f"installed_{pin.version}"


def recorded(device: Device, name: str) -> str:
    """A commit recorded below the base (`record`); empty when there is none or it cannot be read."""
    try:
        text = (device.base / name).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return text if SHA.fullmatch(text) else ""


def record(device: Device, name: str, sha: str) -> None:
    """Note `sha` below the base (as the runner account, written beside and renamed)."""
    script = "import os,sys; open(sys.argv[1],'w').write(sys.argv[2]); os.replace(sys.argv[1],sys.argv[3])"
    argv = [device.python, "-c", script, str(device.base / f".{name}.new"), sha, str(device.base / name)]
    device.must(device.as_user(argv), f"{name.strip('.')}_record", EXIT_IMAGES)


def cleanup(device: Device, keep: Sequence[str]) -> None:
    started = device.system.clock()
    removed = 0
    releases = device.base / "releases"
    for path in sorted(releases.iterdir()) if present(releases, "releases_unreadable") else []:
        if path.name in keep:
            continue
        git = ["git", "-C", str(device.repo), "worktree", "remove", "--force", str(path)]
        device.system.run(device.as_user(git))
        device.system.run(device.as_user(["/bin/rm", "-rf", str(path)]))
        removed += 1
    device.system.run(device.as_user(["git", "-C", str(device.repo), "worktree", "prune"]))
    device.say("cleanup", started, removed=removed)


PHASES = ("adopt", "plan", "preflight", "prepare", "switch", "images", "cleanup", "all")


def parse(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="runner_update.py")
    parser.add_argument("phase", choices=PHASES)
    parser.add_argument("--commit", required=True)
    parser.add_argument(
        "--exact", action="store_true", help="switch the runner also when the release changes nothing it loads"
    )
    parser.add_argument(
        "--began",
        type=float,
        default=float("inf"),
        help="when the update service began this update, in seconds since the device started (default: now)",
    )
    parser.add_argument("--floor", help="the release the update service found noted when it checked its order")
    parser.add_argument("--previous", help="a release cleanup keeps as well (default: the link `previous`)")
    parser.add_argument(
        "--set", action="append", default=[], metavar="KEY=VALUE", help="a setting of the release command (`load_conf`)"
    )
    parser.add_argument("--plist", default=PLIST)
    parser.add_argument("--unit", default=UNIT, help="the systemd unit of the central executor on the hub host (Linux)")
    args = parser.parse_args(argv)
    for value in (args.commit, args.previous, args.floor):
        if value is not None and not SHA.fullmatch(value):
            parser.error("a commit is 40 lower-case hex digits")
    return args


def after_switch(phase: str, loaded: Sequence[Device], sha: str) -> bool:
    """`images` or `cleanup` run on their own on a device whose `current` already is the release: its runner runs, so
    a red there does not mean that nothing changed (exit 4, not 1). Unknown (no device, `current` unreadable): False."""
    if phase not in ("images", "cleanup") or not loaded:
        return False
    try:
        return active(loaded[0]) == sha
    except Red:
        return False


def left_stopped(loaded: Sequence[Device]) -> bool:
    """This run stopped the runner, also outside a switch (`restart`), and has not started it since."""
    return any("stopped" in device.facts for device in loaded)


def main(argv: Sequence[str], system: System | None = None) -> int:
    system = system or System()
    try:
        args = parse(argv)
    except SystemExit:
        return EXIT_USAGE
    started = system.clock()
    switching = switched = False
    loaded_device: list[Device] = []
    try:
        conf = load_conf(args.set)
        system.lock()
        adopting = args.phase in ("adopt", "all")
        systemd = system.system_name() == LINUX  # the central executor on the hub host (module docstring)
        definition = Path(args.unit if systemd else args.plist)
        device = load_device(system, conf, definition, adopting=adopting, systemd=systemd)
        device.exact, device.floor, device.began = args.exact, args.floor, min(started, args.began)
        loaded_device.append(device)
        sha = args.commit
        if adopting:
            adopt(device)
        if args.phase in ("plan", "all"):
            plan(device, sha, say=True)
        if args.phase == "preflight" or (args.phase == "all" and plan(device, sha).needed):
            preflight(device)
        elif args.phase == "all":  # nothing to deliver to this device: it is not checked either (runbook §1)
            device.say("preflight", system.clock(), state="not_needed")
        if args.phase in ("prepare", "all"):
            prepare(device, sha)
        previous = args.previous or recorded_previous(device)
        if args.phase in ("switch", "all"):
            switching, before = True, active(device)
            switch(device, sha)
            # a switch only when `current` moved to the release in this run (not `unchanged`, not already current)
            switching, switched = False, before != sha and active(device) == sha
            proof_of_switch(device, sha, args.phase)
        # (a switch that ended green in this run is finished even when its record could not be removed: exit 4 rules)
        if args.phase in ("images", "cleanup", "all") and not switched and switch_pending(device):
            # `current` may name a release nobody checked and `previous` not yet the way back: neither build into its
            # store nor remove the release the unfinished switch came from
            raise Red("switch_unfinished", EXIT_BROKEN)
        if args.phase in ("images", "all"):
            images_and_host(device, sha, planned=args.phase == "all")
        if args.phase in ("cleanup", "all"):
            kept = (recorded_previous(device), device.facts.get("previous", previous), args.previous)
            cleanup(device, [name for name in (sha, active(device), *kept) if name])
    except Red as red:
        # after a green switch the new release runs - in `all`, or before `images`/`cleanup` run on their own: never
        # exit 1, which says nothing changed
        after = switched or after_switch(args.phase, loaded_device, args.commit)
        code = EXIT_IMAGES if after and red.code == EXIT_RED else red.code
        system.out(f"release.red phase={args.phase} reason={red.reason} exit={code}")
        return code
    except Exception as exc:  # a fault of the script or the device: during a switch the state is not known
        after = switched or after_switch(args.phase, loaded_device, args.commit)
        code = EXIT_BROKEN if switching or left_stopped(loaded_device) else EXIT_IMAGES if after else EXIT_RED
        system.out(f"release.red phase={args.phase} reason=unexpected_{type(exc).__name__} exit={code}")
        return code
    system.out(f"release.green phase={args.phase} seconds={int(system.clock() - started)}")
    return EXIT_OK


if __name__ == "__main__":
    detach()
    sys.exit(main(sys.argv[1:]))
