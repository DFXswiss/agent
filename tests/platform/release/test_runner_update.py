"""`scripts/release/runner_update.py`: the update of one platform runner device (runbooks/platform-release.md).

The device is a fake (`FakeDevice`) that keeps the state the script changes: the release directories and `current` in
a temporary directory, the LaunchDaemon (loaded, running, which release it started), the runner store, and the
answers of `agent-runner` per release. Every command the script runs goes through it; nothing runs on the machine.

| Case | Expected |
|---|---|
| `all` on a device that runs the previous release | prepare, drain, store clone, switch, hub connection, images; 0 |
| a release before the drain command | `drain=unsupported`, the switch goes on |
| a switch to a release without the drain command after a drain | the line names the drain, no `resume` |
| busy operations at the end of the wait | named, the switch goes on |
| the drain ends only once the new release is healthy, or after the way back | `operations resume` then |
| drain, daemon stop, cluster stop or store clone fails | old release runs on (started again), drain ended, exit 1 |
| the daemon does not stop, or cannot be started again | exit 3 |
| new link fails (the new daemon never ran) | way back: cluster stopped, the clone as the store, old `current`; 2 |
| new start or hub connection fails | way back on the store the new daemon left (clone kept), old `current`; 2 |
| the same, the release with a runner store migration | no way back: `way_back_migrated`, the new release stays; 3 |
| way back fails, stays unhealthy or reads no hub connection | exit 3 |
| image build fails | exit 4, the new runner keeps running |
| inputs of the images unchanged / built already | no build |
| configuration, plist, `current`, doctor, disk, hub connection wrong | red before anything changed, exit 1 |
| another run holds the device's lock | `busy`, nothing changed, exit 1 |
| switch to the commit already `current` | green only with a running, connected daemon (drain ended), else exit 3 |
| prepare of the running commit without its marker | `current_not_prepared`, nothing removed |
| an unexpected fault | exit 3 during a switch, 4 after a green switch of `all`, else 1 |
| a switch that neither ended green nor went back | recorded; every later switch exit 3 `switch_unfinished` |
| images before the switch | `not_switched`, nothing built |
| a plan without a decision | `release.plan.output <cause>`, then `plan_failed`; 1 |
| the caller's working directory | every command runs in `/` |
| the update service of a Mac | installed once a release command names the approval keys, kept current without them |
| the runner's Python is uv's in the runner's home, or Homebrew's | the service runs with its own, pinned and root's |
| the runner account can write where that Python lies | `update_python`; root neither puts nor starts it there |
| the release changes the number of work VM slots | installed before the new runner starts, or it starts again |
| a work VM runs in a slot an installation would take away | nothing changed, exit 1, `workvm_slots_busy` |
| fewer slots than installed and a work VM in any slot | the same: a failed installation would end it |
| a work VM starts right before the stop, or the slots are unknown after a failure | no runner starts; 3 |
| the same, and the update service or another release command looks at the runner later | none starts it |
| the same, and launchd never confirms the stop | no runner starts; without a work VM the old one; 3 |
| a command that cannot start, or prints no text | fails like any other; the runner starts again |
| no time is left for the health check of the new runner | it never starts, the way back, `switch_out_of_time` |
| the runner cannot prove its boundary or start a work VM | exit 4, `workvm_proof_<cause>`, owed until proven |
| usage | exit 64 |
"""

from __future__ import annotations

import ast
import dataclasses
import errno
import gzip
import hashlib
import importlib.util
import io
import json
import os
import plistlib
import re
import runpy
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from agent_runner import config
from agent_runner.install import hosttools
from agent_runner.install.layout import Layout

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "release" / "runner_update.py"
OLD = "a" * 40
NEW = "b" * 40
OTHER = "c" * 40


def load(script: Path, known_as: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(known_as, script)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[known_as] = module
    spec.loader.exec_module(module)
    return module


ru = load(SCRIPT, "runner_update")
su = load(SCRIPT.with_name("self_update.py"), "self_update_beside_runner_update")


def document(ok: bool, *items: dict[str, Any]) -> str:
    return json.dumps({"ok": ok, "facts": list(items)}) + "\n"


WORK_TAG = "0123456789ab"
WORK_IMAGE = f"agent-wimg-20261221-{WORK_TAG}"


def work_image_source(state: str, ready: str = WORK_IMAGE, tag: str = WORK_TAG) -> dict[str, Any]:
    """The fact `workvm.image.source` of `agent-runner workvm image list` (`agent_runner/workvm/cli.py`)."""
    shown = "-" if state == "missing" else ready
    return {"fact": "runner.workvm.image.source", "tag": tag, "ready": shown, "state": state, "enabled": True}


PROGRAM_VERSION = "0.166.0"
PROGRAM_URLS = {
    "darwin-arm64": "https://releases.example/rust-v0.166.0/codex-aarch64-apple-darwin.tar.gz",
    "darwin-x86-64": "https://releases.example/rust-v0.166.0/codex-x86_64-apple-darwin.tar.gz",
}
"""The pinned builds of the second agent program in the fake release's `scripts/macos-package/lock.json`."""


def tarball(members: Sequence[tuple[str, bytes | None]]) -> bytes:
    """A gzip tarball, the same bytes every time (its digest is a pin); a member without content is a symbolic
    link."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, content in members:
            info = tarfile.TarInfo(name)
            if content is None:
                info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
                archive.addfile(info)
            else:
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
    return gzip.compress(buffer.getvalue(), mtime=0)


PYTHON_URL = "https://releases.example/cpython-3.12-aarch64-apple-darwin-install_only.tar.gz"


def python_build(version: str) -> bytes:
    """A small archive in the form of the real build: no entry for a directory, `python3` a link beside its program,
    files the group may write, and an owner of its own."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, text in (("bin/python3.12", f"Python {version}\n"), ("lib/python3.12/os.py", "")):
            info = tarfile.TarInfo(f"python/{name}")
            info.size, info.mode, info.uid, info.gid = len(text), 0o775, 501, 20
            archive.addfile(info, io.BytesIO(text.encode()))
        link = tarfile.TarInfo("python/bin/python3")
        link.type, link.linkname = tarfile.SYMTYPE, "python3.12"
        archive.addfile(link)
    return gzip.compress(buffer.getvalue(), mtime=0)


def program_content(build: str, version: str = PROGRAM_VERSION) -> bytes:
    """The fake binary of a build: what its `--version` prints (`FakeDevice.host_program`)."""
    return f"codex-cli {version} {build}\n".encode()


def program_pin(build: str) -> Any:
    url = PROGRAM_URLS[build]
    data = tarball([(ru.program_member(url), program_content(build))])
    return ru.ProgramPin(PROGRAM_VERSION, url, hashlib.sha256(data).hexdigest(), ru.program_member(url))


def git_checksum(text: str) -> str:
    """What Git itself names a file of this text (`git hash-object`)."""
    argv = ["git", "hash-object", "--stdin", "--no-filters"]
    return subprocess.run(argv, input=text, capture_output=True, text=True, check=True).stdout.strip()


class FakeDevice:
    """The device as the script sees it (module docstring)."""

    def __init__(self, base: Path, home: Path) -> None:  # noqa: PLR0915 - one attribute per behaviour of the fake
        self.base = base
        self.plist = base / "plist"
        """The installed LaunchDaemon (`bootstrap` loads it)."""
        self.home = home
        (home / ru.BROWSERS).mkdir(parents=True, exist_ok=True)  # the login browser of a device not stripped yet
        self.calls: list[list[str]] = []
        self.lines: list[str] = []
        self.now = 1000.0
        self.loaded = True
        self.stuck = False
        """`bootout` does not stop the daemon."""
        self.connects = 0
        self.started: str | None = None
        """The release the running daemon started from."""
        self.healthy = {OLD: True, NEW: True, OTHER: True}
        self.drain_state = "drained"
        self.resumed: list[str] = []
        self.resume_rc = 0
        self.drain_takes = 0.0
        self.reconnect_on_drain = False
        self.drain_refused = False
        self.doctor_refused = False
        self.bootouts: list[float] = []
        """The clock time of every `launchctl bootout`."""
        self.image_rc = {"image": 0, "workvm": 0}
        self.image_output: dict[str, tuple[str, str]] = {}
        """An image command (`image`, `workvm`) -> the stdout and stderr it prints."""
        self.image_side: dict[str, Callable[[], None]] = {}
        """An image command (`image`, `workvm`) -> what else happens on the device while it builds."""
        self.work_images: list[dict[str, Any]] = [work_image_source("missing")]
        """The facts `workvm image list --json` prints (`work_image_source`), with its return code `work_images_rc`."""
        self.work_images_rc = 0
        self.work_images_text: str | None = None
        """What `workvm image list --json` prints instead of the document of `work_images` (None: the document)."""
        self.work_image_lists: list[list[str]] = []
        """Every `workvm image list` command."""
        self.mounts: set[Path] = set()
        """The paths where a file system is mounted (`System.mounted`)."""
        self.diff_rc = 1
        self.fail: dict[str, int] = {}
        """A command word (`fetch`, `cp`, `mv`, `bootstrap`, …) -> the return code it gives once."""
        self.status_ok = True
        self.doctor: list[dict[str, Any]] = [{"fact": "runner.doctor.check", "name": "os", "result": "ok"}]
        self.free = 50.0
        self.status_text: str | None = None
        self.drain_text: str | None = None
        self.pg_stops = 0
        self.pg_fail_from = 0
        """From this `pg_ctl stop` call on (1-based; 0: never) the cluster does not stop."""
        self.busy = False
        """Another run holds the device's release lock."""
        self.changes = {
            "runner": True,
            "runner_migrations": False,
            "golden": True,
            "workvm": True,
            "workvm_host": True,
        }
        """What `components.py` of the release decides (`plan`)."""
        self.plan_text: str | None = None
        self.plan_rc = 1
        self.plan_stderr = ""
        """What `components.py` writes to stderr along with `plan_text`."""
        self.plans: list[list[str]] = []
        """The arguments of every `components.py` run."""
        self.known = {OLD}
        """The commits the device's bare clone has (`fetch` adds one)."""
        self.fetch_delivers = True
        self.connect_on_bootout: str | None = None
        """The daemon of this release reaches the hub while it is being stopped."""
        self.timeouts: list[float] = []
        """The timeout of every health probe."""
        self.status_release: str | None = None
        """`status_text` answers only for this release (None: every release)."""
        self.break_status_on_bootout: str | None = None
        """Once the daemon of this release is stopped, no release's `status` reads the store."""
        self.probe_takes = 0.0
        """The clock time every health probe takes."""
        self.source = ""
        """`agent_runner/__init__.py` of the installation a legacy plist starts (`adopt`)."""
        self.source_sha = OLD
        self.source_dirty = ""
        self.hang: str | None = None
        """The `status` of this release does not end: a call without a timeout would hang, a probe ends with 124."""
        self.pin = "2.1.0"
        """`claude_code` of `images/versions.json` of every commit (`git show`) and release tree the fake makes."""
        self.pin_text: str | None = None
        """What `git show <sha>:images/versions.json` prints instead (None: the pin; "": the file is missing)."""
        self.claude: str | None = "2.1.0"
        """The version of Claude Code on the host (None: not installed)."""
        self.npm_rc = 0
        self.npm_installs = True
        """A green `npm install -g` installs the version it names."""
        self.admin: str | None = "admin"
        self.installs: list[list[str]] = []
        """Every `workvm install` (as root)."""
        self.sources: list[list[str]] = []
        """Every checkout of the update service's own clone (as root)."""
        self.source_tries: list[int] = []
        """The return codes of the next checkouts, before `fail` counts."""
        self.asked: list[str] = []
        """What root asked the update service's own clone about files of the release."""
        self.clone_lies = False
        """The runner account changed its clone: it names another version, script and checksum."""
        self.workvm_rc = 0
        self.workvm_rcs: list[int] = []
        """The return codes of the next installations, before `workvm_rc` counts."""
        self.breaks = False
        """A failed `workvm install` of the release command wrote the wrapper, and the boundary is still the old one."""
        self.workvm_stderr = ""
        self.checks: list[str] = []
        """What `current` named at every check of the slots (`workvm_check`); `-running`: the runner runs on."""
        self.check_from = 0
        """The first check (1-based) that answers `check_rc`; those before it are green."""
        self.check_rc = 0
        self.check_stderr = ""
        self.pip_takes = 0.0
        """The clock time the packages of a new release take."""
        self.accounts = {"HOME": "/var/runner-home", "USER": "runner", "LOGNAME": "runner", "SHELL": "/bin/zsh"}
        """What launchd sets for the runner account (`System.account`)."""
        self.looked_up: list[str] = []
        self.doctor_env: list[str] = []
        """The environment of the last `doctor` (its `KEY=VALUE` words after `env -i`)."""
        self.tools = base.parent / "host"
        """`HOST_TOOLS` of the device (`System.host_tools`)."""
        self.machine = "arm64"
        self.tarballs = {
            url: tarball([(ru.program_member(url), program_content(build))]) for build, url in PROGRAM_URLS.items()
        }
        """What a download of each pinned URL delivers."""
        self.program_lock: dict[str, Any] = {
            "codex": {
                "version": PROGRAM_VERSION,
                **{
                    build: {"url": url, "sha256": hashlib.sha256(self.tarballs[url]).hexdigest()}
                    for build, url in PROGRAM_URLS.items()
                },
            }
        }
        """`scripts/macos-package/lock.json` of every commit (`git show`)."""
        self.lock_text: str | None = None
        """What `git show <sha>:scripts/macos-package/lock.json` prints instead (None: `lock`; "": missing)."""
        self.fetched: list[str] = []
        self.service = base.parent / "service"
        """The directory of the update service (`System.update_base`), with its LaunchDaemon beside it."""
        self.service_script = "# self_update.py\n"
        """`scripts/release/self_update.py` of every commit, at GitHub and in the device's clone."""
        self.service_checksum: str | None = None
        """The checksum the clone names for it: its own (None), another one, or none ("")."""
        self.service_loaded = False
        self.service_takes = 0.0
        """How long the update service stays loaded after its `bootout`."""
        self.service_gone: float | None = None
        self.service_answer: int | None = None
        """What `launchctl print` ends with for the update service, whatever its state."""
        self.service_calls: list[str] = []
        """The `launchctl` actions on the update service that change something."""
        self.wrapper = base.parent / "wrapper"
        """The installed `limactl` wrapper, whose table names the slot accounts (`System.workvm_wrapper`)."""
        self.release_slots: dict[str, int] = {}
        """How many slots the `workvm install` of a release sets up (default 6, as installed)."""
        self.created = 0
        """How many accounts the `workvm install` of any release would make."""
        self.deleted = False
        """An account the installed wrapper names is gone."""
        self.anchor = 0
        """The slots the loaded boundary serves."""
        self.install_slots(6)
        self.counted = 6
        """The slots the running daemon counted at its start."""
        self.vms: set[int] = set()
        """The slots (by index) a work VM runs in."""
        self.ended: set[int] = set()
        """The work VMs an installation ended with their slot, or a runner beside a boundary it does not know."""
        self.slots_text: str | None = None
        """What `workvm install --plan` prints instead of its document."""
        self.install_takes = 0.0
        self.beside: list[bool] = []
        """Whether a runner ran at each `workvm install`."""
        self.starts: list[str] = []
        """The release of every start of the daemon."""
        self.unknown_to: set[str] = set()
        """The releases from before the proof: their commits have no `PROOF_MODULE`."""
        self.unproven: str | None = None
        """Why the running daemon cannot prove its work VMs, beside a boundary it does not know."""
        self.proof_text: str | None = None
        self.proofs: list[str] = []
        self.python_foreign = True
        self.path_foreign = True
        self.owners: Owners | None = None
        """Who owns the paths root asks about, by the script's own check; None: `python_foreign` and `path_foreign`."""
        self.python_tarball = python_build("3.12.16")
        """What the download of the update service's Python delivers."""
        self.python_pin = (PYTHON_URL, hashlib.sha256(self.python_tarball).hexdigest())
        """The build this release pins for it (`System.update_python`)."""
        self.python_lacks = False
        """An installed Python of the service does not have what the service needs."""
        self.runs_with: str | None = None
        """The Python an update of the device itself runs with; None: the one the service's LaunchDaemon starts."""

    @property
    def service_python(self) -> Path:
        """Where the pinned Python of the update service lies."""
        return self.service / f"python-{self.python_pin[1][:12]}" / "bin" / "python3"

    def may_start(self, python: str, home: Path, admin: str | None) -> bool:
        if self.owners is not None:
            return self.owners.ask(ru.foreign_python, python)
        assert (home, admin) == (self.home, self.admin)
        return self.python_foreign

    def may_search(self, path: str, _home: Path, _admin: str | None) -> bool:
        return self.path_foreign if self.owners is None else self.owners.ask(ru.foreign_path, path)

    def running_python(self) -> str:
        if self.runs_with is not None:
            return self.runs_with
        try:
            loaded = plistlib.loads(self.service.with_suffix(".plist").read_bytes())
        except FileNotFoundError:
            return sys.executable
        return str(loaded["ProgramArguments"][0])

    @property
    def pid(self) -> Path:
        """`postmaster.pid` of the runner's cluster: it outlives the daemon until `pg_ctl stop`."""
        return self.home / "pg" / "data" / "postmaster.pid"

    @property
    def last_connect(self) -> Path:
        """The daemon's last hub connection, kept in its store as the runner keeps `hub_ws_last_connect` (a store clone
        and its restore take it along)."""
        return self.home / "pg" / "data" / "LAST_CONNECT"

    def install_slots(self, count: int, boundary: bool = True) -> None:
        self.anchor = count if boundary else self.anchor
        table = "\n".join(f"  {600 + index}) user=wvm{index:02d} ;;" for index in range(count))
        self.wrapper.write_text(f'case "$uid" in\n{table}\n  *) exit 126 ;;\nesac\n', encoding="utf-8")

    @property
    def slots(self) -> int:
        return self.wrapper.read_text(encoding="utf-8").count("user=") if os.path.exists(self.wrapper) else 0

    def connect(self) -> None:
        """The running daemon connects to the hub: a new time in its store."""
        self.connects += 1
        self.last_connect.write_text(f"t{self.connects}", encoding="utf-8")

    # -- System ---------------------------------------------------------------------------------------------------

    def system(self) -> Any:
        return ru.System(
            run=self.run,
            clock=self.clock,
            sleep=self.sleep,
            free_gib=lambda _p: self.free,
            out=self.out,
            lock=self.lock,
            probe=self.probe,
            admin=lambda: self.admin,
            account=self.account,
            fetch=self.fetch,
            machine=lambda: self.machine,
            system_name=lambda: "Darwin",
            host_tools=self.tools,
            mounted=lambda path: path in self.mounts,
            workvm_wrapper=self.wrapper,
            update_base=self.service,
            update_plist=self.service.with_suffix(".plist"),
            update_python=self.python_pin,
            python=self.running_python,
            foreign_python=self.may_start,
            foreign_path=self.may_search,
        )

    def fetch(self, url: str, limit: int) -> bytes:
        self.fetched.append(url)
        if url.endswith("/" + ru.UPDATE_SCRIPT):
            assert limit == ru.MAX_SCRIPT
            if "download" in self.fail:
                raise ru.Red("download")
            return self.service_script.encode()
        assert limit == ru.MAX_TARBALL
        if url == self.python_pin[0]:
            if "python_download" in self.fail:
                raise ru.Red("download")
            return self.python_tarball
        return self.tarballs[url]

    def account(self, name: str) -> dict[str, str]:
        """The runner account in the account database (`System.account`); `accounts` names what it holds."""
        self.looked_up.append(name)
        return dict(self.accounts)

    def probe(self, argv: Sequence[str], timeout: float) -> Any:
        self.timeouts.append(timeout)
        self.now += self.probe_takes
        if self.install_takes and argv[-3:-1] == ["install", "--runner-account"]:
            self.now += min(self.install_takes, timeout)
            if self.install_takes > timeout:
                self.installs.append(list(argv[argv.index("agent_runner") + 1 :]))
                return ru.Done(ru.TIMED_OUT)
        if self.hang is not None and "status" in argv and f"/releases/{self.hang}/" in " ".join(argv):
            return ru.Done(124)  # the probe's timeout ended it
        return self.run(argv)

    def lock(self) -> None:
        if self.busy:
            raise ru.Red("busy")

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def out(self, line: str) -> None:
        self.lines.append(line)

    def once(self, argv: list[str]) -> int | None:
        """The return code of a planned failure of this command (its program's name or one of its words), once."""
        for word in list(self.fail):
            if word == Path(argv[0]).name or word in argv:
                return self.fail.pop(word)
        return None

    def run(self, argv: Sequence[str]) -> Any:  # noqa: PLR0911, PLR0912 - one answer per kind of command
        argv = list(argv)
        self.calls.append(argv)
        if argv[1:] == ["-I", "-c", ru.UPDATE_PYTHON_CHECK]:  # root starts the service's Python
            assert self.may_start(argv[0], self.home, self.admin)
            if self.python_lacks:
                return ru.Done(
                    1, "", "Traceback (most recent call last):\nModuleNotFoundError: No module named 'ssl'\n"
                )
            return ru.Done(0 if os.path.isfile(argv[0]) else 1)
        if argv[:2] == ["sudo", "-u"] and argv[2] != "runner":  # the administrator: Claude Code on the host
            assert argv[2:5] == [self.admin, "-H", "--"]
            assert argv[5:7] == ["/usr/bin/env", "PATH=/usr/bin"]  # into the daemon's PATH
            assert argv[7:10] == ["npm", "install", "-g"]
            package, _, version = argv[10].rpartition("@")
            assert package == ru.CLAUDE_PACKAGE
            if self.npm_rc == 0 and self.npm_installs:
                self.claude = version
            return ru.Done(self.npm_rc)
        if argv[:2] == ["sudo", "-u"]:
            assert argv[2:5] == ["runner", "-H", "--"]
            return self.as_user(argv[5:])
        if argv[:2] == ["/usr/bin/env", "-i"]:  # `workvm install` as root with the daemon's settings
            if "read-tree" in argv:  # the source a device that updates itself installs from
                self.sources.append(argv)
                return ru.Done(self.source_tries.pop(0) if self.source_tries else self.fail.get("read-tree", 0))
            if ru.GIT in argv:
                own = argv.index("--git-dir") + 1
                assert argv[own] == str(self.service / "repo.git")
                if ":" in argv[-1]:
                    self.asked.append(argv[-1])
                return self.as_user(["git", "-C", *argv[own:]])
            assert f"AGENT_RUNNER_HOME={self.home}" in argv
            if argv[-2:] == ["--plan", "--json"] or argv[-3:-1] == ["idle", "--from"]:
                return self.look_at_slots(argv)
            own = ru.INSTALL_BOOT in argv
            if argv[-1] in ("--check", "--check-running"):
                assert own
                self.checks.append(current(self) + argv[-1].removeprefix("--check"))
                if len(self.checks) < self.check_from:
                    return ru.Done(0)
                return ru.Done(self.check_rc, "", self.check_stderr)
            if argv[-1] == "--idle":
                assert own
                return ru.Done(1, "", "runner.error code=workvm_slots_busy name=wvm\n") if self.vms else ru.Done(0)
            self.installs.append(argv[argv.index(sys.executable) if own else argv.index("agent_runner") + 1 :])
            self.beside.append(self.loaded)
            code = self.workvm_rcs.pop(0) if self.workvm_rcs else self.workvm_rc
            if (code == 0 or self.breaks) and not own:
                count = self.planned(argv)
                self.install_slots(count, code == 0)
                self.ended |= {slot for slot in self.vms if slot >= count}
            return ru.Done(code, "", self.workvm_stderr)
        assert argv[0] == "launchctl"
        return self.launchctl(argv[1:])

    def planned(self, argv: list[str]) -> int:
        """How many slots the release whose Python this command starts sets up."""
        python = next(arg for arg in argv if arg.endswith("/.venv/bin/python"))
        return self.release_slots.get(Path(python).parents[2].name, 6)

    def look_at_slots(self, argv: list[str]) -> Any:
        """`workvm install --plan` and `workvm idle`, which change nothing."""
        if argv[-1] == "--json":
            fact = {"fact": "runner.workvm.plan", "step": "accounts", "count": self.planned(argv)}
            fact["create"] = self.created
            return ru.Done(0, document(True, fact) if self.slots_text is None else self.slots_text)
        if self.deleted:  # `_require_known`: like a lookup that failed
            return ru.Done(1, "", "runner.error code=workvm_slots_busy name=unknown\n")
        busy = sorted(slot for slot in self.vms if slot >= int(argv[-1]))
        if busy:
            return ru.Done(1, "", f"runner.error code=workvm_slots_busy name=wvm{busy[0]:02d}\n")
        return ru.Done(0)

    def launchctl(self, args: list[str]) -> Any:
        action = args[0]
        if any(ru.UPDATE_LABEL in arg or arg == str(self.service.with_suffix(".plist")) for arg in args[1:]):
            return self.launch_service(action, args)
        failed = self.once(args)
        if failed is not None:
            return ru.Done(failed)
        if action == "bootout":
            self.bootouts.append(self.now)
            if self.connect_on_bootout is not None and self.started == self.connect_on_bootout:
                self.connect()  # the daemon reached the hub while it was being stopped
            if self.break_status_on_bootout is not None and self.started == self.break_status_on_bootout:
                self.status_text, self.status_release = "{\n", None
            self.loaded = self.stuck
            return ru.Done(0)
        if action == "print":
            if not self.loaded:
                return ru.Done(113, "", "not found")
            return ru.Done(0, "state = running\n" if self.started is not None else "state = waiting\n")
        assert args == ["bootstrap", "system", str(self.plist)]
        self.loaded = True
        target = Path(os.readlink(self.base / "current")).name
        self.started = target
        self.starts.append(target)
        self.counted = min(self.slots, self.release_slots.get(target, 6))  # `service.installed_slots`
        if self.counted != self.anchor:  # `anchor_mismatch`: the first look of the guard ends every work VM
            self.ended |= self.vms
            self.vms = set()
        self.pid.write_text("1\n", encoding="utf-8")
        if self.healthy[target]:
            self.connect()
        return ru.Done(0)

    def launch_service(self, action: str, args: list[str]) -> Any:
        """`launchctl` on the update service, never on the runner's daemon."""
        if action == "print":
            if self.service_gone is not None and self.now >= self.service_gone:
                self.service_loaded, self.service_gone = False, None
            if self.service_answer is not None:
                return ru.Done(self.service_answer)
            return ru.Done(0 if self.service_loaded else 113)
        self.service_calls.append(action)
        if action == "bootstrap":
            assert args[1:] == ["system", str(self.service.with_suffix(".plist"))]
            assert not self.service_loaded  # launchd refuses a loaded one
            self.service_loaded = "service_bootstrap" not in self.fail
            return ru.Done(0 if self.service_loaded else 5)
        assert args == ["bootout", f"system/{ru.UPDATE_LABEL}"]
        if self.service_loaded:
            self.service_gone = self.now + self.service_takes
        return ru.Done(0 if self.service_loaded else 3)

    def as_user(self, argv: list[str]) -> Any:  # noqa: PLR0911, PLR0912, PLR0915 - one branch per command
        word = Path(argv[0]).name
        failed = self.once(argv)
        if failed is not None:
            return ru.Done(failed)
        if word == "git":
            sub = argv[3] if argv[1] == "-C" else argv[1]
            if self.clone_lies and argv[2] == str(self.base / "repo.git") and ":" in argv[-1] and sub != "fetch":
                return ru.Done(0, json.dumps({"claude_code": "9.9.9"}))
            if sub in ("clone", "init"):
                Path(argv[-1]).mkdir(parents=True)
            elif sub == "worktree" and argv[4] == "add":  # a release of this change: it has the drain
                (Path(argv[-2]) / ru.DRAIN_MODULE).parent.mkdir(parents=True)
                (Path(argv[-2]) / ru.DRAIN_MODULE).touch()
                (Path(argv[-2]) / ru.PROOF_MODULE).parent.mkdir(parents=True)
                (Path(argv[-2]) / ru.PROOF_MODULE).touch()
                self.versions(Path(argv[-2]))
            elif sub == "fetch" and self.fetch_delivers:
                self.known.add(argv[-1])
            elif sub == "cat-file":
                return ru.Done(0 if argv[-1].split("^")[0] in self.known else 128)
            elif sub == "show" and argv[-1].endswith(":" + ru.UPDATE_SCRIPT):
                return ru.Done(0, self.service_script)
            elif sub == "show" and argv[-1].endswith(":" + ru.PROGRAM_LOCK):
                if self.lock_text == "":
                    return ru.Done(128, "", "path does not exist")
                return ru.Done(0, self.lock_text if self.lock_text is not None else json.dumps(self.program_lock))
            elif sub == "show":  # `images/versions.json` of a commit of the clone
                assert argv[-1].endswith(":images/versions.json")
                if self.pin_text == "":
                    return ru.Done(128, "", "path does not exist")
                return ru.Done(0, self.pin_text if self.pin_text is not None else json.dumps({"claude_code": self.pin}))
            elif sub == "rev-parse" and argv[-1].endswith(":" + ru.UPDATE_SCRIPT):
                if self.service_checksum == "":
                    return ru.Done(128, "", "path does not exist")
                return ru.Done(0, (self.service_checksum or git_checksum(self.service_script)) + "\n")
            elif sub == "rev-parse":  # the checkout of the installation the legacy daemon runs from
                return ru.Done(0, self.source_sha + "\n")
            elif sub == "status":
                return ru.Done(0, self.source_dirty)
            elif sub == "ls-tree":
                assert argv[-1] == ru.PROOF_MODULE
                return ru.Done(0, "" if argv[-3] in self.unknown_to else f"{argv[-1]}\n")
            return ru.Done(0)
        if word == "mkdir":
            Path(argv[-1]).mkdir(parents=True, exist_ok=True)
            return ru.Done(0)
        if word == "rm":
            path = Path(argv[-1])
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
            return ru.Done(0)
        if word == "cp":
            shutil.copytree(argv[-2], argv[-1], symlinks=True)
            return ru.Done(0)
        if word == "mv":
            os.rename(argv[-2], argv[-1])
            return ru.Done(0)
        if word == "touch":
            Path(argv[-1]).touch()
            return ru.Done(0)
        if word == "env" and "pg_ctl" in argv:
            stop = ["pg_ctl", "-D", str(self.pid.parent), "-m", "fast", "-w", "-t", "30", "stop"]
            assert argv[argv.index("pg_ctl") :] == stop
            assert "PATH=/usr/bin" in argv  # the daemon's PATH finds PostgreSQL
            self.pg_stops += 1
            if self.pg_fail_from and self.pg_stops >= self.pg_fail_from:
                return ru.Done(1)
            if not os.path.exists(self.pid):  # (os.stat: a test may replace `Path.stat`)
                return ru.Done(3, "", "pg_ctl: PID file does not exist")  # a stopped cluster: ignored
            self.pid.unlink()
            return ru.Done(0)
        if word == "env" and argv[1] == "-i":
            return self.runner(argv)
        if word == "env":  # Chromium of the login extra
            assert argv[1] == f"PLAYWRIGHT_BROWSERS_PATH={self.home / 'ms-playwright'}"
            return ru.Done(0)
        assert word in ("python", "python3.12"), argv
        if argv[1:3] == ["-m", "venv"]:
            (Path(argv[3]) / "bin").mkdir(parents=True)
        elif argv[1:3] == ["-m", "pip"]:
            self.now += self.pip_takes
        elif argv[1:3] == ["-c", ru.PLAN_BOOT]:
            return self.components(argv[3:])
        elif argv[1] == "-c" and "write" in argv[2]:  # `record_built`
            Path(argv[3]).write_text(argv[4], encoding="utf-8")
            os.replace(argv[3], argv[5])
        elif argv[1] == "-c":
            os.symlink(argv[3], argv[4])
            os.replace(argv[4], argv[5])
        return ru.Done(0)

    def components(self, args: list[str]) -> Any:
        """`components.py` of the release: the decision of `changes` for every component named with `--base`."""
        repo, sha, script, *rest = args
        assert (repo, script) == (str(self.base / "repo.git"), ru.COMPONENTS_SCRIPT)
        assert sha in self.known  # fetched before
        self.plans.append(rest)
        if self.plan_text is not None:
            return ru.Done(self.plan_rc, self.plan_text, self.plan_stderr)
        bases = dict(rest[i + 1].split("=") for i, arg in enumerate(rest) if arg == "--base")
        bases["runner_migrations"] = bases["runner"]  # it follows the runner's base (`FOLLOWS`)
        change = {
            name: base == "unknown" or (self.changes.get(name, False) and base != sha) for name, base in bases.items()
        }
        answer = {
            name: {
                "change": change[name],
                "base": None if base == "unknown" else base,
                "paths": [f"src/{name}.py"] if change[name] else [],
            }
            for name, base in bases.items()
        }
        return ru.Done(0, json.dumps(answer) + "\n")

    def versions(self, tree: Path) -> None:
        """`images/versions.json` of a release tree with the fake's pin."""
        (tree / "images").mkdir(parents=True, exist_ok=True)
        (tree / "images/versions.json").write_text(json.dumps({"claude_code": self.pin}), encoding="utf-8")

    def host_claude(self, argv: list[str]) -> Any:
        """Claude Code on the host: whether the daemon's `PATH` finds one, and its version (an empty one is a broken
        install: found, no answer)."""
        if argv[-3:] == ["/bin/sh", "-c", "command -v claude"]:
            return ru.Done(0, "/opt/bin/claude\n") if self.claude is not None else ru.Done(1)
        assert argv[-2:] == ["claude", "--version"]
        return ru.Done(0, f"{self.claude} (Claude Code)\n") if self.claude else ru.Done(127, "", "not found")

    @staticmethod
    def host_program(link: Path) -> Any:
        """The second program's login program on the host: its fake binary prints its own content for `--version`
        (nothing for a broken one)."""
        if not os.path.isfile(link):
            return ru.Done(127, "", "not found")
        return ru.Done(0, link.read_text(encoding="utf-8"))

    def runner(self, argv: list[str]) -> Any:  # noqa: PLR0911, PLR0912 - one answer per runner command
        assert f"AGENT_RUNNER_HOME={self.home}" in argv
        if argv[-1] == "--version" and argv[-2] == str(self.tools / "bin" / ru.PROGRAM):
            return self.host_program(Path(argv[-2]))
        if any("agent_runner.__file__" in arg for arg in argv):  # where the legacy daemon loads the runner from
            return ru.Done(0 if self.source else 1, self.source)
        if "claude" in argv[-1] or argv[-2:] == ["claude", "--version"]:
            return self.host_claude(argv)
        python = next(arg for arg in argv if arg.endswith("/.venv/bin/python"))
        release = Path(python).parents[2].name
        args = argv[argv.index("agent_runner") + 1 :]
        if args[0] == "status":
            if self.status_text is not None and self.status_release in (None, release):
                return ru.Done(0, self.status_text)
            stored = self.last_connect.read_text(encoding="utf-8") if os.path.exists(self.last_connect) else "never"
            hub = {"fact": "runner.status.hub", "last_connect": stored}
            return ru.Done(0, document(self.status_ok, hub))
        if args[0] == "doctor":
            if self.doctor_refused:
                return ru.Done(1, json.dumps({"ok": False, "facts": [], "error": {"code": "store_unavailable"}}) + "\n")
            self.doctor_env = argv[argv.index("-i") + 1 : argv.index(python)]
            checks = list(self.doctor)
            if not any(word.startswith("HOME=") for word in self.doctor_env):
                # limactl 2.3.0 stops with `$HOME is not defined`: the doctor finds neither Lima nor VZ
                checks += [
                    {"fact": "runner.doctor.check", "name": "lima", "result": "fail", "detail": "lima_missing"},
                    {"fact": "runner.doctor.check", "name": "vz", "result": "fail", "detail": "vz_unavailable"},
                ]
            return ru.Done(0, document(True, *checks))
        if args[:2] == ["operations", "resume"]:
            self.resumed.append(release)
            return ru.Done(self.resume_rc)
        if args[:2] == ["operations", "drain"]:
            self.now += self.drain_takes
            if self.reconnect_on_drain:  # the old daemon reconnects meanwhile (the hub was just switched)
                self.connect()
            if self.drain_refused:
                return ru.Done(1, json.dumps({"ok": False, "facts": [], "error": {"code": "store_unavailable"}}) + "\n")
            if self.drain_text is not None:
                return ru.Done(1, self.drain_text)
            fact: dict[str, Any] = {"fact": "runner.operations.drain", "state": self.drain_state}
            if self.drain_state == "busy":
                fact.update(executing=1, types="test.run")
            return ru.Done(1 if self.drain_state == "busy" else 0, document(True, fact))
        if args[:2] == ["workvm", "prove"]:
            assert self.loaded  # the running daemon answers
            assert self.started == release
            self.proofs.append(release)
            if self.proof_text is not None:
                return ru.Done(1, self.proof_text)
            cause = self.unproven or (None if self.counted == self.anchor else "boundary")
            if cause == "test_runs":
                fact = {"fact": "runner.workvm.proof", "state": "occupied", "cause": cause}
                return ru.Done(0, document(True, fact))
            fact = {"fact": "runner.workvm.proof", "state": "failed" if cause else "proven", "cause": cause or "-"}
            return ru.Done(1 if cause else 0, document(cause is None, fact))
        if args[:3] == ["workvm", "image", "list"]:
            self.work_image_lists.append(argv)
            if self.work_images_text is not None:
                return ru.Done(self.work_images_rc, self.work_images_text)
            return ru.Done(self.work_images_rc, document(self.work_images_rc == 0, *self.work_images))
        if args[0] in self.image_side:
            self.image_side[args[0]]()
        return ru.Done(self.image_rc[args[0]], *self.image_output.get(args[0], ("", "")))


@pytest.fixture
def device(tmp_path: Path) -> FakeDevice:
    base = tmp_path / "base"
    home = tmp_path / "home"
    (home / "pg" / "data").mkdir(parents=True)
    (home / "pg" / "data" / "PG_VERSION").write_text("17\n", encoding="utf-8")
    for sha in (OLD,):
        (base / "releases" / sha / ".venv" / "bin").mkdir(parents=True)
        (base / "releases" / sha / ru.MARKER).touch()
        (base / "releases" / sha / ru.DRAIN_MODULE).parent.mkdir(parents=True)
        (base / "releases" / sha / ru.DRAIN_MODULE).touch()
    (base / ru.BUILT).write_text(json.dumps({"golden": OLD, "workvm": OLD}), encoding="utf-8")  # its images
    (base / ru.WORKVM_INSTALLED).write_text(OLD, encoding="utf-8")  # its work VM installation
    (base / "repo.git").mkdir()
    os.symlink(base / "releases" / OLD, base / "current")
    (base / "plist").write_bytes(
        plistlib.dumps(
            {
                "UserName": "runner",
                "EnvironmentVariables": {  # a device with work VMs (their quota)
                    "AGENT_RUNNER_HOME": str(home),
                    "PATH": "/usr/bin",
                    "AGENT_RUNNER_WORKVM_DISK_QUOTA_GIB": "400",
                },
                "ProgramArguments": [str(base / "current/.venv/bin/python"), "-m", "agent_runner", "run"],
            }
        )
    )
    (tmp_path / "release.conf").write_text(
        f'# device\n\nRELEASE_BASE="{base}"\nPYTHON=/opt/python3.12\nHEALTH_TIMEOUT_S=20\n', encoding="utf-8"
    )
    fake = FakeDevice(base, home)
    # the host has the pinned login program of the second agent program already (the release before installed it)
    ru.install_program(fake.tools, program_pin("darwin-arm64"), program_content("darwin-arm64"))
    fake.versions(base / "releases" / OLD)
    fake.started = OLD
    fake.connect()  # the running daemon's connection: `t1`
    fake.pid.write_text("1\n", encoding="utf-8")  # the running daemon's cluster
    return fake


def self_updating(device: FakeDevice) -> None:
    """The directory of the update service, with root's note of the work VM installation the device has."""
    device.service.mkdir(exist_ok=True)
    ru.replace_file(device.service / ru.INSTALLATION, f"{current(device)} {current(device)}\n".encode(), 0o644)


def service_looks(device: FakeDevice, monkeypatch: pytest.MonkeyPatch) -> None:
    """The update service still owes a look at the runner (`runner-owed`) of an earlier update and takes it now
    (`self_update.py` `start_runner`)."""
    device.service.mkdir(exist_ok=True)
    place = su.Place(base=device.service, lock=device.base.parent / "release.lock", sleep=device.sleep)
    place.owed.touch()

    def command(_place: Any, argv: list[str]) -> Any:
        words = argv[1:]
        return device.launchctl([*words[:-1], str(device.plist)] if words[0] == "bootstrap" else words)

    monkeypatch.setattr(su, "command", command)
    su.start_runner(place, SimpleNamespace(current=device.base / "current"))
    assert not place.owed.exists()


def settings(device: FakeDevice) -> list[str]:
    """The release command's settings of this test (`release.conf` of the test, one `KEY=VALUE` a line): what it passes
    to every device with `--set`."""
    with (device.base.parent / "release.conf").open(encoding="utf-8", newline="") as handle:
        text = handle.read()
    return [line for line in text.split("\n") if line.strip(" \t") and not line.lstrip(" \t").startswith("#")]


def main(device: FakeDevice, *args: str) -> int:
    given = [part for setting in settings(device) for part in ("--set", setting)]
    code: int = ru.main([*args, *given, "--plist", str(device.base / "plist")], device.system())
    return code


def current(device: FakeDevice) -> str:
    return Path(os.readlink(device.base / "current")).name


def line(device: FakeDevice, prefix: str) -> str:
    return next(found for found in device.lines if found.startswith(prefix))


# -- the whole update -------------------------------------------------------------------------------------------


def test_all_updates_the_device_and_drains_before_the_restart(device: FakeDevice) -> None:
    (device.base / "releases" / OTHER).mkdir()  # an older release that goes at the cleanup
    (device.base / "releases" / ("d" * 40)).mkdir()  # one named with `--previous`: kept
    assert main(device, "all", "--commit", NEW, "--previous", "d" * 40) == 0
    assert current(device) == NEW
    assert Path(os.readlink(device.base / "previous")).name == OLD
    assert device.started == NEW
    assert (device.base / "releases" / NEW / ru.MARKER).is_file()
    assert json.loads((device.base / ru.BUILT).read_text(encoding="utf-8")) == {"golden": NEW, "workvm": NEW}
    assert device.plans[0] == [
        "--repo", str(device.base / "repo.git"), "--to", NEW, "--base", f"runner={OLD}", "--extras", "platform,login",
        "--base", f"golden={OLD}", "--base", f"workvm={OLD}", "--base", f"workvm_host={OLD}", "--json",
    ]  # fmt: skip
    assert sorted(path.name for path in (device.base / "releases").iterdir()) == [OLD, NEW, "d" * 40]
    assert not (device.home / ru.STORE_CLONE).exists()  # dropped after the new connection
    words = [" ".join(call[5:8]) if call[0] == "sudo" else " ".join(call[:2]) for call in device.calls]

    def at(word: str) -> int:
        return next(i for i, call in enumerate(device.calls) if word in call)

    stopped = words.index("launchctl bootout")
    # drain, stop the daemon, stop its cluster, clone the store, start the new release, end the drain once healthy
    assert at("drain") < stopped < at("pg_ctl") < at("-cpR") < words.index("launchctl bootstrap") < at("resume")
    assert (device.pg_stops, device.resumed) == (1, [NEW])
    # (`host=do`: the device has work VMs, and their installation follows the switched runner)
    assert [found.split(" seconds=")[0] for found in device.lines] == [
        "release.adopt state=adopted",
        f"release.component runner change base={OLD[:12]} paths=1 first=src/runner.py",
        f"release.component golden change base={OLD[:12]} paths=1 first=src/golden.py",
        f"release.component workvm change base={OLD[:12]} paths=1 first=src/workvm.py",
        f"release.component workvm_host change base={OLD[:12]} paths=1 first=src/workvm_host.py",
        f"release.plan commit={NEW[:12]} runner=switch golden=build workvm=build host=do",
        f"release.preflight active={OLD[:12]} doctor_warn=0",
        f"release.prepare commit={NEW[:12]} state=prepared",
        f"release.switch commit={NEW[:12]} previous={OLD[:12]} drain=drained state=running",
        "release.images.golden state=ready",
        "release.images.workvm state=ready",
        f"release.images commit={NEW[:12]} state=built",
        "release.proof workvm=proven",
        "release.host workvm=installed claude=current program=current",
        "release.cleanup removed=1",
        "release.green phase=all",
    ]
    assert len(device.plans) == 1  # decided once per run
    golden_build = next(call for call in device.calls if call[-3:] == ["agent_runner", "image", "build"])
    tree = device.base / "releases" / NEW / "images"
    assert f"AGENT_RUNNER_GOLDEN_TEMPLATE={tree / 'golden.yaml'}" in golden_build  # the release's own templates
    assert f"AGENT_RUNNER_WORKVM_TEMPLATE={tree / 'workvm.yaml'}" in golden_build
    # the same release again: nothing is prepared, switched or built twice
    device.lines.clear()
    assert main(device, "all", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep workvm=keep host=keep" in stripped(device)
    assert f"release.prepare commit={NEW[:12]} state=not_needed" in stripped(device)
    assert line(device, "release.switch").startswith(f"release.switch commit={NEW[:12]} state=current")
    assert line(device, "release.images").startswith(f"release.images commit={NEW[:12]} state=unchanged")
    assert device.resumed == [NEW, NEW]  # a drain left behind by an earlier run ends


@pytest.mark.parametrize(
    ("change", "switched", "built"),
    [
        ({"runner": False, "golden": False, "workvm": False}, False, []),  # documentation only
        ({"runner": False, "golden": True, "workvm": False}, False, ["golden"]),  # the guest only
        ({"runner": True, "golden": True, "workvm": False}, True, ["golden"]),  # the runner (the golden carries it)
        ({"runner": False, "golden": True, "workvm": True}, False, ["golden", "workvm"]),  # images/
    ],
)
def test_a_release_touches_only_what_it_changes(
    device: FakeDevice, change: dict[str, bool], switched: bool, built: list[str]
) -> None:
    device.changes = change
    if not any(change.values()):  # nothing for this device: not even checked, a doctor `fail` does not stop it
        device.doctor = [{"fact": "runner.doctor.check", "name": "os", "result": "fail"}]
    assert main(device, "all", "--commit", NEW) == 0
    assert ("release.preflight state=not_needed" in stripped(device)) == (not any(change.values()))
    restarted = any(call[:2] == ["launchctl", "bootout"] for call in device.calls)
    drained = any("drain" in call for call in device.calls)
    assert (restarted, drained, current(device) == NEW) == (switched, switched, switched)
    commands = {name: ["agent_runner", *words] for name, words in ru.IMAGE_COMMANDS.items()}
    builds = [name for name, words in commands.items() if any(call[-len(words) :] == words for call in device.calls)]
    assert builds == built
    recorded = json.loads((device.base / ru.BUILT).read_text(encoding="utf-8"))
    assert recorded == {name: NEW if name in built else OLD for name in ("golden", "workvm")}
    prepared = (device.base / "releases" / NEW / ru.MARKER).is_file()
    assert prepared == any(change.values())  # nothing to deliver: not even a worktree
    if not switched:
        expected = f"release.switch commit={NEW[:12]} runner={OLD[:12]} state=unchanged"
        assert line(device, "release.switch").startswith(expected)
        for loaded, started in ((False, OLD), (True, None)):  # stopped, or loaded but not running: never green
            device.loaded, device.started = loaded, started
            assert main(device, "switch", "--commit", NEW) == 3
            assert device.lines[-1] == "release.red phase=switch reason=current_not_running exit=3"
            # the plan, which every release runs on every device, says so before anything else
            assert main(device, "plan", "--commit", NEW) == 3
            assert device.lines[-1] == "release.red phase=plan reason=current_not_running exit=3"


def test_an_exact_release_switches_a_runner_it_does_not_change(device: FakeDevice) -> None:
    """The device's own update service: afterwards the runner names the release commit itself."""
    self_updating(device)
    device.changes = {"runner": False, "golden": False, "workvm": False}
    assert main(device, "all", "--commit", NEW, "--exact") == 0
    assert current(device) == NEW
    assert any("drain" in call for call in device.calls)
    assert line(device, "release.plan").startswith(f"release.plan commit={NEW[:12]} runner=switch golden=keep")
    device.lines.clear()
    device.calls.clear()
    assert main(device, "all", "--commit", NEW, "--exact") == 0  # the runner is on it: no second restart
    assert line(device, "release.switch").startswith(f"release.switch commit={NEW[:12]} state=current")
    assert not any(call[:2] == ["launchctl", "bootout"] for call in device.calls)


def test_a_run_the_service_would_end_begins_no_switch(device: FakeDevice) -> None:
    """The service ends a run after two hours: a preparation that took half of it leaves the runner as it is, while a
    release command, which nothing ends, switches."""
    self_updating(device)
    device.pip_takes = ru.SWITCH_BY_S + 1
    assert main(device, "all", "--commit", NEW, "--exact") == 1
    assert device.lines[-1] == "release.red phase=all reason=switch_too_late exit=1"
    assert (current(device), device.bootouts) == (OLD, [])
    assert not any("drain" in call for call in device.calls)
    assert main(device, "all", "--commit", OTHER) == 0
    assert current(device) == OTHER


def test_what_a_switch_reads_last_counts_in_its_time_as_well(device: FakeDevice) -> None:
    """The Mac slept while the source for a way back was loaded, after the first look at the time."""
    self_updating(device)
    run = device.run

    def sleeps(argv: Sequence[str]) -> Any:
        if argv[-1] == f"{OLD}:src":
            device.now += ru.SWITCH_BY_S + 1
        return run(argv)

    device.run = sleeps  # type: ignore[method-assign]
    assert main(device, "all", "--commit", NEW, "--exact") == 1
    assert device.lines[-1] == "release.red phase=all reason=switch_too_late exit=1"
    assert (current(device), device.bootouts) == (OLD, [])
    assert not any("drain" in call for call in device.calls)


def test_the_time_of_a_switch_counts_from_the_first_try_of_the_service(device: FakeDevice) -> None:
    """The service waited twenty minutes for another release run: the preparation has only what is left of the hour. A
    clock time ahead of this run gives it no more time either."""
    self_updating(device)
    device.pip_takes = 55 * 60
    waited = str(device.clock() - 20 * 60)
    assert main(device, "all", "--commit", NEW, "--exact", "--began", waited) == 1
    assert device.lines[-1] == "release.red phase=all reason=switch_too_late exit=1"
    assert (current(device), device.bootouts) == (OLD, [])
    device.pip_takes = ru.SWITCH_BY_S + 1
    ahead = str(device.clock() + 60 * 60)
    assert main(device, "all", "--commit", OTHER, "--exact", "--began", ahead) == 1
    assert device.lines[-1] == "release.red phase=all reason=switch_too_late exit=1"
    device.pip_takes = 0
    assert main(device, "all", "--commit", NEW, "--exact", "--began", str(device.clock() - 20 * 60)) == 0
    assert current(device) == NEW


def test_a_switch_begun_in_time_ends_before_the_service_would_end_it(device: FakeDevice) -> None:
    """The slowest one: begun at the last moment, every command of it takes as long as it may, the new runner does not
    connect and the way back is as slow."""
    text = (SCRIPT.parent / "self_update.py").read_text(encoding="utf-8")
    [limit] = re.findall(r"^INSTALL_S = (\d+) \* 60 \* 60$", text, re.MULTILINE)
    conf = device.base.parent / "release.conf"
    conf.write_text(conf.read_text(encoding="utf-8").replace("HEALTH_TIMEOUT_S=20\n", ""), encoding="utf-8")
    self_updating(device)
    device.healthy[NEW] = False
    device.pip_takes = ru.SWITCH_BY_S - ru.STEP_S  # a way back's source is loaded before the last look at the time
    probe, began = device.probe, device.now
    seen: list[float] = []

    def slow(argv: Sequence[str], timeout: float) -> Any:
        seen.append(timeout)
        device.now += timeout - 0.01
        return probe(argv, timeout)

    device.probe = slow  # type: ignore[method-assign]
    assert main(device, "all", "--commit", NEW, "--exact") == 2
    assert (current(device), device.started) == (OLD, OLD)
    assert max(seen) == int(ru.DEFAULTS["DRAIN_WAIT_S"]) + ru.STEP_S
    assert device.now - began < int(limit) * 3600


@pytest.mark.parametrize("word", ["drain", "-cpR", ru.SWITCH_PENDING])
def test_a_command_of_a_switch_that_hangs_leaves_the_old_runner_running(device: FakeDevice, word: str) -> None:
    """The time limit of the command ends it, and the old release goes on. A release command waits as before."""
    self_updating(device)
    probe = device.probe
    hung: list[float] = []

    def hangs(argv: Sequence[str], timeout: float) -> Any:
        if not hung and any(part == word or part.endswith("/" + word) for part in argv):
            hung.append(timeout)
            device.now += timeout
            return ru.Done(ru.TIMED_OUT)
        return probe(argv, timeout)

    device.probe = hangs  # type: ignore[method-assign]
    assert main(device, "all", "--commit", NEW, "--exact") == 1
    assert hung == [ru.STEP_S + (int(ru.DEFAULTS["DRAIN_WAIT_S"]) if word == "drain" else 0)]
    assert (current(device), device.started, device.loaded) == (OLD, OLD, True)
    assert device.resumed == [OLD]
    assert not (device.base / ru.SWITCH_PENDING).exists()
    hung.clear()
    assert main(device, "all", "--commit", NEW) == 0
    assert hung == []


@pytest.mark.parametrize(
    "case",
    [
        (False, 9, "daemon_did_not_stop", 1),  # it stopped, and launchd never says so
        (True, 2, "daemon_did_not_stop", 1),  # it runs on, and launchd says so once the start was refused
        (True, 9, "daemon_did_not_stop+bootstrap", 3),  # it runs on, and launchd never says so
    ],
)
def test_a_launchd_that_does_not_answer_never_leaves_the_old_runner_stopped(
    device: FakeDevice, case: tuple[bool, int, str, int]
) -> None:
    """Its silence never counts as a stopped runner, whose store would be copied, nor as one that runs, which nobody
    would start again. Each case: the daemon ignores the stop, how many questions stay without an answer, the reason
    and how often the old one was started."""
    stuck, silences, reason, starts = case
    self_updating(device)
    device.stuck = stuck
    probe = device.probe
    asked: list[list[str]] = []
    tried: list[list[str]] = []

    def silent(argv: Sequence[str], timeout: float) -> Any:
        words = list(argv)
        if words[:2] == ["launchctl", "print"]:
            asked.append(words)
            if len(asked) <= silences:
                device.now += timeout
                return ru.Done(ru.TIMED_OUT)
        if words[:2] == ["launchctl", "bootstrap"]:
            tried.append(words)
            if device.loaded:  # launchd refuses a loaded one
                return ru.Done(5)
        return probe(argv, timeout)

    device.probe = silent  # type: ignore[method-assign]
    assert main(device, "all", "--commit", NEW, "--exact") == 3
    assert device.lines[-1] == f"release.red phase=all reason={reason} exit=3"
    assert not any("-cpR" in call for call in device.calls)
    assert (current(device), device.loaded, device.started, device.resumed) == (OLD, True, OLD, [OLD])
    assert len(tried) == starts


def with_workvms(device: FakeDevice, quota: str = "400") -> None:
    """The device has work VMs: its daemon's settings carry the quota of their volume (work-vms.md §3 step 4)."""
    data = plistlib.loads(device.plist.read_bytes())
    data["EnvironmentVariables"][ru.WORKVM_QUOTA] = quota
    device.plist.write_bytes(plistlib.dumps(data))
    if quota in ("", "0"):
        device.wrapper.unlink(missing_ok=True)


def test_the_host_follows_the_runner_and_the_pin(device: FakeDevice) -> None:
    with_workvms(device)
    device.claude = "2.0.9"  # the host still runs the version of the previous golden
    assert main(device, "all", "--commit", NEW) == 0
    assert device.installs == [["workvm", "install", "--runner-account", "runner"]]
    install = next(call for call in device.calls if call[:2] == ["/usr/bin/env", "-i"])
    assert str(device.base / "releases" / NEW / ".venv/bin/python") in install  # the switched runner's command
    assert (device.base / ru.WORKVM_INSTALLED).read_text(encoding="utf-8") == NEW
    assert device.claude == "2.1.0"
    assert "release.host workvm=installed claude=installed_2.1.0 program=current" in stripped(device)
    # the next release keeps the runner: the installation and Claude Code are current, nothing runs
    device.lines.clear()
    device.changes = {"runner": False, "golden": True, "workvm": False}
    assert main(device, "all", "--commit", OTHER) == 0
    assert len(device.installs) == 1
    assert "release.host workvm=current claude=current program=current" in stripped(device)
    # `all` on a device the release does not change: its host is not even looked at
    device.lines.clear()
    device.changes = {}
    assert main(device, "all", "--commit", OTHER) == 0
    assert "release.host state=not_needed" in stripped(device)
    # `images` on its own (the release command calls it only on devices that change): each part checks itself
    device.lines.clear()
    assert main(device, "images", "--commit", OTHER) == 0
    assert "release.host workvm=current claude=current program=current" in stripped(device)
    assert len(device.installs) == 1


def test_the_host_follows_a_runner_switched_in_separate_phases(device: FakeDevice) -> None:
    """The release command runs prepare, switch and images as separate calls: after the switch the plan keeps the
    runner it switched to. The switch ran the work VM installation; without its record `images` runs it for the new
    `current`, and a call again after an exit 4 does what is left."""
    with_workvms(device)
    (device.base / ru.WORKVM_INSTALLED).write_text(OLD, encoding="utf-8")  # installed with the running release
    device.changes = {"runner": True, "golden": False, "workvm": False, "workvm_host": True}
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 0
    assert len(device.installs) == 1
    assert (device.base / ru.WORKVM_INSTALLED).read_text(encoding="utf-8") == NEW
    (device.base / ru.WORKVM_INSTALLED).unlink()
    device.workvm_rc = 1
    assert main(device, "images", "--commit", NEW) == 4
    assert device.lines[-1] == "release.red phase=images reason=workvm_install exit=4"
    device.workvm_rc = 0
    assert main(device, "images", "--commit", NEW) == 0
    assert len(device.installs) == 3
    assert (device.base / ru.WORKVM_INSTALLED).read_text(encoding="utf-8") == NEW


def test_a_runner_switch_that_keeps_the_installation_code_runs_no_workvm_install(device: FakeDevice) -> None:
    """The installation runs again only when its own code changed (`workvm_host`): a runner change elsewhere leaves
    the host's pf boundary alone."""
    device.changes = {"runner": True, "golden": False, "workvm": False, "workvm_host": False}
    assert main(device, "all", "--commit", NEW) == 0
    assert current(device) == NEW
    assert device.installs == []
    assert "release.host workvm=current claude=current program=current" in stripped(device)
    assert (device.base / ru.WORKVM_INSTALLED).read_text(encoding="utf-8") == OLD  # its base for the next release


def test_the_plan_names_a_host_part_left_to_do_so_the_release_again_finishes_it(device: FakeDevice) -> None:
    """A host part failed (exit 4) after the runner and the images were done: the plan of the same release again says
    `host=do` for that device alone, and `all` finishes it without building or switching anything."""
    with_workvms(device)
    device.npm_rc = 1
    device.claude = "2.0.9"
    assert main(device, "all", "--commit", NEW) == 4
    assert device.lines[-1] == "release.red phase=all reason=claude_install exit=4"
    device.npm_rc = 0
    device.lines.clear()
    assert main(device, "all", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep workvm=keep host=do" in stripped(device)
    assert "release.host workvm=current claude=installed_2.1.0 program=current" in stripped(device)
    assert f"release.prepare commit={NEW[:12]} state=not_needed" in stripped(device)
    # an unreadable pin also counts as something to do: `host` reports it
    device.pin_text = "not json"
    device.lines.clear()
    assert main(device, "plan", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep workvm=keep host=do" in stripped(device)


def test_a_stripped_host_without_claude_code_gets_none(device: FakeDevice) -> None:
    """Rule E-62: a stripped device (no login browser) has neither Claude Code nor the second program's login program
    on its host, and a release never puts one there - not even with unreadable pins (decision A of the ADR-1027
    amendment: the second program's login takes the first program's paths only)."""
    with_workvms(device, "")  # no work VMs either: nothing else for the host
    (device.home / ru.BROWSERS).rmdir()
    device.claude = None
    remove_program(device)
    device.pin_text = ""
    device.lock_text = ""
    assert main(device, "all", "--commit", NEW) == 0
    assert device.claude is None
    assert not any("npm" in call for call in device.calls)
    assert device.fetched == []
    assert not os.path.lexists(program_link(device))
    assert f"release.plan commit={NEW[:12]} runner=switch golden=build host=keep" in stripped(device)
    assert "release.host workvm=not_installed claude=absent program=absent" in stripped(device)
    # a release that changes nothing else: the plan names nothing for the stripped host
    device.changes = {}
    device.lines.clear()
    assert main(device, "plan", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep host=keep" in stripped(device)


def test_a_stripped_host_that_kept_a_login_program_follows_the_pin(device: FakeDevice) -> None:
    """A stripped host whose second program's login program is still there (also a broken one) is kept at the pin,
    as Claude Code (`claude_code`): only an absent one stays absent."""
    with_workvms(device, "")
    (device.home / ru.BROWSERS).rmdir()
    device.claude = None
    program_pin("darwin-arm64").binary(device.tools).write_bytes(b"")  # broken: no version
    device.changes = {}
    assert main(device, "all", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep host=do" in stripped(device)
    assert f"release.host workvm=not_installed claude=absent program=installed_{PROGRAM_VERSION}" in stripped(device)
    assert program_link(device).read_bytes() == program_content("darwin-arm64")


def test_an_unexaminable_login_program_on_a_stripped_host_is_never_taken_for_absent(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link that cannot be examined may still be a login program: the host part checks it against the pin."""
    (device.home / ru.BROWSERS).rmdir()
    link = str(program_link(device))
    original = Path.lstat

    def lstat(self: Path, *args: Any, **kwargs: Any) -> Any:
        if str(self) == link:
            raise PermissionError(link)
        return original(self, *args, **kwargs)

    target = ru.load_device(device.system(), ru.load_conf(settings(device)), device.base / "plist")
    assert ru.program_found(target) is True
    shutil.rmtree(device.tools)
    assert ru.program_found(target) is False  # gone: absent
    monkeypatch.setattr(Path, "lstat", lstat)
    assert ru.program_found(target) is True  # cannot be examined: never absent
    assert ru.program_wanted(target, NEW) is True  # so the host part checks it against the pin


def uninstall_claude(device: FakeDevice) -> None:
    """The host has no Claude Code (the device of 2026-12-07)."""
    device.claude = None


def test_a_legacy_path_host_without_claude_code_gets_the_pin(device: FakeDevice) -> None:
    """A device of the legacy path (its login browser exists) without Claude Code fails every subscription login with
    `login_cli_failed` (production, 2026-12-07): the release installs the golden's pin, also when nothing else of the
    release changes the device, and the next release finds it current."""
    with_workvms(device, "")
    uninstall_claude(device)
    assert main(device, "all", "--commit", NEW) == 0
    assert device.claude == "2.1.0"
    assert f"release.plan commit={NEW[:12]} runner=switch golden=build host=do" in stripped(device)
    assert "release.host workvm=not_installed claude=installed_2.1.0 program=current" in stripped(device)
    # a release that changes nothing else: the plan still names the missing program, `all` installs it alone
    uninstall_claude(device)
    device.changes = {}
    device.lines.clear()
    assert main(device, "all", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep host=do" in stripped(device)
    assert "release.host workvm=not_installed claude=installed_2.1.0 program=current" in stripped(device)
    device.lines.clear()
    assert main(device, "plan", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep host=keep" in stripped(device)


def test_a_broken_claude_code_on_the_host_is_installed_again(device: FakeDevice) -> None:
    """One that is there and does not answer with a version is not absent: the release installs the pin again."""
    with_workvms(device, "")
    device.claude = ""
    assert main(device, "all", "--commit", NEW) == 0
    assert device.claude == "2.1.0"
    assert f"release.plan commit={NEW[:12]} runner=switch golden=build host=do" in stripped(device)
    assert "release.host workvm=not_installed claude=installed_2.1.0 program=current" in stripped(device)


def test_a_device_without_work_vms_installs_and_builds_none(device: FakeDevice) -> None:
    with_workvms(device, "")  # no work VMs on this device: no work image either (its build needs their installation)
    assert main(device, "all", "--commit", NEW) == 0
    assert device.installs == []
    assert f"release.plan commit={NEW[:12]} runner=switch golden=build host=keep" in stripped(device)
    assert not any(call[-3:] == ["workvm", "image", "build"] for call in device.calls)
    assert "release.host workvm=not_installed claude=current program=current" in stripped(device)
    with_workvms(device, "0")  # a quota of 0: no work VM volume either
    device.lines.clear()
    device.changes = {"runner": False, "golden": True, "workvm": False}
    assert main(device, "all", "--commit", OTHER) == 0
    assert device.installs == []
    assert "release.host workvm=not_installed claude=current program=current" in stripped(device)


def test_a_device_installed_without_the_quota_setting_still_has_work_vms(device: FakeDevice) -> None:
    """The volume of the slot homes is mounted but the daemon's settings lack the retired quota: the release builds the
    work image and installs the work VM host part without any quota (#1855: the volume has none), never
    `not_installed` and never red for the missing setting."""
    with_workvms(device, "")
    device.mounts.add(ru.WORKVM_HOME)
    (device.base / ru.BUILT).write_text(json.dumps({"golden": OLD}), encoding="utf-8")  # never built by a release
    (device.base / ru.WORKVM_INSTALLED).unlink()  # never installed by a release
    assert main(device, "all", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=switch golden=build workvm=build host=do" in stripped(device)
    assert any(call[-3:] == ["workvm", "image", "build"] for call in device.calls)
    assert json.loads((device.base / ru.BUILT).read_text(encoding="utf-8")) == {"golden": NEW, "workvm": NEW}
    assert device.installs == [["workvm", "install", "--runner-account", "runner"]]
    assert "release.host workvm=installed claude=current program=current" in stripped(device)
    assert not any("workvm_quota_missing" in line for line in device.lines)


def test_a_failed_image_build_stays_the_red_line_and_the_host_part_installs(device: FakeDevice) -> None:
    """The host parts still run after the failed build - without the retired quota the work VM host part installs as
    always -, and the build's failure is the red line (`images_and_host`)."""
    with_workvms(device, "")
    device.mounts.add(ru.WORKVM_HOME)
    (device.base / ru.WORKVM_INSTALLED).unlink()
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 0
    (device.base / ru.WORKVM_INSTALLED).unlink()  # else the switch installed it already
    device.image_rc["image"] = 1
    assert main(device, "images", "--commit", NEW) == 4
    assert "release.host workvm=installed claude=current program=current" in stripped(device)
    assert device.lines[-1] == "release.red phase=images reason=image_golden_failed exit=4"


def test_a_work_image_already_built_from_the_release_sources_counts_as_built(device: FakeDevice) -> None:
    """Production, 2026-12-21: the plan built the work image because builder modules changed, but its source tag was
    unchanged and an image of that tag had been built the same day, so the runner refused the build with
    `workvm_image_exists`. The ready image is the release's: the phase is green, `BUILT` records the release, cleanup
    runs, and the next release plans no build of it again."""
    device.image_rc["workvm"] = 1
    device.image_output["workvm"] = ("", "runner.error code=workvm_image_exists\n")
    device.work_images = [work_image_source("current")]
    assert main(device, "all", "--commit", NEW) == 0
    assert f"release.images.workvm state=current build=exists image={WORK_IMAGE}" in stripped(device)
    assert f"release.images commit={NEW[:12]} state=built" in stripped(device)
    assert not any(found.startswith("release.images.workvm.output") for found in device.lines)
    assert json.loads((device.base / ru.BUILT).read_text(encoding="utf-8")) == {"golden": NEW, "workvm": NEW}
    assert line(device, "release.cleanup")
    assert stripped(device)[-1] == "release.green phase=all"
    # asked with the release's own command and templates: the tag is the one of the release's `images/`
    (listed,) = device.work_image_lists
    tree = device.base / "releases" / NEW
    assert str(tree / ".venv/bin/python") in listed
    assert f"AGENT_RUNNER_WORKVM_TEMPLATE={tree / 'images' / 'workvm.yaml'}" in listed
    assert listed[-4:] == ["workvm", "image", "list", "--json"]
    device.lines.clear()
    assert main(device, "plan", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep workvm=keep host=keep" in stripped(device)


@pytest.mark.parametrize(
    ("stderr", "images", "rc"),
    [
        # another refusal of the build: the list is not even read
        ("runner.error code=workvm_image_failed name=smoke\n", [work_image_source("current")], 0),
        # the image of the name exists, but the ready one is of other sources (the existing one is not ready)
        (
            "runner.error code=workvm_image_exists\n",
            [work_image_source("outdated", ready="agent-wimg-20261220-ffffffffffff")],
            0,
        ),
        # the image of the name exists, but no image is ready (a build that failed or never registered)
        ("runner.error code=workvm_image_exists\n", [work_image_source("missing")], 0),
        # `current` that names an image of another tag is no proof either
        ("runner.error code=workvm_image_exists\n", [work_image_source("current", ready="agent-wimg-x")], 0),
        # the list cannot be read
        ("runner.error code=workvm_image_exists\n", [], 1),
        ("runner.error code=workvm_image_exists\n", [], 0),
        # the list printed no JSON document, or nothing at all
        ("runner.error code=workvm_image_exists\n", "not json\n", 0),
        ("runner.error code=workvm_image_exists\n", "", 0),
    ],
)
def test_a_failed_work_image_build_stays_red_unless_the_ready_image_is_of_the_release(
    device: FakeDevice, stderr: str, images: list[dict[str, Any]] | str, rc: int
) -> None:
    device.image_rc["workvm"] = 1
    device.image_output["workvm"] = ("", stderr)
    if isinstance(images, str):  # the raw output of the list instead of a document
        device.work_images_text = images
    else:
        device.work_images = images
    device.work_images_rc = rc
    assert main(device, "all", "--commit", NEW) == 4
    assert "release.images.workvm state=failed" in stripped(device)
    assert f"release.images.workvm.output {stderr.strip()}" in device.lines
    assert device.lines[-1] == "release.red phase=all reason=image_workvm_failed exit=4"
    assert json.loads((device.base / ru.BUILT).read_text(encoding="utf-8")) == {"golden": NEW, "workvm": OLD}
    assert not any(found.startswith("release.cleanup") for found in device.lines)
    assert len(device.work_image_lists) == (0 if "workvm_image_exists" not in stderr else 1)


def test_a_host_part_red_after_a_failed_image_build_is_named_on_its_own_line(device: FakeDevice) -> None:
    with_workvms(device)
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 0
    (device.base / ru.WORKVM_INSTALLED).unlink()  # else the switch installed it already
    device.image_rc["image"] = 1
    device.workvm_rc = 1
    assert main(device, "images", "--commit", NEW) == 4
    assert device.lines[-2:] == [
        "release.host state=red reason=workvm_install",
        "release.red phase=images reason=image_golden_failed exit=4",
    ]


def test_a_host_red_of_another_exit_code_after_a_failed_image_build_is_the_red_line(device: FakeDevice) -> None:
    """The golden build fails and, while it ran, `current` was turned to a target that names no release: `host` ends
    red `current_invalid` (exit 1) through the real `active`, and that red - not the build's exit 4 - is the red line
    (`images_and_host`). `current` must break during the build: broken before the run, `plan` is red first."""
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 0
    device.image_rc["image"] = 1

    def break_current() -> None:
        current = device.base / "current"
        current.unlink()
        current.symlink_to(device.base / "not-a-release")

    device.image_side["image"] = break_current
    assert main(device, "images", "--commit", NEW) == ru.EXIT_RED
    assert "release.images.golden state=failed" in stripped(device)
    assert device.lines[-1] == f"release.red phase=images reason=current_invalid exit={ru.EXIT_RED}"
    assert not any(line.startswith("release.host ") for line in device.lines)


def test_mounted_reads_the_device_of_a_path_and_its_parent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert ru.System().mounted(Path("/dev"))  # a file system of its own on Linux and macOS
    assert not ru.mounted(tmp_path)
    assert not ru.mounted(tmp_path / "missing")

    def stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        raise PermissionError(str(self))

    monkeypatch.setattr(Path, "stat", stat)
    with pytest.raises(ru.Red) as raised:
        ru.mounted(tmp_path)
    assert raised.value.reason == "workvm_volume_unreadable"


@pytest.mark.parametrize(
    ("trouble", "reason"),
    [
        ("workvm", "workvm_install"),
        ("record", "workvm-installed_record"),
        ("npm", "claude_install"),
        ("npm_no_effect", "claude_install"),
        ("admin_none", "claude_admin_unknown"),
        ("admin_root", "claude_admin_unknown"),
        ("pin_missing", "claude_pin_unreadable"),
        ("pin_bad", "claude_pin_unreadable"),
    ],
)
def test_a_failed_host_step_is_exit_4_and_the_runner_runs(device: FakeDevice, trouble: str, reason: str) -> None:
    with_workvms(device)
    device.claude = "2.0.9"  # an installed older version: the release moves it to the pin
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 0
    (device.base / ru.WORKVM_INSTALLED).unlink()  # else the switch installed it already
    if trouble == "workvm":
        device.workvm_rc = 1
    elif trouble == "record":
        device.fail[str(device.base / ru.WORKVM_INSTALLED)] = 1  # writing the record of the installation
    elif trouble == "npm":
        device.npm_rc = 1
    elif trouble == "npm_no_effect":
        device.npm_installs = False
    elif trouble == "admin_none":
        device.admin = None
    elif trouble == "admin_root":
        device.admin = "root"
    elif trouble == "pin_missing":
        device.pin_text = ""
    else:
        device.pin_text = json.dumps({"claude_code": "latest; rm"})
    assert main(device, "images", "--commit", NEW) == 4
    assert device.lines[-1] == f"release.red phase=images reason={reason} exit=4"
    assert current(device) == NEW  # the new runner runs
    assert device.started == NEW


# -- the second agent program's login program on the host (owner decision of 2026-12-14) ----------------------------


def program_link(device: FakeDevice) -> Path:
    return device.tools / "bin" / str(ru.PROGRAM)


def remove_program(device: FakeDevice) -> None:
    """A device that never had the second program's login program (each platform device before this release)."""
    shutil.rmtree(device.tools)


@pytest.mark.parametrize(("machine", "build"), [("arm64", "darwin-arm64"), ("x86_64", "darwin-x86-64")])
def test_the_host_gets_the_pinned_program_login_of_its_architecture(
    device: FakeDevice, machine: str, build: str
) -> None:
    """A device of the legacy path (its login browser exists, as for Claude Code) gets the release's pinned build for
    its own system and architecture, checked against the pin's
    SHA-256, root-owned 0755 in a directory named by the digest and linked as `host/bin/codex`; the next release finds
    it current and downloads nothing."""
    with_workvms(device, "")
    remove_program(device)
    device.machine = machine
    (device.tools / "codex-000000000000").mkdir(parents=True)  # an older build: removed
    device.changes = {}  # nothing else of the release changes this device: the plan still names the host
    assert main(device, "all", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep host=do" in stripped(device)
    assert f"release.host workvm=not_installed claude=current program=installed_{PROGRAM_VERSION}" in stripped(device)
    pin = program_pin(build)
    assert device.fetched == [PROGRAM_URLS[build]]
    assert os.readlink(program_link(device)) == str(pin.binary(device.tools))
    assert pin.binary(device.tools).read_bytes() == program_content(build)
    assert stat.S_IMODE(pin.binary(device.tools).stat().st_mode) == 0o755
    assert sorted(path.name for path in device.tools.iterdir()) == ["bin", f"codex-{pin.sha256[:12]}"]
    device.lines.clear()
    assert main(device, "all", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep host=keep" in stripped(device)
    assert main(device, "images", "--commit", NEW) == 0
    assert "release.host workvm=not_installed claude=current program=current" in stripped(device)
    assert device.fetched == [PROGRAM_URLS[build]]


def test_a_device_that_updates_itself_gets_no_other_program_from_github(device: FakeDevice) -> None:
    """KONZEPT E-93 point 11: with `--exact` the second program's login program stays as it is, missing or older; the
    release command brings it to the pin."""
    with_workvms(device, "")
    remove_program(device)
    assert main(device, "all", "--commit", NEW, "--exact") == 0
    assert current(device) == NEW
    assert "program=left" in line(device, "release.host workvm=")
    assert not program_link(device).exists()
    assert device.fetched == []
    device.lines.clear()
    assert main(device, "plan", "--commit", NEW, "--exact") == 0
    assert "host=keep" in line(device, "release.plan ")
    assert main(device, "images", "--commit", NEW) == 0
    assert device.fetched == [PROGRAM_URLS["darwin-arm64"]]
    assert program_link(device).exists()


def test_a_device_that_updates_itself_loads_no_other_branch(device: FakeDevice) -> None:
    """KONZEPT E-93 point 11: without a clone, `--exact` starts an empty one and fetches the release commit alone; the
    release command clones as before."""
    shutil.rmtree(device.base / "repo.git", ignore_errors=True)
    device.known.clear()
    assert main(device, "plan", "--commit", NEW, "--exact") == 0
    git = [call[5:] for call in device.calls if call[5:6] == ["git"]]
    assert ["git", "init", "--bare", "--quiet", str(device.base / "repo.git")] in git
    assert not any("clone" in call for call in git)
    [fetched] = [call for call in git if "fetch" in call]
    assert fetched[-1] == NEW


def test_a_device_that_updates_itself_runs_no_file_of_the_runner_account_as_root(device: FakeDevice) -> None:
    """`workvm install` runs from the update service's own clone, in a directory of root's that goes afterwards."""
    with_workvms(device)
    self_updating(device)
    assert main(device, "all", "--commit", NEW, "--exact") == 0
    [_checked, back, _drained, _stopped, source], [install] = device.sources, device.installs
    assert back[-1] == f"{OLD}:src"  # loaded before the switch, so a way back needs nothing from GitHub
    assert device.checks == [OLD] * 3  # the slots are checked before the switch, after its drain and after the stop
    folder = source[source.index("--work-tree") + 1]
    assert source[source.index("--git-dir") + 1] == str(device.service / "repo.git")
    assert source[-1] == f"{NEW}:src"
    assert Path(folder).is_relative_to(device.service)
    assert install == [sys.executable, "-I", "-c", ru.INSTALL_BOOT, folder, "--runner-account", "runner"]
    assert not any(str(device.base) in word for word in [*source, *install])
    assert not Path(folder).exists()
    assert "workvm=installed" in line(device, "release.host workvm=")


@pytest.mark.parametrize("slots", [25, 3])
@pytest.mark.parametrize("apart", [False, True])
def test_a_release_with_other_slots_installs_them_before_its_runner_starts(
    device: FakeDevice, slots: int, apart: bool
) -> None:
    """2026-12-26: `workvm install` after the new runner's start gave the device other slots than that runner had
    counted, and no work VM started on any device until the next restart."""
    with_workvms(device)
    device.release_slots[NEW] = slots
    for phase in ("prepare", "switch", "images") if apart else ("all",):
        assert main(device, phase, "--commit", NEW) == 0
    assert (device.slots, device.counted) == (slots, slots)
    install = next(i for i, call in enumerate(device.calls) if call[-3:-1] == ["install", "--runner-account"])
    launchd = [(i, call[1]) for i, call in enumerate(device.calls) if call[0] == "launchctl" and "boot" in call[1]]
    assert [step for _, step in launchd] == ["bootout", "bootstrap"]  # one restart alone
    assert launchd[0][0] < install < launchd[1][0]
    assert len(device.installs) == 1
    assert (device.base / ru.WORKVM_INSTALLED).read_text(encoding="utf-8") == NEW
    assert device.proofs == [NEW] * (2 if apart else 1)


def test_other_slots_beside_a_runner_that_runs_on_restart_it(device: FakeDevice) -> None:
    """The release again after its record was lost: the installation runs beside the runner."""
    with_workvms(device)
    assert main(device, "all", "--commit", NEW) == 0
    device.bootouts.clear()
    device.resumed.clear()
    (device.base / ru.WORKVM_INSTALLED).unlink()
    assert main(device, "images", "--commit", NEW) == 0
    assert device.bootouts == []  # the same slots: the runner runs on
    (device.base / ru.WORKVM_INSTALLED).unlink()
    device.release_slots[NEW] = 25
    assert main(device, "images", "--commit", NEW) == 0
    assert (device.counted, device.slots, len(device.bootouts), device.resumed) == (25, 25, 1, [NEW])
    assert f"release.restart commit={NEW[:12]} drain=drained state=running" in stripped(device)


@pytest.mark.parametrize(
    ("trouble", "reason", "code"),
    [("drain", "runner_operations_unreadable", 4), ("start", "bootstrap", 3), ("connection", "restart_unhealthy", 3)],
)
def test_a_restart_for_other_slots_that_fails_is_red(device: FakeDevice, trouble: str, reason: str, code: int) -> None:
    with_workvms(device)
    assert main(device, "all", "--commit", NEW) == 0
    (device.base / ru.WORKVM_INSTALLED).unlink()
    device.release_slots[NEW] = 25
    if trouble == "drain":
        device.drain_text = "not json\n"
    elif trouble == "start":
        device.fail["bootstrap"] = 5
    else:
        device.healthy[NEW] = False
    assert main(device, "images", "--commit", NEW) == code
    assert device.lines[-1] == f"release.red phase=images reason={reason} exit={code}"
    assert device.proofs == [NEW]  # of the first run alone


def test_the_way_back_installs_the_slots_of_the_previous_release(device: FakeDevice) -> None:
    with_workvms(device)
    device.release_slots[NEW] = 25
    device.healthy[NEW] = False
    assert main(device, "all", "--commit", NEW) == 2
    assert (current(device), device.started, device.slots, device.counted) == (OLD, OLD, 6, 6)
    assert (device.base / ru.WORKVM_INSTALLED).read_text(encoding="utf-8") == OLD


def test_an_account_made_anew_restarts_the_runner_as_well(device: FakeDevice) -> None:
    """The number of slots is the same, and the boundary still names the UID of the account that is gone."""
    with_workvms(device)
    assert main(device, "all", "--commit", NEW) == 0
    (device.base / ru.WORKVM_INSTALLED).unlink()
    device.bootouts.clear()
    device.beside.clear()
    device.created = 1
    assert main(device, "images", "--commit", NEW) == 0
    assert (len(device.bootouts), device.beside) == (1, [False])


@pytest.mark.parametrize("phase", ["all", "images"])
def test_fewer_slots_wait_until_no_work_vm_runs_at_all(device: FakeDevice, phase: str) -> None:
    """The installation could fail before it changed anything, and the runner that starts counts the fewer slots all the
    same: beside the old boundary it would end the work VM in a slot that stays."""
    with_workvms(device)
    if phase == "images":
        assert main(device, "all", "--commit", NEW) == 0
        (device.base / ru.WORKVM_INSTALLED).unlink()
    device.bootouts.clear()
    device.installs.clear()
    device.release_slots[NEW] = 3
    device.workvm_rc, device.vms = 1, {1}
    code = 4 if phase == "images" else 1
    assert main(device, phase, "--commit", NEW) == code
    assert device.lines[-1] == f"release.red phase={phase} reason=workvm_slots_busy exit={code}"
    assert (device.ended, device.vms, device.loaded, device.bootouts, device.installs) == (set(), {1}, True, [], [])


@pytest.mark.parametrize("phase", ["all", "images"])
@pytest.mark.parametrize("unknown", [False, True])
def test_no_runner_starts_that_would_end_a_work_vm(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch, phase: str, unknown: bool
) -> None:
    """The work VM started after the last look and before the stop; and a look without an answer is asked again.
    The runner stays stopped until a person looked, whoever comes next."""
    with_workvms(device)
    if phase == "images":
        assert main(device, "all", "--commit", NEW) == 0
        (device.base / ru.WORKVM_INSTALLED).unlink()
    device.release_slots[NEW] = 3
    device.starts.clear()
    device.installs.clear()
    launchctl, look = device.launchctl, device.look_at_slots
    answers: list[int] = []

    def stops(args: list[str]) -> Any:
        if args[0] == "bootout" and unknown:
            answers.append(1)
        elif args[0] == "bootout":
            device.vms = {1}
        return launchctl(args)

    def looks(argv: list[str]) -> Any:
        return ru.Done(answers.pop(), "", "runner.error code=workvm_slots_busy name=unknown") if answers else look(argv)

    device.launchctl = stops  # type: ignore[method-assign]
    device.look_at_slots = looks  # type: ignore[method-assign]
    assert main(device, phase, "--commit", NEW) == (0 if unknown else 3)
    assert device.ended == set()
    if unknown:
        assert (device.slots, device.counted) == (3, 3)
        assert not (device.base / ru.SWITCH_PENDING).exists()
        return
    assert device.lines[-1] == f"release.red phase={phase} reason=workvm_slots_busy exit=3"
    service_looks(device, monkeypatch)
    assert main(device, "all", "--commit", OTHER) == 3
    assert device.lines[-1] == "release.red phase=all reason=switch_unfinished exit=3"
    assert (device.vms, device.loaded, device.starts, device.installs) == ({1}, False, [], [])


@pytest.mark.parametrize("vms", [set(), {1}])
@pytest.mark.parametrize("case", [("images", [], 3), ("all", [], 3), ("all", ["--exact"], 3), ("images", [], 25)])
def test_a_stop_nobody_confirmed_starts_no_runner_that_would_end_a_work_vm(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch, vms: set[int], case: tuple[str, list[str], int]
) -> None:
    """The work VM started right before the stop, and launchd ends the runner but never says so. With fewer slots the
    runner stays stopped until a person looked; with more, or without a work VM, a start ends nothing, so the old one
    runs again."""
    with_workvms(device)
    self_updating(device)
    phase, options, slots = case
    if phase == "images":
        assert main(device, "all", "--commit", NEW) == 0
        (device.base / ru.WORKVM_INSTALLED).unlink()
    device.release_slots[NEW] = slots
    device.starts.clear()
    device.installs.clear()
    launchctl, silent = device.launchctl, [False]

    def answers(args: list[str]) -> Any:
        if args[0] == "bootout" and args[-1].endswith(ru.LABEL):
            device.vms, silent[0] = set(vms), True
        done = launchctl(args)
        return ru.Done(ru.TIMED_OUT) if args[0] == "print" and silent[0] else done

    device.launchctl = answers  # type: ignore[method-assign]
    if options and vms:  # a device that updates itself asks its own check, the third time once the runner stopped
        device.check_from, device.check_rc = 3, 1
        device.check_stderr = "runner.error code=workvm_slots_busy name=wvm01\n"
    runs = slots > 3 or not vms
    reason = "daemon_did_not_stop" if runs else "workvm_slots_busy"
    assert main(device, phase, "--commit", NEW, *options) == 3
    assert device.lines[-1] == f"release.red phase={phase} reason={reason} exit=3"
    silent[0] = False
    service_looks(device, monkeypatch)
    assert (device.ended, device.vms, device.loaded, device.installs) == (set(), vms, runs, [])
    assert (device.base / ru.SWITCH_PENDING).exists() is not runs


@pytest.mark.parametrize("vms", [set(), {1}])
def test_a_restart_beside_a_half_changed_boundary_ends_no_work_vm(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch, vms: set[int]
) -> None:
    """More slots, and the installation failed between the wrapper and the boundary. The update service that looks
    at the runner afterwards starts none beside it either."""
    with_workvms(device)
    assert main(device, "all", "--commit", NEW) == 0
    (device.base / ru.WORKVM_INSTALLED).unlink()
    device.release_slots[NEW] = 25
    device.workvm_rc, device.breaks, device.vms = 1, True, set(vms)
    reason, code = ("workvm_slots_busy", 3) if vms else ("workvm_install", 4)
    assert main(device, "images", "--commit", NEW) == code
    assert device.lines[-1] == f"release.red phase=images reason={reason} exit={code}"
    service_looks(device, monkeypatch)
    assert (device.ended, device.vms, device.loaded) == (set(), vms, not vms)
    assert (device.base / ru.SWITCH_PENDING).exists() is bool(vms)


@pytest.mark.parametrize("vms", [set(), {1}])
@pytest.mark.parametrize("case", [(25, []), (6, []), (6, ["--exact"])])
def test_a_way_back_beside_a_boundary_of_the_new_release_ends_no_work_vm(
    device: FakeDevice, vms: set[int], case: tuple[int, list[str]]
) -> None:
    """The new release installed its boundary, also one of the same slots, and did not connect; the previous one's
    installation fails, so nobody knows which of the two is loaded."""
    with_workvms(device)
    slots, exact = case
    self_updating(device)
    device.release_slots[NEW] = slots
    device.healthy[NEW] = False
    device.workvm_rcs, device.vms = [0, 1], set(vms)
    assert main(device, "all", "--commit", NEW, *exact) == 3
    reason = "workvm_slots_busy" if vms else "way_back_workvm"
    assert device.lines[-1] == f"release.red phase=all reason={reason} exit=3"
    assert (device.ended, device.vms, device.loaded) == (set(), vms, not vms)


@pytest.mark.parametrize(("phase", "options"), [("images", []), ("all", []), ("all", ["--exact"])])
def test_no_runner_stops_for_an_installation_without_the_record(
    device: FakeDevice, phase: str, options: list[str]
) -> None:
    """It says before the stop that only a person starts the runner; when it cannot be written the runner runs on."""
    with_workvms(device)
    self_updating(device)
    if phase == "images":
        assert main(device, "all", "--commit", NEW) == 0
        (device.base / ru.WORKVM_INSTALLED).unlink()
    device.release_slots[NEW] = 25
    stops, ran, launchctl = len(device.bootouts), device.started, device.launchctl
    recorded: list[bool] = []

    def looks(args: list[str]) -> Any:
        if args[0] == "bootout" and args[-1].endswith(ru.LABEL):
            recorded.append((device.base / ru.SWITCH_PENDING).exists())
        return launchctl(args)

    device.launchctl = looks  # type: ignore[method-assign]
    device.fail[str(device.base / ru.SWITCH_PENDING)] = 1
    code = 4 if phase == "images" else 1
    assert main(device, phase, "--commit", NEW, *options) == code
    assert device.lines[-1] == f"release.red phase={phase} reason=switch_record exit={code}"
    assert (device.loaded, device.started, len(device.bootouts)) == (True, ran, stops)
    assert main(device, phase, "--commit", NEW, *options) == 0
    assert recorded == [True]
    assert not (device.base / ru.SWITCH_PENDING).exists()


@pytest.mark.parametrize("after", [2, 3])
def test_no_runner_of_an_update_of_the_device_itself_starts_that_would_end_a_work_vm(
    device: FakeDevice, after: int
) -> None:
    """The settings shrank and a work VM started: found after the drain, or only once the runner stopped. The service
    starts a stopped runner again, except beside the record of an unfinished switch."""
    with_workvms(device)
    self_updating(device)
    device.check_from, device.check_rc = after, 1
    device.check_stderr = "runner.error code=workvm_slots_busy name=wvm01\n"
    code = 1 if after == 2 else 3
    assert main(device, "all", "--commit", NEW, "--exact") == code
    assert device.lines[-1] == f"release.red phase=all reason=workvm_slots_busy exit={code}"
    assert (device.loaded, device.starts, device.installs) == (after == 2, [], [])
    assert (device.base / ru.SWITCH_PENDING).exists() is (after == 3)
    assert current(device) == OLD


def test_a_way_back_runs_only_the_installation_root_noted(device: FakeDevice) -> None:
    """`current` is the runner account's link: moved to another commit, or without root's note, no update of the device
    itself begins, and none runs that commit's code as root."""
    with_workvms(device)
    device.service.mkdir()
    note = device.service / ru.INSTALLATION
    for text in (None, "", f"{OLD}\n", f"{OLD} {OTHER}\n", f"{OTHER} {OTHER}\n", f"x {OLD}\n"):
        if text is not None:
            note.write_text(text, encoding="ascii")
        assert main(device, "all", "--commit", NEW, "--exact") == 1
        assert device.lines[-1] == "release.red phase=all reason=way_back_unapproved exit=1"
    note.write_text(f"{OLD} {OLD}\n", encoding="ascii")
    note.chmod(0o666)  # anyone may have written it
    assert main(device, "all", "--commit", NEW, "--exact") == 1
    assert (current(device), device.bootouts, device.installs) == (OLD, [], [])
    assert not any(source[-1] == f"{OTHER}:src" for source in device.sources)
    note.chmod(0o644)
    assert main(device, "all", "--commit", NEW, "--exact") == 0
    assert note.read_text(encoding="ascii") == f"{NEW} {NEW}\n"


def test_a_release_command_notes_the_installation_beside_the_update_service(mac: FakeDevice) -> None:
    """Also for a release that keeps the runner: the way back takes the installation of the release a person named. A
    missing note is work for the next release command."""
    note = mac.service / ru.INSTALLATION
    assert main(mac, "all", "--commit", NEW) == 0
    assert note.read_text(encoding="ascii") == f"{NEW} {NEW}\n"
    mac.changes = {"runner": False, "golden": True, "workvm": False}
    assert main(mac, "all", "--commit", OTHER) == 0
    assert note.read_text(encoding="ascii") == f"{OTHER} {NEW}\n"
    note.unlink()
    mac.lines.clear()
    assert main(mac, "plan", "--commit", OTHER) == 0
    assert "host=do" in line(mac, "release.plan ")
    assert main(mac, "images", "--commit", OTHER) == 0
    assert note.read_text(encoding="ascii") == f"{OTHER} {NEW}\n"
    mac.healthy["e" * 40] = False
    assert main(mac, "all", "--commit", "e" * 40, "--exact") == 2
    assert mac.sources[-1][-1] == f"{OTHER}:src"  # the way back
    assert note.read_text(encoding="ascii") == f"{OTHER} {NEW}\n"


def test_the_note_of_an_installation_that_cannot_be_written_is_exit_4(mac: FakeDevice) -> None:
    assert main(mac, "all", "--commit", NEW) == 0
    (mac.service / ru.INSTALLATION).unlink()
    (mac.service / ru.INSTALLATION).mkdir()
    assert main(mac, "all", "--commit", OTHER) == 4
    assert mac.lines[-1] == "release.red phase=all reason=installation_record exit=4"
    assert (current(mac), mac.loaded) == (OTHER, True)


@pytest.mark.parametrize("vms", [set(), {1}])
def test_a_switch_with_fewer_slots_by_the_settings_installs_them(device: FakeDevice, vms: set[int]) -> None:
    """The installation's code did not change, but the runner that starts counts the fewer slots."""
    with_workvms(device)
    device.changes = {"runner": True}
    device.release_slots = {OLD: 3, NEW: 3}  # a larger memory reserve on disk
    device.vms = set(vms)
    assert main(device, "all", "--commit", NEW) == (1 if vms else 0)
    assert (device.ended, device.vms, device.loaded) == (set(), vms, True)
    if vms:
        assert device.lines[-1] == "release.red phase=all reason=workvm_slots_busy exit=1"
        assert (current(device), device.bootouts) == (OLD, [])
        return
    assert (device.beside, device.slots, device.counted) == ([False], 3, 3)
    device.release_slots[OTHER] = 3
    assert main(device, "all", "--commit", OTHER) == 0
    assert len(device.installs) == 1  # as many as installed: nothing to install


def test_a_deleted_slot_account_leaves_the_runner_running(device: FakeDevice) -> None:
    """It looks like a lookup that failed, so no release ends a work VM for it; a person runs `workvm install`."""
    with_workvms(device)
    assert main(device, "all", "--commit", NEW) == 0
    (device.base / ru.WORKVM_INSTALLED).unlink()
    device.bootouts.clear()
    device.created, device.deleted = 1, True
    assert main(device, "images", "--commit", NEW) == 4
    assert device.lines[-1] == "release.red phase=images reason=workvm_slots_busy exit=4"
    assert (device.loaded, device.bootouts) == (True, [])


@pytest.mark.parametrize("trouble", ["start", "text"])
@pytest.mark.parametrize("words", [("idle", "--from"), ("install", "--runner-account")])
def test_a_command_without_an_answer_leaves_no_runner_stopped(
    device: FakeDevice, trouble: str, words: tuple[str, str]
) -> None:
    """The runner is stopped when the process of the next command cannot start, or prints what is no text."""
    with_workvms(device)
    assert main(device, "all", "--commit", NEW) == 0
    (device.base / ru.WORKVM_INSTALLED).unlink()
    device.release_slots[NEW] = 25
    device.lines.clear()
    probe = device.probe
    broken = ["/nonexistent/program"] if trouble == "start" else ["/bin/sh", "-c", "printf '\\377'; exit 1"]

    def fails(argv: Sequence[str], timeout: float) -> Any:
        return ru._probe(broken, 10) if not device.loaded and tuple(argv[-3:-1]) == words else probe(argv, timeout)

    device.probe = fails  # type: ignore[method-assign]
    assert main(device, "images", "--commit", NEW) == 4
    reason = "workvm_slots_busy" if "idle" in words else "workvm_install"
    assert device.lines[-1] == f"release.red phase=images reason={reason} exit=4"
    assert (device.loaded, device.started) == (True, NEW)


def test_an_unexpected_fault_beside_a_stopped_runner_is_exit_3(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_workvms(device)
    assert main(device, "all", "--commit", NEW) == 0
    (device.base / ru.WORKVM_INSTALLED).unlink()
    device.release_slots[NEW] = 25

    def crash(*_args: object) -> None:
        raise KeyError("x")

    monkeypatch.setattr(ru, "release_workvm", crash)
    assert main(device, "images", "--commit", NEW) == 3
    assert device.lines[-1] == "release.red phase=images reason=unexpected_KeyError exit=3"
    assert (device.base / ru.SWITCH_PENDING).exists()  # nobody knows how far the installation came


@pytest.mark.parametrize("run", [ru._run, lambda argv: ru._probe(argv, 10)])
def test_a_command_that_cannot_start_or_prints_no_text_is_no_fault(run: Callable[[list[str]], Any]) -> None:
    assert run(["/nonexistent/program"]).returncode == ru.TIMED_OUT
    done = run(["/bin/sh", "-c", "printf 'a\\377b'"])
    assert (done.returncode, done.stdout) == (0, "a\ufffdb")


def test_an_update_of_the_device_itself_installs_before_its_runner_starts(mac: FakeDevice) -> None:
    """A new runner beside the boundary of the release before would end the work VMs that run, also with the same
    slots; and the way back installs the previous part before the previous runner starts."""
    with_workvms(mac)
    self_updating(mac)
    assert main(mac, "all", "--commit", NEW, "--exact") == 0
    assert (mac.beside, len(mac.installs)) == ([False], 1)
    mac.beside.clear()
    mac.sources.clear()
    mac.healthy[OTHER] = False
    assert main(mac, "all", "--commit", OTHER, "--exact") == 2
    assert mac.beside == [False, False]
    assert [source[-1][:1] for source in mac.sources][-2:] == ["c", "b"]
    assert (current(mac), mac.started) == (NEW, NEW)


def test_an_installation_that_fails_before_the_start_goes_back(device: FakeDevice) -> None:
    """Also the previous release's installation fails here: its runner runs, but nobody knows its boundary."""
    with_workvms(device)
    device.workvm_rc, device.workvm_stderr = 1, "runner.error code=workvm_sudoers_invalid\n"
    assert main(device, "all", "--commit", NEW) == 3
    assert "release.host workvm_install_output runner.error code=workvm_sudoers_invalid" in device.lines
    assert device.lines[-1] == "release.red phase=all reason=way_back_workvm exit=3"
    assert (current(device), device.started, device.loaded) == (OLD, OLD, True)


@pytest.mark.parametrize("exact", [[], ["--exact"]])
@pytest.mark.parametrize("cause", [*sorted(ru.PROOF_CAUSES), "other", "unreadable"])
def test_a_device_whose_runner_starts_no_work_vm_stops_the_release(
    mac: FakeDevice, cause: str, exact: list[str]
) -> None:
    """The runner is healthy and connected, as on 2026-12-26; the release must not go to the next device."""
    with_workvms(mac)
    self_updating(mac)
    mac.unproven = cause
    if cause == "unreadable":
        mac.proof_text = "not json\n"
    assert main(mac, "all", "--commit", NEW, *exact) == 4
    shown = cause if cause in ru.PROOF_CAUSES else "unanswered"
    assert mac.lines[-1] == f"release.red phase=all reason=workvm_proof_{shown} exit=4"
    assert (current(mac), mac.proofs) == (NEW, [NEW])
    mac.unproven = mac.proof_text = None
    assert main(mac, "all", "--commit", NEW, "--exact") == 0


def test_the_switch_alone_proves_the_work_vms_before_the_next_device(device: FakeDevice) -> None:
    """The release command switches every device before the first `images`: the first one's proof cannot wait for it."""
    with_workvms(device)
    device.unproven = "boundary"
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 4
    assert device.lines[-1] == "release.red phase=switch reason=workvm_proof_boundary exit=4"
    assert (current(device), device.proofs) == (NEW, [NEW])  # the switch itself was green: no way back
    assert main(device, "switch", "--commit", NEW) == 4  # nor does the release again pass it by
    device.unproven = None
    assert main(device, "switch", "--commit", NEW) == 0
    assert "release.proof workvm=proven" in stripped(device)


def test_test_runs_that_hold_the_room_of_the_proof_stop_no_release(device: FakeDevice) -> None:
    """Test runs outlive the restart (ADR-3021): a device full of them has no fault, and the release goes on. Nothing
    is proven then, so the next plan asks for the proof again."""
    with_workvms(device)
    device.unproven = "test_runs"
    assert main(device, "all", "--commit", NEW) == 0
    assert "release.proof workvm=occupied" in stripped(device)
    assert (current(device), device.proofs) == (NEW, [NEW])
    assert (device.base / ru.UNPROVEN).exists()
    device.unproven = None
    assert main(device, "switch", "--commit", NEW) == 0
    assert "release.proof workvm=proven" in stripped(device)
    assert not (device.base / ru.UNPROVEN).exists()


def test_a_proof_on_its_own_that_fails_is_owed_as_well(device: FakeDevice) -> None:
    """`current` was the release and nothing was left to do; the next plan must not pass the device by."""
    with_workvms(device)
    device.changes = {"runner": True}
    assert main(device, "all", "--commit", NEW) == 0
    device.unproven = "boundary"
    assert main(device, "switch", "--commit", NEW) == 4
    device.lines.clear()
    assert main(device, "plan", "--commit", NEW) == 0
    assert "host=do" in line(device, "release.plan ")


def test_a_boundary_the_running_runner_does_not_know_is_found(mac: FakeDevice) -> None:
    """Installed by hand without the restart: the files on the disk are right, only the daemon knows better."""
    with_workvms(mac)
    assert main(mac, "all", "--commit", NEW) == 0
    mac.install_slots(25)
    assert main(mac, "all", "--commit", NEW, "--exact") == 4
    assert mac.lines[-1] == "release.red phase=all reason=workvm_proof_boundary exit=4"


def test_a_release_from_before_the_proof_and_a_device_without_work_vms_prove_nothing(device: FakeDevice) -> None:
    with_workvms(device, "")
    assert main(device, "all", "--commit", NEW) == 0
    assert device.proofs == []
    with_workvms(device)
    device.unknown_to.add(NEW)
    assert main(device, "images", "--commit", NEW) == 0
    assert "release.proof workvm=unsupported" in stripped(device)
    assert device.proofs == []


def test_a_damaged_release_is_no_older_one(device: FakeDevice) -> None:
    """The commit has the proof and its directory lost it: the command cannot answer, and nothing passes for proven."""
    with_workvms(device)
    device.proof_text = ""
    assert main(device, "prepare", "--commit", NEW) == 0
    (device.base / "releases" / NEW / ru.PROOF_MODULE).unlink()
    assert main(device, "switch", "--commit", NEW) == 4
    assert device.lines[-1] == "release.red phase=switch reason=workvm_proof_unanswered exit=4"
    device.fail["ls-tree"] = 128
    assert main(device, "switch", "--commit", NEW) == 4
    assert device.lines[-1] == "release.red phase=switch reason=release_unreadable exit=4"


def test_a_proof_that_failed_stays_owed_in_every_later_run(device: FakeDevice) -> None:
    """The switch was green, so nothing else is left to do: a plain run again would have passed the device by."""
    with_workvms(device)
    device.changes = {"runner": True}
    device.unproven = "start"
    assert main(device, "all", "--commit", NEW) == 4
    device.lines.clear()
    assert main(device, "plan", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep workvm=keep host=do" in stripped(device)
    assert main(device, "all", "--commit", NEW) == 4
    assert device.lines[-1] == "release.red phase=all reason=workvm_proof_start exit=4"
    device.unproven = None
    assert main(device, "all", "--commit", NEW) == 0
    assert device.proofs == [NEW] * 3
    device.lines.clear()
    assert main(device, "plan", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep workvm=keep host=keep" in stripped(device)


def test_a_device_whose_slot_volume_is_away_does_not_pass_for_one_without_work_vms(device: FakeDevice) -> None:
    with_workvms(device, "")
    device.install_slots(6)
    device.unproven = "volume"
    assert main(device, "all", "--commit", NEW) == 4
    assert device.lines[-1] == "release.red phase=all reason=workvm_proof_volume exit=4"


@pytest.mark.parametrize(
    ("drain", "takes", "reason", "tried"),
    [
        (895.0, 285.0, "workvm_install", True),  # the installation gets only what the drain left
        (895.0, 100.0, "unhealthy", True),  # in time: the new runner starts
        (1025.0, 1.0, "switch_out_of_time", False),
    ],
)
def test_no_new_runner_starts_without_time_to_prove_and_to_stop_it(
    device: FakeDevice, drain: float, takes: float, reason: str, tried: bool
) -> None:
    """A slow drain and a slow installation: a runner started after them would have run the held operations when the
    marker expired, and a way back could run them once more."""
    with_workvms(device)
    conf = device.base.parent / "release.conf"
    text = conf.read_text(encoding="utf-8").replace("HEALTH_TIMEOUT_S=20", "HEALTH_TIMEOUT_S=60\nDRAIN_WAIT_S=900")
    conf.write_text(text, encoding="utf-8")
    device.drain_takes, device.install_takes, device.healthy[NEW] = drain, takes, False
    began = device.now
    assert main(device, "all", "--commit", NEW) == 2
    assert device.lines[-1] == f"release.red phase=all reason={reason} exit=2"
    assert device.starts == ([NEW, OLD] if reason == "unhealthy" else [OLD])
    assert (len(device.installs) > 0) == tried
    assert (current(device), device.started, device.slots, device.resumed) == (OLD, OLD, 6, [OLD])
    if reason == "unhealthy":
        assert device.bootouts[1] - began < ru.MAX_DRAIN_S  # stopped while the marker held


def test_a_failed_link_reinstalls_no_slots(device: FakeDevice) -> None:
    """No installation began, so there is none to take back."""
    with_workvms(device)
    device.vms = {5}
    assert main(device, "prepare", "--commit", NEW) == 0
    device.fail[str(device.base / "current")] = 1
    assert main(device, "switch", "--commit", NEW) == 2
    assert device.lines[-1] == "release.red phase=switch reason=link exit=2"
    assert (current(device), device.installs, device.ended) == (OLD, [], set())


@pytest.mark.parametrize("case", [(3, 6, False), (6, 3, False), (3, 6, True)])
def test_an_installation_that_would_end_a_work_vm_does_not_begin(
    device: FakeDevice, case: tuple[int, int, bool]
) -> None:
    """Each case: the slots of the new release and of the previous one, which the way back would install, and whether
    the work VM started only during the drain."""
    new, old, late = case
    with_workvms(device)
    device.release_slots = {NEW: new, OLD: old}
    runner = device.runner

    def drains(argv: list[str]) -> Any:
        if argv[-4:-2] == ["drain", "--wait"]:
            device.vms = {5}
        return runner(argv)

    if late:
        device.runner = drains  # type: ignore[method-assign]
    else:
        device.vms = {5}
    assert main(device, "all", "--commit", NEW) == 1
    assert device.lines[-1] == "release.red phase=all reason=workvm_slots_busy exit=1"
    assert "release.host workvm_idle_output runner.error code=workvm_slots_busy name=wvm05" in device.lines
    assert (current(device), device.started, device.loaded) == (OLD, OLD, True)
    assert (device.installs, device.ended, device.bootouts) == ([], set(), [])
    device.vms = set()
    device.runner = runner  # type: ignore[method-assign]
    assert main(device, "all", "--commit", NEW) == 0
    assert (device.slots, device.counted) == (new, new)


def test_the_way_back_ends_no_work_vm_the_new_runner_started(device: FakeDevice) -> None:
    with_workvms(device)
    device.release_slots[NEW] = 25
    device.healthy[NEW] = False
    launchctl = device.launchctl

    def starts(args: list[str]) -> Any:
        if args[0] == "bootstrap":
            device.vms = {20}
        return launchctl(args)

    device.launchctl = starts  # type: ignore[method-assign]
    assert main(device, "all", "--commit", NEW) == 3
    assert device.lines[-1] == "release.red phase=all reason=workvm_slots_busy exit=3"
    assert (device.ended, device.loaded, device.starts) == (set(), False, [NEW])
    assert (device.base / ru.SWITCH_PENDING).exists()  # a person looks first


@pytest.mark.parametrize("text", ["", "{}\n", document(True), "not json\n"])
def test_a_plan_without_a_number_of_slots_changes_nothing(device: FakeDevice, text: str) -> None:
    with_workvms(device)
    device.slots_text = text
    assert main(device, "all", "--commit", NEW) == 1
    assert device.lines[-1] == "release.red phase=all reason=workvm_slots_unknown exit=1"
    assert (current(device), device.bootouts, device.installs) == (OLD, [], [])


@pytest.mark.parametrize("trouble", [None, "installation", "work VM"])
def test_no_runner_runs_while_its_slots_change(device: FakeDevice, trouble: str | None) -> None:
    """A runner that saw other slots than it counted would end every work VM in its next look at the boundary."""
    with_workvms(device)
    assert main(device, "all", "--commit", NEW) == 0
    (device.base / ru.WORKVM_INSTALLED).unlink()
    device.beside.clear()
    device.release_slots[NEW] = 3
    device.workvm_rc = 1 if trouble == "installation" else 0
    device.vms = {5} if trouble == "work VM" else set()
    code = main(device, "images", "--commit", NEW)
    assert device.ended == set()
    assert (device.loaded, device.started) == (True, NEW)
    if trouble is None:
        assert (code, device.slots, device.beside) == (0, 3, [False])
        return
    reason = "workvm_install" if trouble == "installation" else "workvm_slots_busy"
    assert (code, device.lines[-1]) == (4, f"release.red phase=images reason={reason} exit=4")
    assert device.beside == ([False] if trouble == "installation" else [])
    device.workvm_rc, device.vms = 0, set()
    assert main(device, "images", "--commit", NEW) == 0  # the next run does what is left
    assert (device.slots, device.counted, device.beside[-1]) == (3, 3, False)


def test_an_update_of_the_device_itself_installs_before_the_long_builds(mac: FakeDevice) -> None:
    with_workvms(mac)
    self_updating(mac)
    seen: list[int] = []
    mac.image_side["image"] = lambda: seen.append(len(mac.installs))
    assert main(mac, "all", "--commit", NEW, "--exact") == 0
    assert (seen, len(mac.installs)) == ([1], 1)


def test_what_the_script_reads_of_the_runner_is_what_the_runner_has() -> None:
    from agent_runner.workvm import accounts, proof  # noqa: PLC0415

    assert str(ru.WORKVM_WRAPPER) == accounts.WRAPPER_PATH
    text = accounts.wrapper_script({"agent-wvm00": 601, "agent-wvm01": 602})
    assert set(ru.WORKVM_SLOT.findall(text)) == {("601", "agent-wvm00"), ("602", "agent-wvm01")}
    assert frozenset(proof.CAUSES) == ru.PROOF_CAUSES
    assert ru.PROOF_S > proof.WAIT_S
    assert (ROOT / ru.PROOF_MODULE).is_file()


@pytest.mark.parametrize("code", ["workvm_slots_busy name=wvm02", "workvm_sudoers_invalid"])
def test_an_installation_that_would_end_a_running_vm_names_that(device: FakeDevice, code: str) -> None:
    """One that refused changed nothing, so the way back installs nothing; one that failed may have changed something,
    and here the previous one's fails as well."""
    with_workvms(device)
    self_updating(device)
    device.workvm_rc, device.workvm_stderr = 1, f"runner.error code={code}\n"
    reason, ends, installs = ("workvm_slots_busy", 2, 1) if "busy" in code else ("way_back_workvm", 3, 2)
    assert main(device, "all", "--commit", NEW, "--exact") == ends
    assert device.lines[-1] == f"release.red phase=all reason={reason} exit={ends}"
    assert f"release.host workvm_install_output runner.error code={code}" in device.lines
    assert (current(device), device.started, len(device.installs)) == (OLD, OLD, installs)


@pytest.mark.parametrize("code", ["workvm_slots_busy name=wvm00", "workvm_slots_self name=WORKVM_SLOTS_SELF"])
def test_a_switch_that_would_end_a_running_vm_does_not_begin(mac: FakeDevice, code: str) -> None:
    """The settings on disk give the device other slots than its boundary serves (ADR-1821 section 14)."""
    assert main(mac, "all", "--commit", NEW) == 0
    mac.bootouts.clear()
    mac.check_rc, mac.check_stderr = 1, f"runner.error code={code}\n"
    assert main(mac, "all", "--commit", OTHER, "--exact") == 1
    reason = "workvm_slots_busy" if "busy" in code else "workvm_check"
    assert mac.lines[-1] == f"release.red phase=all reason={reason} exit=1"
    assert f"release.host workvm_check_output runner.error code={code}" in mac.lines
    assert (current(mac), mac.bootouts, mac.checks) == (NEW, [], [NEW])
    assert (mac.service / "floor").read_text(encoding="ascii") == NEW


def test_a_vm_started_during_the_drain_stops_the_switch(mac: FakeDevice) -> None:
    """The operation the drain waited for started it, after the first look at the slots."""
    assert main(mac, "all", "--commit", NEW) == 0
    mac.bootouts.clear()
    mac.resumed.clear()
    mac.installs.clear()
    mac.check_from, mac.check_rc = 2, 1
    mac.check_stderr = "runner.error code=workvm_slots_busy name=wvm00\n"
    assert main(mac, "all", "--commit", OTHER, "--exact") == 1
    assert mac.lines[-1] == "release.red phase=all reason=workvm_slots_busy exit=1"
    assert mac.checks == [NEW, NEW]
    assert (current(mac), mac.loaded, mac.bootouts, mac.installs) == (NEW, True, [], [])
    assert mac.resumed == [NEW]  # the old runner executes again
    assert not (mac.base / ru.SWITCH_PENDING).exists()


def test_a_way_back_before_the_lock_is_not_undone(mac: FakeDevice) -> None:
    """A person went back to an older release after the update service's last check and before this run took the lock.
    The older release is an ancestor of the approved one, so only the note the service saw tells them apart."""
    assert main(mac, "all", "--commit", NEW) == 0
    mac.bootouts.clear()
    assert main(mac, "all", "--commit", OTHER, "--exact", "--floor", "e" * 40) == 1
    assert mac.lines[-1] == "release.red phase=all reason=busy exit=1"
    assert (current(mac), mac.bootouts, (mac.service / "floor").read_text(encoding="ascii")) == (NEW, [], NEW)
    assert main(mac, "all", "--commit", OTHER, "--exact", "--floor", "none") == 64
    assert main(mac, "all", "--commit", OTHER, "--exact", "--floor", NEW) == 0
    assert (mac.service / "floor").read_text(encoding="ascii") == OTHER
    assert main(mac, "all", "--commit", OTHER, "--exact", "--floor", NEW) == 0  # its own note is no other run


def test_the_clock_counts_the_time_a_device_sleeps_and_is_the_one_of_the_service() -> None:
    """macOS leaves the sleep out of `time.monotonic`, and the hub's limits do not wait for a device that sleeps."""
    first = time.clock_gettime(time.CLOCK_MONOTONIC_RAW)
    assert first <= ru.System().clock() <= time.clock_gettime(time.CLOCK_MONOTONIC_RAW)


def test_a_release_the_runner_already_runs_installs_no_other_slots(mac: FakeDevice) -> None:
    """An operator installed the release before the rollout ordered it: the runner is not restarted, so it would not
    know the boundary of another number of slots. A release command does as before."""
    assert main(mac, "all", "--commit", NEW) == 0
    assert mac.checks == []
    mac.bootouts.clear()
    mac.installs.clear()
    mac.check_rc, mac.check_stderr = 1, "runner.error code=workvm_slots_changed name=wvm02\n"
    assert main(mac, "all", "--commit", NEW, "--exact") == 1
    assert mac.lines[-1] == "release.red phase=all reason=workvm_slots_changed exit=1"
    assert (mac.checks, mac.installs, mac.bootouts) == ([f"{NEW}-running"], [], [])
    mac.check_rc = 0
    assert main(mac, "all", "--commit", NEW, "--exact") == 0
    assert (len(mac.installs), mac.bootouts) == (1, [])


def test_the_clone_of_the_runner_account_decides_nothing_root_does(mac: FakeDevice) -> None:
    """A device that updates itself takes the version of Claude Code and the service's checksum from root's own clone,
    and installs the work VM part whatever the runner account's plan and record say (ADR-1821 section 14)."""
    with_workvms(mac)
    assert main(mac, "all", "--commit", NEW) == 0
    mac.installs.clear()
    mac.asked.clear()
    mac.claude = "2.0.9"
    mac.service_script = "# self_update.py of the next release\n"
    mac.changes = {"runner": True}
    mac.clone_lies = True
    assert main(mac, "all", "--commit", OTHER, "--exact") == 0
    assert mac.claude == mac.pin
    assert (mac.service / "self_update.py").read_text(encoding="utf-8") == mac.service_script
    assert len(mac.installs) == 1
    files = ("images/versions.json", ru.PROGRAM_LOCK, ru.UPDATE_SCRIPT)
    assert set(mac.asked) == {f"{OTHER}:{file}" for file in files}


def test_a_script_of_the_service_root_cannot_read_is_red_and_never_left_out(mac: FakeDevice) -> None:
    assert main(mac, "all", "--commit", NEW) == 0
    run = mac.run

    def unreadable(argv: Sequence[str]) -> Any:
        return ru.Done(128) if ru.GIT in argv and argv[-1].endswith(ru.UPDATE_SCRIPT) else run(argv)

    mac.run = unreadable  # type: ignore[method-assign]
    assert main(mac, "all", "--commit", OTHER, "--exact") == 4
    assert "reason=update_checksum" in line(mac, "release.red ")
    assert current(mac) == OTHER


def test_a_source_that_does_not_come_at_once_is_asked_for_again(device: FakeDevice) -> None:
    with_workvms(device)
    self_updating(device)
    device.source_tries = [128, 128]
    assert main(device, "all", "--commit", NEW, "--exact") == 0
    # for the check before the switch, then once each for a way back, for the checks after the drain and the stop and
    # to install
    assert len(device.sources) == ru.OWN_TRIES + 4
    assert len(device.installs) == 1


@pytest.mark.parametrize("installed", [True, False])
def test_a_source_that_cannot_be_removed_does_not_change_the_result(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    """The installation's own result counts; the next run removes what is left."""
    with_workvms(device)
    self_updating(device)
    device.workvm_rcs = [] if installed else [1]
    rmdir = os.rmdir

    def busy(path: Any, *args: Any, **kwargs: Any) -> None:
        if ".source." in str(path) or str(path) == "src":
            raise OSError(errno.EBUSY, "busy")
        rmdir(path, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(os, "rmdir", busy)
        assert main(device, "all", "--commit", NEW, "--exact") == (0 if installed else 2)
    if installed:
        assert "workvm=installed" in line(device, "release.host workvm=")
    else:
        assert device.lines[-1] == "release.red phase=all reason=workvm_install exit=2"
    assert list(device.service.glob(".source.*"))
    assert main(device, "all", "--commit", OTHER, "--exact") == 0
    assert not list(device.service.glob(".source.*"))


@pytest.mark.parametrize("trouble", ["git", "directory", "git for a way back", "git to install"])
def test_a_source_that_cannot_be_read_installs_nothing(device: FakeDevice, trouble: str) -> None:
    with_workvms(device)
    if trouble != "directory":
        self_updating(device)
        device.fail["read-tree"] = 128
        device.source_tries = [0] * {"git for a way back": 1, "git to install": 4}.get(trouble, 0)
    code = 2 if trouble == "git to install" else 1
    assert main(device, "all", "--commit", NEW, "--exact") == code
    assert device.lines[-1] == f"release.red phase=all reason=workvm_source exit={code}"
    assert device.installs == []
    assert (current(device), device.started, len(device.bootouts)) == (OLD, OLD, code - 1 + (code == 2))


def test_the_source_of_the_commit_runs_without_the_packages_of_the_release(tmp_path: Path) -> None:
    """With real Git and Python: exactly the commit's files run, and the repository's own module needs no package."""
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(tmp_path / "work")]
    package = tmp_path / "work/src/agent_runner/workvm"
    package.mkdir(parents=True)
    (package.parent / "__init__.py").touch()
    (package / "__init__.py").touch()
    said = tmp_path / "said"
    module = "import os\nfrom pathlib import Path\ndef main(argv):\n    Path({!r}).write_text({!r} + ' '.join(argv))\n"
    (package / "cli.py").write_text(module.format(str(said), "approved "), encoding="utf-8")
    subprocess.run(["git", "init", "--quiet", str(tmp_path / "work")], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "--quiet", "-m", "release"], check=True)
    sha = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    base = tmp_path / "service"
    base.mkdir()
    subprocess.run(["git", "clone", "--quiet", "--bare", str(tmp_path / "work"), str(base / "repo.git")], check=True)
    device = ru.Device(
        conf=ru.load_conf([]),
        system=ru.System(update_base=base),
        user="runner",
        env={"PATH": "/usr/bin"},
        plist=tmp_path / "plist",
        base=tmp_path / "runner",
        python="python3",
        exact=True,
    )
    ru.own_workvm(device, sha, [], "workvm_install", ru.EXIT_IMAGES)
    assert said.read_text(encoding="utf-8") == "approved --runner-account runner"
    assert [path.name for path in base.iterdir()] == ["repo.git"]
    boot = [sys.executable, "-I", "-S", "-c", ru.INSTALL_BOOT, str(ROOT / "src"), "--runner-account", "runner"]
    # as another account than root: the module loads, then refuses
    other = None if os.geteuid() else 65534
    done = subprocess.run(boot, env={}, capture_output=True, text=True, check=False, user=other)
    assert (done.returncode, done.stderr) == (1, "runner.error code=workvm_root_required\n")


def test_a_download_whose_digest_is_not_the_pin_is_refused(device: FakeDevice) -> None:
    """A tarball whose SHA-256 is not the pin's is never extracted: nothing is installed, the link stays where it was,
    exit 4 while the new runner runs; the release again installs the pinned build once the download is right."""
    with_workvms(device, "")
    remove_program(device)
    url = PROGRAM_URLS["darwin-arm64"]
    good = device.tarballs[url]
    device.tarballs[url] = tarball([(ru.program_member(url), b"codex-cli 0.166.0 tampered\n")])
    assert main(device, "all", "--commit", NEW) == 4
    assert device.lines[-1] == "release.red phase=all reason=program_digest exit=4"
    assert current(device) == NEW  # the new runner runs
    assert not device.tools.exists()  # nothing written
    device.tarballs[url] = good
    device.lines.clear()
    assert main(device, "all", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep host=do" in stripped(device)
    assert program_link(device).read_bytes() == program_content("darwin-arm64")


@pytest.mark.parametrize(
    ("trouble", "reason"),
    [
        ("architecture", "program_architecture"),
        ("not_pinned", "program_not_pinned"),
        ("lock_missing", "program_pin_unreadable"),
        ("lock_bad", "program_pin_unreadable"),
        ("no_program", "program_pin_unreadable"),
        ("version_bad", "program_pin_unreadable"),
        ("url_http", "program_pin_unreadable"),
        ("url_zip", "program_pin_unreadable"),
        ("digest_bad", "program_pin_unreadable"),
        ("build_bad", "program_pin_unreadable"),
        ("member_missing", "program_archive"),
        ("member_link", "program_archive"),
        ("archive_bad", "program_archive"),
        ("no_answer", "program_install"),
        ("unwritable", "program_install"),
    ],
)
def test_a_failed_program_login_is_exit_4_and_the_runner_runs(  # noqa: PLR0912 - one branch per trouble
    device: FakeDevice, trouble: str, reason: str
) -> None:
    with_workvms(device, "")
    remove_program(device)
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 0
    url = PROGRAM_URLS["darwin-arm64"]
    entry = device.program_lock["codex"]["darwin-arm64"]
    member = ru.program_member(url)
    if trouble == "architecture":
        device.machine = "ppc64le"  # no release is built for it
    elif trouble == "not_pinned":
        del device.program_lock["codex"]["darwin-arm64"]
    elif trouble == "lock_missing":
        device.lock_text = ""
    elif trouble == "lock_bad":
        device.lock_text = "not json"
    elif trouble == "no_program":
        device.program_lock = {"claude_code": {}}
    elif trouble == "version_bad":
        device.program_lock["codex"]["version"] = "latest; rm"
    elif trouble == "url_http":
        entry["url"] = url.replace("https://", "http://")
    elif trouble == "url_zip":
        entry["url"] = url.replace(".tar.gz", ".zip")
    elif trouble == "digest_bad":
        entry["sha256"] = "XY" * 32
    elif trouble == "build_bad":
        device.program_lock["codex"]["darwin-arm64"] = "https://x"
    else:
        content: bytes = {
            "member_missing": tarball([("other", b"x")]),
            "member_link": tarball([(member, None)]),
            "archive_bad": b"not a tarball",
            "no_answer": tarball([(member, b"")]),  # installed, but it does not answer with the pin's version
            "unwritable": device.tarballs[url],
        }[trouble]
        device.tarballs[url] = content
        entry["sha256"] = hashlib.sha256(content).hexdigest()
        if trouble == "unwritable":
            device.tools.write_text("a file where the directory belongs", encoding="utf-8")
    assert main(device, "images", "--commit", NEW) == 4
    assert device.lines[-1] == f"release.red phase=images reason={reason} exit=4"
    assert current(device) == NEW
    assert device.started == NEW
    if trouble not in ("no_answer", "unwritable"):
        assert not device.tools.exists()  # nothing installed
    device.lines.clear()
    assert main(device, "plan", "--commit", NEW) == 0  # left to do: the release again finishes it
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep host=do" in stripped(device)


def test_a_broken_program_login_on_the_host_is_installed_again(device: FakeDevice) -> None:
    """The link points at the pin's build, but it does not answer with the pin: not current, installed again."""
    with_workvms(device, "")
    program_pin("darwin-arm64").binary(device.tools).write_bytes(b"")
    assert main(device, "all", "--commit", NEW) == 0
    assert f"release.host workvm=not_installed claude=current program=installed_{PROGRAM_VERSION}" in stripped(device)
    assert program_link(device).read_bytes() == program_content("darwin-arm64")
    # a link to another place (a program the device's owner put there) is replaced as well
    other = device.tools / "elsewhere"
    other.write_bytes(program_content("darwin-arm64"))
    program_link(device).unlink()
    program_link(device).symlink_to(other)
    device.lines.clear()
    assert main(device, "images", "--commit", NEW) == 0
    assert f"release.host workvm=not_installed claude=current program=installed_{PROGRAM_VERSION}" in stripped(device)
    assert os.readlink(program_link(device)) == str(program_pin("darwin-arm64").binary(device.tools))


def test_the_program_login_pin_is_the_packages_and_the_goldens() -> None:
    """The script reads the pin the package installs (`lock.json`), whose version is the golden's pin that the doctor
    checks (`images/versions.json` `codex`), and puts it where the runner's fixed login command looks; its copies
    of the installer's constants agree with the runner (it cannot import it)."""
    lock = json.loads((ROOT / ru.PROGRAM_LOCK).read_text(encoding="utf-8"))[ru.PROGRAM]
    versions = json.loads((ROOT / "images/versions.json").read_text(encoding="utf-8"))
    assert lock["version"] == versions[ru.PROGRAM]
    for build in ("darwin-arm64", "darwin-x86-64", "linux-arm64"):
        assert ru.program_member(lock[build]["url"]) is not None
        assert ru.DIGEST.fullmatch(lock[build]["sha256"])
    # the central executor's build is the golden's: the same tarball, digest and member, so raising one pin without the
    # other fails here; the installer takes the same member and build name for a Linux aarch64 host
    assert lock["linux-arm64"] == {"url": versions["codex_tarball_url"], "sha256": versions["codex_tarball_sha256"]}
    assert ru.program_member(lock["linux-arm64"]["url"]) == versions["codex_tarball_member"]
    assert hosttools.program_member(lock["linux-arm64"]["url"]) == versions["codex_tarball_member"]
    assert hosttools.device_build("Linux", "aarch64") == "linux-arm64"
    assert Layout().host_tools == ru.HOST_TOOLS
    assert Layout().program_login() == ru.HOST_TOOLS / "bin" / ru.PROGRAM
    assert config.PROGRAM_LOGIN_ARGV[0] == str(ru.HOST_TOOLS / "bin" / ru.PROGRAM)
    assert ru.ARCHITECTURES == hosttools.ARCHITECTURES
    assert ru.MAX_TARBALL == hosttools.MAX_TARBALL
    assert ru.PROGRAM == hosttools.PROGRAM
    for url in (lock["darwin-arm64"]["url"], "https://x/a.tar.gz", "https://x/.tar.gz", "https://x/a.zip"):
        assert ru.program_member(url) == hosttools.program_member(url)


def test_the_real_download_takes_https_only_and_at_most_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    class Response(io.BytesIO):
        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_args: object) -> None:
            self.close()

    opened: list[tuple[str, float]] = []

    def urlopen(asked: Any, timeout: float) -> Response:
        url = asked.full_url
        assert asked.get_header("User-agent") == ru.FETCH_AGENT  # the server of a Python build refuses urllib's own
        opened.append((url, timeout))
        if "gone" in url:
            raise OSError("unreachable")
        return Response(b"x" * 10)

    monkeypatch.setattr(ru.urllib.request, "urlopen", urlopen)
    system = ru.System()
    assert system.fetch("https://releases.example/a.tar.gz", 10) == b"x" * 10
    assert opened == [("https://releases.example/a.tar.gz", ru.FETCH_TIMEOUT_S)]
    for url, limit in (("https://releases.example/a.tar.gz", 9), ("https://gone.example/a", 10), ("http://x/a", 10)):
        with pytest.raises(ru.Red) as red:
            system.fetch(url, limit)
        assert (red.value.reason, red.value.code) == ("program_download", ru.EXIT_IMAGES)
    assert len(opened) == 3  # the `http` one is never opened
    assert (system.machine(), system.system_name(), system.host_tools) == (
        ru.platform.machine(),
        ru.platform.system(),
        ru.HOST_TOOLS,
    )


def test_a_host_step_follows_only_a_switched_runner(device: FakeDevice) -> None:
    device.changes = {"runner": True, "golden": False, "workvm": False}
    assert main(device, "images", "--commit", NEW) == 1
    assert device.lines[-1] == "release.red phase=images reason=not_switched exit=1"


def test_an_unreadable_installation_record_installs_again(device: FakeDevice) -> None:
    with_workvms(device)
    assert main(device, "all", "--commit", NEW) == 0
    (device.base / ru.WORKVM_INSTALLED).write_text("garbage", encoding="utf-8")
    device.changes = {"runner": False, "golden": True, "workvm": False}
    assert main(device, "all", "--commit", OTHER) == 0
    assert len(device.installs) == 2


def stripped(device: FakeDevice) -> list[str]:
    return [found.split(" seconds=")[0] for found in device.lines]


def test_a_switch_to_the_current_commit_needs_a_running_connected_daemon(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 0
    resumed = list(device.resumed)
    device.loaded = False  # an earlier run ended with exit 3 after the link was switched
    assert main(device, "switch", "--commit", NEW) == 3
    assert device.lines[-1] == "release.red phase=switch reason=current_not_running exit=3"
    device.loaded, device.started = True, None  # loaded but not running
    assert main(device, "switch", "--commit", NEW) == 3
    assert device.lines[-1] == "release.red phase=switch reason=current_not_running exit=3"
    assert device.resumed == resumed  # a drain stays until the runner is known to run


def test_one_run_at_a_time(device: FakeDevice) -> None:
    device.busy = True
    assert main(device, "switch", "--commit", NEW) == 1
    assert device.lines == ["release.red phase=switch reason=busy exit=1"]
    assert device.calls == []
    assert current(device) == OLD


def test_the_lock_of_a_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ru, "LOCK_PATH", tmp_path / "release.lock")
    held = len(ru._HELD)
    try:
        ru.lock()
        with pytest.raises(ru.Red) as busy:
            ru.lock()  # a second open of the file: another run
        assert (busy.value.reason, len(ru._HELD)) == ("busy", held + 1)
    finally:
        while len(ru._HELD) > held:
            os.close(ru._HELD.pop())
    monkeypatch.setattr(ru, "LOCK_PATH", tmp_path / "missing" / "release.lock")
    with pytest.raises(ru.Red) as failed:
        ru.lock()
    assert failed.value.reason == "lock_failed"


@pytest.mark.parametrize(("phase", "code"), [("switch", 3), ("all", 3), ("preflight", 1), ("images", 1)])
def test_an_unexpected_fault_is_red_and_unknown_during_a_switch(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch, phase: str, code: int
) -> None:
    def crash(*_args: object) -> None:
        raise KeyError("x")

    for name in ("stop", "preflight", "images"):
        monkeypatch.setattr(ru, name, crash)
    if phase == "all":
        monkeypatch.setattr(ru, "preflight", lambda _device: None)
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, phase, "--commit", NEW) == code
    assert device.lines[-1] == f"release.red phase={phase} reason=unexpected_KeyError exit={code}"


def test_a_release_before_the_drain_command_and_busy_operations_do_not_stop_the_switch(device: FakeDevice) -> None:
    (device.base / "releases" / OLD / ru.DRAIN_MODULE).unlink()  # a release from before the drain
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 0
    assert "drain=unsupported" in line(device, "release.switch")
    assert device.resumed == []  # no drain, nothing to end
    os.symlink(device.base / "releases" / OLD, device.base / "current.new")
    os.replace(device.base / "current.new", device.base / "current")  # the old release runs again (by hand)
    device.started = OLD
    device.lines.clear()
    assert main(device, "switch", "--commit", OLD) == 0  # the commit `current` names: no resume it does not have
    assert line(device, "release.switch").startswith(f"release.switch commit={OLD[:12]} state=current")
    assert device.resumed == []
    assert not any("resume_failed" in text for text in device.lines)
    os.symlink(device.base / "releases" / NEW, device.base / "current.new")
    os.replace(device.base / "current.new", device.base / "current")
    device.started = NEW
    device.drain_state = "busy"
    assert main(device, "prepare", "--commit", OTHER) == 0
    assert main(device, "switch", "--commit", OTHER) == 0
    assert "release.drain busy executing=1 types=test.run" in device.lines
    assert "drain=busy" in line(device, f"release.switch commit={OTHER[:12]}")
    assert device.resumed == [OTHER]


def test_a_switch_back_to_a_release_before_the_drain_reports_the_drain_that_ran(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    (device.base / "releases" / NEW / ru.DRAIN_MODULE).unlink()  # the target is a release from before the drain
    assert main(device, "switch", "--commit", NEW) == 0
    # the old release drained: the line names that drain, and only the resume the new release lacks is left out
    assert f"release.switch commit={NEW[:12]} previous={OLD[:12]} drain=drained state=running" in stripped(device)
    assert device.resumed == []


def test_a_new_release_without_hub_connection_goes_back_to_the_previous_one(device: FakeDevice) -> None:
    store = device.home / "pg" / "data" / "PG_VERSION"
    device.healthy[NEW] = False
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 2
    assert current(device) == OLD
    assert device.started == OLD
    assert store.read_text(encoding="utf-8") == "17\n"
    assert (device.home / ru.STORE_CLONE).exists()  # the new daemon ran: its store stays, the clone is kept by hand
    assert device.pg_stops == 2  # the cluster stopped before the clone and before the old release starts again
    assert device.resumed == [OLD]  # the old daemon executes what the new one held, once
    assert f"release.switch commit={NEW[:12]} state=unhealthy way_back={OLD[:12]}" in device.lines
    assert device.lines[-1] == "release.red phase=switch reason=unhealthy exit=2"


@pytest.mark.parametrize(("word", "reason"), [("current", "link"), ("bootstrap", "bootstrap")])
def test_a_failed_link_or_start_of_the_new_release_takes_the_way_back(
    device: FakeDevice, word: str, reason: str
) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    device.fail[str(device.base / word) if word == "current" else word] = 1  # the link's target names `current`
    assert main(device, "switch", "--commit", NEW) == 2
    assert (current(device), device.started, device.resumed) == (OLD, OLD, [OLD])
    assert f"release.switch commit={NEW[:12]} state={reason} way_back={OLD[:12]}" in device.lines
    assert device.lines[-1] == f"release.red phase=switch reason={reason} exit=2"
    # never started (the link failed): the clone went back; a refused bootstrap may still have started it: kept
    assert (device.home / ru.STORE_CLONE).exists() == (word == "bootstrap")
    assert not (device.home / ru.STORE_ASIDE).exists()


@pytest.mark.parametrize(
    ("trouble", "reason"),
    [
        ("mv", "store_restore"),
        ("mv_clone", "store_restore"),
        ("rm_aside", "store_restore"),
        ("unhealthy", "way_back_unhealthy"),
        ("pg", "store_running"),
    ],
)
def test_a_failed_way_back_exits_3(device: FakeDevice, trouble: str, reason: str) -> None:
    device.healthy[NEW] = False
    device.pg_fail_from = 2 if trouble == "pg" else 0  # the cluster of the new daemon does not stop
    assert main(device, "prepare", "--commit", NEW) == 0
    if trouble in ("mv", "mv_clone", "rm_aside"):
        device.fail[str(device.base / "current")] = 1  # the link fails: the clone is to go back
    original = device.as_user
    aside = str(device.home / ru.STORE_ASIDE)

    def as_user(argv: list[str]) -> Any:
        word = Path(argv[0]).name
        if trouble == "rm_aside" and word == "rm" and argv[-1] == aside:
            return ru.Done(1)
        if trouble == "mv" and word == "mv":
            return ru.Done(1)
        if trouble == "mv_clone" and word == "mv" and argv[-2] == str(device.home / ru.STORE_CLONE):
            return ru.Done(1)
        return original(argv)

    device.as_user = as_user  # type: ignore[method-assign]
    if trouble == "unhealthy":
        device.healthy[OLD] = False
    assert main(device, "switch", "--commit", NEW) == 3
    assert device.lines[-1] == f"release.red phase=switch reason={reason} exit=3"
    if trouble == "mv_clone":  # the clone did not move in: the store came back from aside
        assert (device.home / "pg" / "data" / "PG_VERSION").is_file()
    # the unfinished switch stays recorded: a run again is never green on a store with the old daemon's connection
    assert (device.base / ru.SWITCH_PENDING).exists()
    device.as_user = original  # type: ignore[method-assign]
    device.healthy[OLD] = device.healthy[NEW] = True
    for commit in (NEW, OLD):
        calls = len(device.calls)
        assert main(device, "switch", "--commit", commit) == 3
        assert device.lines[-1] == "release.red phase=switch reason=switch_unfinished exit=3"
        assert device.calls[calls:] == []  # nothing stopped, started or resumed
    releases = sorted(path.name for path in (device.base / "releases").iterdir())
    for phase in ("plan", "images", "cleanup"):  # never `keep`, no build into an unchecked store, the way back stays
        calls = len(device.calls)
        assert main(device, phase, "--commit", NEW) == 3
        assert device.lines[-1] == f"release.red phase={phase} reason=switch_unfinished exit=3"
        assert not any("build" in call or "rm" in Path(call[5]).name for call in device.calls[calls:])
    assert sorted(path.name for path in (device.base / "releases").iterdir()) == releases


def test_a_started_new_runner_keeps_its_store_on_the_way_back(device: FakeDevice) -> None:
    store = device.home / "pg" / "data" / "LAST_CONNECT"
    assert main(device, "prepare", "--commit", NEW) == 0
    device.healthy[NEW] = False
    device.connect_on_bootout = NEW  # unhealthy while checked, but it reached the hub right before the stop
    assert main(device, "switch", "--commit", NEW) == 2
    assert device.lines[-1] == "release.red phase=switch reason=unhealthy exit=2"
    assert store.read_text(encoding="utf-8") == "t3"  # its store stayed (t2); the old release connected past it
    assert (device.home / ru.STORE_CLONE).exists()  # kept for a restore by hand
    assert not (device.base / ru.SWITCH_PENDING).exists()


def test_a_started_release_that_migrated_the_store_has_no_automatic_way_back(device: FakeDevice) -> None:
    device.changes["runner_migrations"] = True  # the new daemon migrates the store; the old one would refuse it
    assert main(device, "prepare", "--commit", NEW) == 0
    device.healthy[NEW] = False
    bootouts = len(device.bootouts)
    assert main(device, "switch", "--commit", NEW) == 3
    expected = f"release.switch commit={NEW[:12]} state=unhealthy way_back=none store=migrated from={OLD[:12]}"
    assert expected in device.lines
    assert device.lines[-1] == "release.red phase=switch reason=way_back_migrated exit=3"
    # the new release stays `current`, stopped while its drain holds: it executes nothing when the marker expires
    assert (current(device), device.started, device.loaded) == (NEW, NEW, False)
    assert len(device.bootouts) == bootouts + 2  # the old daemon's stop and the new one's
    assert device.bootouts[-1] - device.bootouts[0] < ru.MAX_DRAIN_S
    assert device.resumed == []
    assert (device.home / ru.STORE_CLONE).exists()  # the store before, for a restore by hand
    assert (device.base / ru.SWITCH_PENDING).exists()


def test_a_migrated_release_that_does_not_stop_is_named(device: FakeDevice) -> None:
    device.changes["runner_migrations"] = True
    assert main(device, "prepare", "--commit", NEW) == 0
    device.healthy[NEW] = False
    original = device.launchctl

    def launchctl(args: list[str]) -> Any:
        if args[0] == "bootout" and device.started == NEW:
            device.stuck = True  # the new daemon does not unload
        return original(args)

    device.launchctl = launchctl  # type: ignore[method-assign]
    assert main(device, "switch", "--commit", NEW) == 3
    assert device.lines[-1] == "release.red phase=switch reason=way_back_migrated+daemon_did_not_stop exit=3"


def test_a_migrating_release_that_never_started_goes_back_with_the_clone(device: FakeDevice) -> None:
    device.changes["runner_migrations"] = True
    assert main(device, "prepare", "--commit", NEW) == 0
    device.fail[str(device.base / "current")] = 1  # the link fails: the new daemon never ran
    assert main(device, "switch", "--commit", NEW) == 2
    assert device.lines[-1] == "release.red phase=switch reason=link exit=2"
    assert (current(device), device.started, device.resumed) == (OLD, OLD, [OLD])
    assert not (device.home / ru.STORE_CLONE).exists()


def test_a_way_back_without_a_readable_connection_is_exit_3(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    device.healthy[NEW] = False
    device.break_status_on_bootout = NEW  # neither release reads the store once the new daemon stopped
    assert main(device, "switch", "--commit", NEW) == 3
    assert device.lines[-1] == "release.red phase=switch reason=way_back_unknown exit=3"
    assert (device.base / ru.SWITCH_PENDING).exists()


def test_a_connection_of_the_old_daemon_during_its_stop_is_no_sign_of_the_new_one(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    device.healthy[NEW] = False
    device.connect_on_bootout = OLD  # the old daemon reconnects while it is being stopped
    assert main(device, "switch", "--commit", NEW) == 2
    assert device.lines[-1] == "release.red phase=switch reason=unhealthy exit=2"
    assert device.timeouts
    probes = [timeout for timeout in device.timeouts if timeout not in (ru.WORKVM_INSTALL_S, ru.STEP_S)]
    assert all(1.0 <= timeout <= ru.PROBE_S for timeout in probes)  # every probe ends in time


def test_a_slow_probe_ends_the_health_check_at_its_deadline(device: FakeDevice) -> None:
    target = ru.load_device(device.system(), ru.load_conf(settings(device)), device.base / "plist")
    device.probe_takes = 25.0  # past the 20 s window: no status probe and no second round after the deadline
    began = device.now
    assert ru.healthy(target, OLD, "never") is False
    assert device.now - began == 25.0  # one launchctl probe, then the deadline


def test_a_switch_that_ended_green_names_a_record_it_could_not_remove(device: FakeDevice) -> None:
    original = device.as_user
    pending = str(device.base / ru.SWITCH_PENDING)

    def as_user(argv: list[str]) -> Any:
        if Path(argv[0]).name == "rm" and argv[-1] == pending:
            return ru.Done(1)
        return original(argv)

    device.as_user = as_user  # type: ignore[method-assign]
    assert main(device, "all", "--commit", NEW) == 0  # the switch is green; images and cleanup still run
    assert f"release.switch record_left={pending}" in device.lines
    assert "release.green phase=all" in stripped(device)


def test_a_probe_that_does_not_end_in_time_is_exit_124(tmp_path: Path) -> None:
    system = ru.System()
    child = tmp_path / "child.pid"
    script = (
        "import os, subprocess, sys, time; "
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        f"open({str(child)!r}, 'w').write(str(p.pid)); time.sleep(30)"
    )
    assert system.probe([sys.executable, "-c", script], 1.0).returncode == 124
    pid = int(child.read_text(encoding="utf-8"))
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):  # the whole group went: no late probe child is left
        os.kill(pid, 0)
    assert system.probe([sys.executable, "-c", "print('ok')"], 5).stdout == "ok\n"


def test_unreadable_records_never_count_as_absent(device: FakeDevice, monkeypatch: pytest.MonkeyPatch) -> None:
    original = Path.stat
    locked = {str(device.base / "releases" / OLD / ru.DRAIN_MODULE)}

    def stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        if str(self) in locked:
            raise PermissionError(str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 1  # the drain of the running release is not known
    assert device.lines[-1] == "release.red phase=switch reason=runner_operations_unreadable exit=1"
    assert not any(call[:2] == ["launchctl", "bootout"] for call in device.calls)
    # the same for the release it switches to: read before anything changes, never after the new daemon runs
    locked.clear()
    locked.add(str(device.base / "releases" / NEW / ru.DRAIN_MODULE))
    assert main(device, "switch", "--commit", NEW) == 1
    assert device.lines[-1] == "release.red phase=switch reason=runner_operations_unreadable exit=1"
    assert not any(call[:2] == ["launchctl", "bootout"] for call in device.calls)
    assert not any("operations" in call and "drain" in call for call in device.calls)  # no drain was begun either
    assert current(device) == OLD
    locked.add(str(device.base / ru.SWITCH_PENDING))
    assert main(device, "plan", "--commit", NEW) == 3  # an unreadable switch record is an unfinished switch
    assert device.lines[-1] == "release.red phase=plan reason=switch_unfinished exit=3"


def test_a_finished_switch_leaves_no_record(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    device.healthy[NEW] = False
    assert main(device, "switch", "--commit", NEW) == 2  # the way back is complete
    assert not (device.base / ru.SWITCH_PENDING).exists()
    device.healthy[NEW] = True
    assert main(device, "switch", "--commit", NEW) == 0
    assert not (device.base / ru.SWITCH_PENDING).exists()
    assert main(device, "prepare", "--commit", OTHER) == 0
    for record, reason in ((ru.UNPROVEN, "proof_record"), (ru.SWITCH_PENDING, "switch_record")):
        device.fail[str(device.base / record)] = 1  # the record cannot be written: nothing was switched
        assert main(device, "switch", "--commit", OTHER) == 1
        assert (current(device), device.lines[-1]) == (NEW, f"release.red phase=switch reason={reason} exit=1")


@pytest.mark.parametrize(("trouble", "reason"), [("cp", "store_clone"), ("pg", "store_running")])
def test_red_before_the_clone_is_done_starts_the_old_release_again(
    device: FakeDevice, trouble: str, reason: str
) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    if trouble == "cp":
        device.fail["cp"] = 1
    else:
        device.pg_fail_from = 1  # the cluster does not stop: its files are not copied
    assert main(device, "switch", "--commit", NEW) == 1
    assert (current(device), device.started, device.loaded, device.resumed) == (OLD, OLD, True, [OLD])
    assert not (device.home / ru.STORE_CLONE / "data" / "PG_VERSION").exists()  # no clone of a running cluster
    assert device.lines[-1] == f"release.red phase=switch reason={reason} exit=1"


def test_a_drain_that_fails_leaves_the_old_daemon_running_and_executing(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    device.drain_text = "Traceback\n"
    assert main(device, "switch", "--commit", NEW) == 1
    assert not any(call[:2] == ["launchctl", "bootout"] for call in device.calls)
    assert (device.started, device.resumed) == (OLD, [OLD])
    assert device.lines[-1] == "release.red phase=switch reason=runner_operations_unreadable exit=1"


def test_a_daemon_that_does_not_stop_or_cannot_start_again_is_exit_3(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    device.stuck = True
    assert main(device, "switch", "--commit", NEW) == 3  # launchd may still unload it: look at the device
    assert device.lines[-1] == "release.red phase=switch reason=daemon_did_not_stop exit=3"
    assert device.resumed == [OLD]  # meanwhile the old daemon executes again
    module = device.base / "releases" / OLD / ru.DRAIN_MODULE
    module.unlink()
    assert main(device, "switch", "--commit", NEW) == 3
    assert device.resumed == [OLD]  # a release without the drain has nothing to resume
    module.touch()
    device.stuck = False
    device.fail["cp"] = 1
    device.fail["bootstrap"] = 5
    assert main(device, "switch", "--commit", NEW) == 3
    assert device.lines[-1] == "release.red phase=switch reason=store_clone+bootstrap exit=3"


def test_the_limits_follow_the_drain_of_the_runner_and_the_defaults_keep_the_marker() -> None:
    from agent_runner.install import update  # noqa: PLC0415 - the own-device updater whose window this reuses
    from agent_runner.operations import cli as operations_cli  # noqa: PLC0415 - the runner package, for the check
    from agent_runner.operations import drain  # noqa: PLC0415

    assert (ru.MAX_DRAIN_S, ru.MAX_DRAIN_WAIT_S) == (drain.MAX_DRAIN_S, operations_cli.MAX_WAIT_S)
    assert int(ru.DEFAULTS["DRAIN_WAIT_S"]) == operations_cli.WAIT_S
    assert float(ru.DEFAULTS["HEALTH_TIMEOUT_S"]) == update.HEALTH_TIMEOUT_S
    windows = ru.STOP_S + ru.PG_STOP_S + ru.MARGIN_S
    defaults = int(ru.DEFAULTS["DRAIN_WAIT_S"]) + int(ru.DEFAULTS["HEALTH_TIMEOUT_S"]) + windows
    assert defaults < ru.MAX_DRAIN_S
    # the other copies: the login browser's directory and the work image sources the work VM service reads
    from agent_runner.login import profile  # noqa: PLC0415
    from agent_runner.workvm import image  # noqa: PLC0415

    assert ru.BROWSERS == profile.BROWSERS_DIR
    assert set(ru.WORKVM_SOURCES) == {*image.SOURCE_FILES, image.SOURCE_DIR.rstrip("/"), "images/versions.json"}
    assert ru.load_conf(["RELEASE_BASE=/x", "PYTHON=p", "DRAIN_WAIT_S=479"]).drain_wait_s == 479  # 1199: the last one


def test_the_settings_read_as_a_shell_reads_them() -> None:
    given = ['  RELEASE_BASE="/srv/run ner"', "PYTHON=/opt/py3.12", 'IMAGES="golden"', "EXTRAS=platform,login"]
    found = ru.load_conf(given)
    assert (found.base, found.python, found.images, found.extras) == (
        Path("/srv/run ner"),
        "/opt/py3.12",
        ["golden"],
        "platform,login",
    )
    assert ru.load_conf(['IMAGES="golden workvm"']).images == ["golden", "workvm"]
    assert ru.load_conf([]).base is None  # no setting at all: every value from its default or the LaunchDaemon
    with pytest.raises(ru.Red) as invalid:
        ru.load_conf(["EXTRAS=platform\nIMAGES=golden"])  # one argument, two lines
    assert invalid.value.reason == "conf_invalid"


def test_the_health_check_ends_in_time_for_the_way_back_before_the_drain_expires(device: FakeDevice) -> None:
    """A drain that took long leaves less than `HEALTH_TIMEOUT_S` of the marker: the check ends early enough that the
    way back stops the new daemon - and so ends its executors - before the marker could let them run."""
    conf = device.base.parent / "release.conf"
    conf.write_text(conf.read_text(encoding="utf-8").replace("HEALTH_TIMEOUT_S=20", "HEALTH_TIMEOUT_S=600"))
    device.healthy[NEW] = False
    assert main(device, "prepare", "--commit", NEW) == 0
    began = device.now
    device.drain_takes = 520.0  # 520 + 600 would pass the marker's end; the marker's bound ends the check first
    assert main(device, "switch", "--commit", NEW) == 2
    first, way_back = device.bootouts
    assert first >= began + 520
    assert way_back <= began + ru.MAX_DRAIN_S - ru.STOP_S - ru.PG_STOP_S  # stopped while the marker still holds
    assert way_back >= began + ru.MAX_DRAIN_S - ru.STOP_S - ru.PG_STOP_S - ru.MARGIN_S  # not earlier than needed


def test_a_failed_resume_is_reported_and_the_release_stays_green(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    device.resume_rc = 1
    assert main(device, "switch", "--commit", NEW) == 0
    assert f"release.drain resume_failed release={NEW[:12]} expires_s=1200" in device.lines
    assert device.lines[-1].startswith("release.green phase=switch")


def test_an_unreadable_postmaster_pid_counts_as_a_running_cluster(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    original = Path.stat

    def stat(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        if self.name == "postmaster.pid":
            raise PermissionError(13, "denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    assert main(device, "switch", "--commit", NEW) == 1
    assert device.lines[-1] == "release.red phase=switch reason=store_running exit=1"


@pytest.mark.parametrize(
    ("name", "phase", "reason"),
    [
        (ru.MARKER, "prepare", "marker_unreadable"),
        ("repo.git", "plan", "clone_unreadable"),
        ("releases", "cleanup", "releases_unreadable"),
    ],
)
def test_an_unreadable_path_is_red_never_taken_for_absent(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch, name: str, phase: str, reason: str
) -> None:
    device.changes = {"runner": True, "golden": False, "workvm": False}
    if phase == "plan":
        device.known.add(NEW)  # the plan reaches the clone first
    original = Path.stat

    def stat(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        if self.name == name:
            raise PermissionError(13, "denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    assert main(device, phase, "--commit", NEW) == 1
    assert device.lines[-1] == f"release.red phase={phase} reason={reason} exit=1"


def test_switch_needs_a_prepared_release(device: FakeDevice) -> None:
    assert main(device, "switch", "--commit", NEW) == 1
    assert device.lines[-1] == "release.red phase=switch reason=not_prepared exit=1"


def test_health_waits_through_a_daemon_that_is_not_running_yet_and_an_unreadable_status(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    conf = ru.load_conf(settings(device))
    target = ru.load_device(device.system(), conf, device.base / "plist")
    device.started = None  # `state = waiting`
    assert ru.healthy(target, NEW, "t1") is False
    device.started = NEW
    device.status_text = "no json\n"
    assert ru.healthy(target, NEW, "t1") is False
    device.status_text = None
    device.connect()  # `t2`
    assert ru.healthy(target, NEW, "t1") is True


def test_a_reconnect_of_the_old_daemon_during_the_drain_is_no_sign_of_the_new_runner(device: FakeDevice) -> None:
    """Runners switch right after the hub: the old daemon reconnects while the drain waits. The baseline is taken
    after the drain, so an unhealthy new release still takes the way back."""
    device.healthy[NEW] = False
    device.reconnect_on_drain = True
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 2
    assert (current(device), device.started, device.resumed) == (OLD, OLD, [OLD])
    assert device.lines[-1] == "release.red phase=switch reason=unhealthy exit=2"


@pytest.mark.parametrize(
    ("trouble", "reason"),
    [("refused", "runner_operations_failed"), ("no_state", "runner_operations_failed")],
)
def test_a_drain_that_did_not_drain_switches_nothing(device: FakeDevice, trouble: str, reason: str) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    if trouble == "refused":
        device.drain_refused = True  # `{"ok": false, "error": ...}`: the command was refused
    else:
        device.drain_text = '{"ok": true, "facts": []}\n'  # an answer without a drain state
    assert main(device, "switch", "--commit", NEW) == 1
    assert not any(call[:2] == ["launchctl", "bootout"] for call in device.calls)
    assert (device.started, device.resumed) == (OLD, [OLD])  # its marker, if any, is ended
    assert device.lines[-1] == f"release.red phase=switch reason={reason} exit=1"


def test_a_refused_doctor_is_a_red_preflight(device: FakeDevice) -> None:
    device.doctor_refused = True
    assert main(device, "preflight", "--commit", NEW) == 1
    assert device.lines[-1] == "release.red phase=preflight reason=runner_doctor_failed exit=1"


# -- images -----------------------------------------------------------------------------------------------------


def test_images_are_built_only_by_the_runner_that_serves_them(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "images", "--commit", NEW) == 1  # the release changes the runner: not before its switch
    assert device.lines[-1] == "release.red phase=images reason=not_switched exit=1"
    assert not any("build" in call for call in device.calls)
    device.changes["runner"] = False
    assert main(device, "images", "--commit", OTHER) == 1  # the runner stays, but the release is not prepared
    assert device.lines[-1] == "release.red phase=images reason=not_prepared exit=1"
    assert main(device, "switch", "--commit", NEW) == 0  # runner unchanged now: nothing to switch
    assert current(device) == OLD
    device.fail[str(device.base / f".{ru.BUILT}.new")] = 1  # the images are built, their record cannot be written
    assert main(device, "images", "--commit", NEW) == 4  # built by the running code: the runner did not change
    assert "release.images.golden state=ready" in stripped(device)
    assert stripped(device)[-2].startswith("release.host ")  # the host parts still ran
    assert device.lines[-1] == "release.red phase=images reason=built_record exit=4"
    assert json.loads((device.base / ru.BUILT).read_text(encoding="utf-8")) == {"golden": OLD, "workvm": OLD}


def test_an_unknown_record_of_the_images_builds_them(device: FakeDevice) -> None:
    (device.base / ru.BUILT).write_text("{not json", encoding="utf-8")
    device.changes = {"runner": False, "golden": False, "workvm": False}
    assert main(device, "plan", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=build workvm=build host=keep" in stripped(device)
    assert device.plans[0][-7:-2] == ["--base", "golden=unknown", "--base", "workvm=unknown", "--base"]
    target = ru.load_device(device.system(), ru.load_conf(settings(device)), device.base / "plist")
    (device.base / ru.BUILT).write_text('["golden"]', encoding="utf-8")
    assert ru.built_from(target) == {}
    (device.base / ru.BUILT).write_text(json.dumps({"golden": "HEAD", "workvm": OLD, "x": OLD}), encoding="utf-8")
    assert ru.built_from(target) == {"workvm": OLD}


def test_a_plan_that_gives_no_answer_is_red(device: FakeDevice) -> None:
    device.plan_text = "Traceback\n"
    assert main(device, "all", "--commit", NEW) == 1
    assert device.lines[-1] == "release.red phase=all reason=plan_failed exit=1"
    assert current(device) == OLD
    assert not any("bootout" in call for call in device.calls)
    answers = {
        "not json\n": "JSONDecodeError",
        '{"runner": {"change": true}}\n': "KeyError",
        '{"runner": 1}\n': "TypeError",
    }
    for text, cause in answers.items():  # an answer that is not one
        device.plan_text, device.plan_rc = text, 0
        assert main(device, "plan", "--commit", NEW) == 1
        assert device.lines[-2:] == [
            f"release.plan.output answer_unreadable {cause}",
            "release.red phase=plan reason=plan_failed exit=1",
        ]
    device.plan_text = None
    device.known = {OLD}  # the release commit not yet in the device's clone
    device.fail["fetch"] = 1
    assert main(device, "plan", "--commit", NEW) == 1
    assert device.lines[-1] == "release.red phase=plan reason=fetch exit=1"


def test_a_failed_plan_names_its_cause_before_the_red_line(device: FakeDevice) -> None:
    # the plan of 2026-12-21 on dfx256: Python as the runner account in a directory it cannot read
    device.plan_text = "\n"
    device.plan_stderr = (
        "Traceback (most recent call last):\n"
        '  File "<frozen importlib._bootstrap_external>", line 1, in _path_importer_cache\n'
        "PermissionError: [Errno 13] Permission denied\n\n"
    )
    assert main(device, "plan", "--commit", NEW) == 1
    assert device.lines[-2:] == [
        "release.plan.output PermissionError: [Errno 13] Permission denied",
        "release.red phase=plan reason=plan_failed exit=1",
    ]
    # one line of printable ASCII, cut to a fixed width, without the credentials of a URL
    device.plan_stderr = "fatal: https://user:token@example.com/x.git: café " + "x" * 600 + "\n"
    assert main(device, "plan", "--commit", NEW) == 1
    cause = device.lines[-2]
    assert cause.startswith("release.plan.output fatal: https://***@example.com/x.git: caf? xxx")
    assert len(cause) == len("release.plan.output ") + ru.OUTPUT_WIDTH
    assert "token" not in cause
    # a plan that wrote nothing names its exit code; one without stderr its last line of stdout
    device.plan_text, device.plan_stderr, device.plan_rc = "", "", 2
    assert main(device, "plan", "--commit", NEW) == 1
    assert device.lines[-2] == "release.plan.output exit=2"
    device.plan_text = "Traceback\nModuleNotFoundError: No module named 'x'\n"
    assert main(device, "plan", "--commit", NEW) == 1
    assert device.lines[-2] == "release.plan.output ModuleNotFoundError: No module named 'x'"


def test_no_command_runs_in_the_callers_working_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # the release command starts the script in the administrator's home, which the runner account cannot read
    caller = tmp_path / "admin-home"
    caller.mkdir()
    monkeypatch.chdir(caller)
    where = [sys.executable, "-c", "import os; print(os.getcwd())"]
    system = ru.System()
    assert system.run(where).stdout == "/\n"
    assert system.probe(where, 5).stdout == "/\n"


def test_every_runner_account_step_runs_in_the_root_directory(
    device: FakeDevice, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    seen: list[tuple[list[str], object]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append((argv, kwargs.get("cwd")))
        done = device.run(argv)
        return subprocess.CompletedProcess(argv, done.returncode, done.stdout, done.stderr)

    monkeypatch.setattr(subprocess, "run", run)
    system = dataclasses.replace(device.system(), run=ru._run)  # the script's own runner of commands
    given = [part for setting in settings(device) for part in ("--set", setting)]
    assert ru.main(["all", "--commit", NEW, *given, "--plist", str(device.base / "plist")], system) == 0
    steps = [cwd for argv, cwd in seen if argv[:3] == ["sudo", "-u", "runner"]]
    assert any(argv[6:8] == ["-c", ru.PLAN_BOOT] for argv, _ in seen)  # the plan step among them
    assert steps
    assert set(steps) == {"/"}
    assert {cwd for _, cwd in seen} == {"/"}  # the steps as root as well


def test_a_step_after_a_green_switch_never_says_nothing_changed(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(*_args: object) -> None:
        raise KeyError("x")

    def red(*_args: object) -> None:
        raise ru.Red("current_missing")

    monkeypatch.setattr(ru, "images", crash)
    assert main(device, "all", "--commit", NEW) == 4
    assert device.lines[-1] == "release.red phase=all reason=unexpected_KeyError exit=4"
    assert current(device) == NEW
    monkeypatch.setattr(ru, "images", lambda *_args: None)
    monkeypatch.setattr(ru, "cleanup", red)
    assert main(device, "all", "--commit", OTHER) == 4
    assert device.lines[-1] == "release.red phase=all reason=current_missing exit=4"
    # a release that keeps the runner switched nothing: a later red is exit 1, nothing changed
    device.changes["runner"] = False
    monkeypatch.setattr(ru, "images", crash)
    assert main(device, "all", "--commit", "d" * 40) == 1
    assert device.lines[-1] == "release.red phase=all reason=unexpected_KeyError exit=1"
    assert current(device) == OTHER


def test_the_work_image_sources_alone_switch_only_a_device_with_work_vms(device: FakeDevice) -> None:
    sources = [*ru.WORKVM_SOURCES, "images/workvm/provision.sh"]  # what the work VM service alone reads
    template = json.dumps({"change": True, "base": OLD, "paths": sources})
    keep = json.dumps({"change": False, "base": OLD, "paths": []})
    device.plan_rc = 0
    device.plan_text = (
        f'{{"runner": {template}, "runner_migrations": {keep}, "golden": {keep}, "workvm": {template},'
        f' "workvm_host": {keep}}}\n'
    )
    assert main(device, "plan", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=switch golden=keep workvm=build host=keep" in stripped(device)
    with_workvms(device, "")  # no work VMs: no work image, and the sources change nothing the daemon reads
    device.lines.clear()
    assert main(device, "plan", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=keep golden=keep host=keep" in stripped(device)
    # together with another runner file it is a runner change there as well
    mixed = json.dumps({"change": True, "base": OLD, "paths": [*sources, "images/workvmx"]})
    device.plan_text = device.plan_text.replace(template, mixed, 1)
    device.lines.clear()
    assert main(device, "plan", "--commit", NEW) == 0
    assert f"release.plan commit={NEW[:12]} runner=switch golden=keep host=keep" in stripped(device)


def test_a_stripped_device_gets_neither_the_login_extra_nor_its_browser(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule E-62: a device without its login browser was stripped (ADR-538); a release installs the runner without
    the `login` extra and no Chromium there. A browser directory that cannot be read is red, never absent."""
    (device.home / ru.BROWSERS).rmdir()
    assert main(device, "all", "--commit", NEW) == 0
    assert device.plans[0][device.plans[0].index("--extras") + 1] == "platform"
    pip = next(call for call in device.calls if "pip" in call)
    assert pip[-1] == f"{device.base / 'releases' / NEW}[platform]"
    assert not any("playwright" in call for call in device.calls)
    original = Path.stat

    def stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == ru.BROWSERS:
            raise PermissionError(str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    assert main(device, "plan", "--commit", OTHER) == 1
    assert device.lines[-1] == "release.red phase=plan reason=browsers_unreadable exit=1"


def test_images_or_cleanup_on_their_own_after_a_switch_never_say_nothing_changed(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 0
    device.known.discard(NEW)
    device.fail["fetch"] = 1  # the plan of `images` cannot fetch: exit 1 alone would say nothing changed
    assert main(device, "images", "--commit", NEW) == 4
    assert device.lines[-1] == "release.red phase=images reason=fetch exit=4"
    device.known.add(NEW)

    def crash(_device: Any, _keep: Any) -> None:
        raise KeyError("x")

    monkeypatch.setattr(ru, "cleanup", crash)
    assert main(device, "cleanup", "--commit", NEW) == 4
    assert device.lines[-1] == "release.red phase=cleanup reason=unexpected_KeyError exit=4"
    monkeypatch.undo()
    (device.base / "current").unlink()  # `current` unreadable: not known to be switched, exit 1 as before
    device.fail["fetch"] = 1
    device.known.discard(NEW)
    assert main(device, "images", "--commit", NEW) == 1
    # not switched (current is another release): a red stays exit 1
    os.symlink(device.base / "releases" / OLD, device.base / "current")
    assert main(device, "images", "--commit", NEW) == 1


def test_a_failed_image_build_is_built_again_by_the_next_release(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 0
    device.image_rc["image"] = 1
    assert main(device, "images", "--commit", NEW) == 4
    assert "release.images.golden state=failed" in stripped(device)
    # no further image after the failed build, but the host parts still follow the switched runner
    assert not any(call[-3:] == ["workvm", "image", "build"] for call in device.calls)
    assert device.installs == [["workvm", "install", "--runner-account", "runner"]]
    assert "release.host workvm=current claude=current program=current" in stripped(device)  # by the switch
    assert device.lines[-1] == "release.red phase=images reason=image_golden_failed exit=4"
    assert json.loads((device.base / ru.BUILT).read_text(encoding="utf-8"))["golden"] == OLD  # not recorded
    device.image_rc["image"] = 0
    # the next release is compared with the commit the golden was really built from (OLD), so the change of NEW still
    # counts although OTHER itself does not touch the guest; the work image keeps its base too
    device.changes = {"runner": True, "golden": True, "workvm": False}
    assert main(device, "prepare", "--commit", OTHER) == 0
    assert main(device, "switch", "--commit", OTHER) == 0
    assert main(device, "images", "--commit", OTHER) == 0
    # (the installation ran with NEW despite the failed build: its base is NEW now)
    expected = ["--base", f"golden={OLD}", "--base", f"workvm={OLD}", "--base", f"workvm_host={NEW}", "--json"]
    assert device.plans[-1][-7:] == expected
    assert json.loads((device.base / ru.BUILT).read_text(encoding="utf-8")) == {"golden": OTHER, "workvm": OLD}
    assert "release.images.workvm state=unchanged" in stripped(device)


def test_a_failed_image_build_prints_the_tail_of_its_own_output(device: FakeDevice) -> None:
    """A build refused before its first Lima step writes no image.log: its own output is the only trace of why."""
    assert main(device, "prepare", "--commit", NEW) == 0
    assert main(device, "switch", "--commit", NEW) == 0
    device.image_rc["image"] = 1
    stdout = "".join(f"image.step step={index}\n" for index in range(45)) + "\n"
    device.image_output["image"] = (stdout, "error: image_busy\x1b[0m täst " + "x" * 500 + "\n")
    assert main(device, "images", "--commit", NEW) == 4
    start = device.lines.index(next(line for line in device.lines if line.startswith("release.images.golden state=")))
    shown = device.lines[start + 1 : start + 1 + ru.OUTPUT_LINES]
    # the last 40 non-empty lines, stdout before stderr, each one printable line of at most 400 characters
    assert shown[:2] == [
        "release.images.golden.output image.step step=6",
        "release.images.golden.output image.step step=7",
    ]
    assert shown[-1] == "release.images.golden.output " + ("error: image_busy?[0m t?st " + "x" * 500)[: ru.OUTPUT_WIDTH]
    assert len(shown) == ru.OUTPUT_LINES
    assert all(line.startswith("release.images.golden.output ") for line in shown)
    assert device.lines[-1] == "release.red phase=images reason=image_golden_failed exit=4"


# -- prepare ----------------------------------------------------------------------------------------------------


def test_prepare_clones_once_redoes_an_unfinished_release_and_installs_without_extras(device: FakeDevice) -> None:
    shutil.rmtree(device.base / "repo.git")
    (device.base / "releases" / NEW).mkdir()  # an earlier prepare that ended halfway
    conf = device.base.parent / "release.conf"
    conf.write_text(conf.read_text(encoding="utf-8") + "EXTRAS=\n", encoding="utf-8")
    assert main(device, "prepare", "--commit", NEW) == 0
    assert (device.base / "repo.git").is_dir()
    pip = next(call for call in device.calls if "pip" in call)
    assert pip[-1] == str(device.base / "releases" / NEW)
    assert not any("playwright" in call for call in device.calls)
    assert any(call[5:8] == ["git", "-C", str(device.base / "repo.git")] and "remove" in call for call in device.calls)


def test_a_changed_repo_url_applies_to_a_device_cloned_before(device: FakeDevice) -> None:
    conf = device.base.parent / "release.conf"
    conf.write_text(conf.read_text(encoding="utf-8") + "REPO_URL=https://git.invalid/agent.git\n", encoding="utf-8")
    assert main(device, "prepare", "--commit", NEW) == 0
    fetches = [call for call in device.calls if "fetch" in call and "git" in call]
    assert fetches
    assert all(call[-2:] == ["https://git.invalid/agent.git", NEW] for call in fetches)  # not the clone's `origin`


@pytest.mark.parametrize("word", ["fetch", "cat-file", "pip", "rm"])
def test_a_failing_prepare_step_is_red_and_leaves_no_marker(device: FakeDevice, word: str) -> None:
    if word == "rm":
        (device.base / "releases" / NEW).mkdir()
    if word == "cat-file":
        device.fetch_delivers = False  # the fetch ends without error but the commit is not there
    else:
        device.fail[word] = 1
    assert main(device, "prepare", "--commit", NEW) == 1
    assert not (device.base / "releases" / NEW / ru.MARKER).exists()
    reason = {"fetch": "fetch", "cat-file": "commit_unknown", "pip": "pip", "rm": "stale_release"}[word]
    assert device.lines[-1] == f"release.red phase=prepare reason={reason} exit=1"


# -- preflight --------------------------------------------------------------------------------------------------


def test_preflight_counts_warnings_and_stops_on_a_failed_check(device: FakeDevice) -> None:
    device.doctor.append({"fact": "runner.doctor.check", "name": "golden_disk", "result": "warn"})
    assert main(device, "preflight", "--commit", NEW) == 0
    assert line(device, "release.preflight").startswith(f"release.preflight active={OLD[:12]} doctor_warn=1")
    device.doctor.append({"fact": "runner.doctor.check", "name": "hub", "result": "fail"})
    assert main(device, "preflight", "--commit", NEW) == 1
    assert "release.preflight doctor_fail=hub" in device.lines
    assert device.lines[-1] == "release.red phase=preflight reason=doctor_failed exit=1"


def queue(value: str) -> dict[str, Any]:
    return {"fact": "runner.doctor.check", "name": "workvm_queue", "result": "fail", "detail": "stuck", "value": value}


@pytest.mark.parametrize(
    ("value", "passes"),
    [
        ("waiting=8,oldest_s=1798,granted_s=0", True),
        (f"waiting=8,oldest_s=1798,granted_s={ru.QUEUE_MOVES_S}", True),
        (f"waiting=8,oldest_s=1798,granted_s={ru.QUEUE_MOVES_S + 1}", False),
        ("waiting=8,oldest_s=1798,granted_s=none", False),
        ("waiting=8,oldest_s=1798", False),  # an older runner reports no grant: as before
    ],
)
def test_preflight_lets_a_busy_work_vm_queue_pass(device: FakeDevice, value: str, passes: bool) -> None:
    """ADR-953: the doctor reports the queue's facts (`stuck` beyond the runner's alarm bound, and the time since the
    queue's last grant); the preflight judges: a queue that granted a request its VM within `QUEUE_MOVES_S` moves -
    normal load, counted as a warning, no red release; one that granted nothing in that time stops it as before."""
    device.doctor.append(queue(value))
    assert main(device, "preflight", "--commit", NEW) == (0 if passes else 1)
    if passes:
        assert f"release.preflight workvm_queue_busy {value}" in device.lines
        assert line(device, "release.preflight active").startswith(f"release.preflight active={OLD[:12]} doctor_warn=1")
    else:
        assert "release.preflight doctor_fail=workvm_queue" in device.lines


def test_the_queue_bounds_are_the_runners_default_queue_time_out() -> None:
    """Review 2 of 1032fa5c: the preflight's `QUEUE_MOVES_S` and the hub's `stuck.QUEUE_TIMEOUT_SECONDS` (from which
    the stuck bound of 600 s is derived) are the runner's default request time-out: since the setting moved to the hub
    (`WORKVM_QUEUE_SECONDS` is in `config.MOVED_TO_HUB`) that is the hub's default decision `queue.workvm_s`, which the
    runner reads (`Config.workvm_queue_seconds`); a change of that default fails here until both follow it."""
    from agent_hub.capacity import stuck  # noqa: PLC0415 - the hub's rule, for the check
    from agent_hub.device import decisions  # noqa: PLC0415 - the hub's default decision, for the check
    from agent_runner import config  # noqa: PLC0415 - the runner's moved setting, for the check

    assert "WORKVM_QUEUE_SECONDS" in config.MOVED_TO_HUB
    default = decisions.FORMER_DEFAULTS[(None, "queue.workvm_s")]
    assert default == 900
    assert ru.QUEUE_MOVES_S == stuck.QUEUE_TIMEOUT_SECONDS == default


def test_preflight_judges_only_a_stuck_work_vm_queue(device: FakeDevice) -> None:
    """Another failed check with a value of the same shape, or the queue's `unknown`, is never let through."""
    device.doctor.append({**queue("granted_s=0"), "name": "hub"})
    assert main(device, "preflight", "--commit", NEW) == 1
    assert "release.preflight doctor_fail=hub" in device.lines
    device.doctor[-1] = {**queue("granted_s=0"), "detail": "unknown"}
    assert main(device, "preflight", "--commit", NEW) == 1
    assert "release.preflight doctor_fail=workvm_queue" in device.lines


def test_preflight_runs_the_doctor_with_the_home_launchd_gives_the_daemon(device: FakeDevice) -> None:
    """10.12.: a plist without `HOME` (the installers write none; launchd sets it for a `UserName` job) made the
    doctor of the preflight fail `lima` and `vz` on a healthy device, because `env -i` dropped the `HOME` of `sudo -H`
    and `limactl` stops without it. The doctor gets the account's variables below the plist's, as launchd builds
    them."""
    assert "HOME" not in plistlib.loads(device.plist.read_bytes())["EnvironmentVariables"]
    assert main(device, "preflight", "--commit", NEW) == 0
    assert line(device, "release.preflight").startswith(f"release.preflight active={OLD[:12]} doctor_warn=0")
    assert device.looked_up == ["runner"]  # the account the plist names
    assert device.doctor_env == [
        f"AGENT_RUNNER_HOME={device.home}", "AGENT_RUNNER_WORKVM_DISK_QUOTA_GIB=400", "HOME=/var/runner-home",
        "LOGNAME=runner", "PATH=/usr/bin", "SHELL=/bin/zsh", "USER=runner",
    ]  # fmt: skip
    # without them (the environment before this change) the same healthy device fails as on 10.12.
    device.accounts = {}
    assert main(device, "preflight", "--commit", NEW) == 1
    assert "release.preflight doctor_fail=lima,vz" in device.lines
    assert device.lines[-1] == "release.red phase=preflight reason=doctor_failed exit=1"
    # a variable the plist sets wins over the account's, as with launchd
    device.accounts = {"HOME": "/var/runner-home", "SHELL": "/bin/zsh"}
    data = plistlib.loads(device.plist.read_bytes())
    data["EnvironmentVariables"]["HOME"] = "/var/elsewhere-home"
    device.plist.write_bytes(plistlib.dumps(data))
    device.lines.clear()
    assert main(device, "preflight", "--commit", NEW) == 0
    assert "HOME=/var/elsewhere-home" in device.doctor_env
    assert "HOME=/var/runner-home" not in device.doctor_env


def test_the_account_comes_from_the_account_database(monkeypatch: pytest.MonkeyPatch) -> None:
    import pwd  # noqa: PLC0415 - only this test reads the real account database

    me = pwd.getpwuid(os.getuid())
    assert ru.System().account(me.pw_name) == {
        "HOME": me.pw_dir, "USER": me.pw_name, "LOGNAME": me.pw_name, "SHELL": me.pw_shell,
    }  # fmt: skip
    with pytest.raises(ru.Red) as raised:
        ru._account("no-such-runner-account-x")
    assert raised.value.reason == "account_unknown"
    # each variable from its own field of the entry (the real account may share a value with a default)
    entry = pwd.struct_passwd(("runner", "*", 501, 20, "Runner", "/var/runner-home", "/bin/zsh"))
    monkeypatch.setattr(ru.pwd, "getpwnam", lambda name: entry if name == "runner" else pwd.getpwnam(name))
    assert ru._account("runner") == {
        "HOME": "/var/runner-home", "USER": "runner", "LOGNAME": "runner", "SHELL": "/bin/zsh",
    }  # fmt: skip


def test_an_unknown_runner_account_is_a_red_preflight(device: FakeDevice) -> None:
    def unknown(_name: str) -> dict[str, str]:
        raise ru.Red("account_unknown")

    system = device.system()
    system.account = unknown
    given = [part for setting in settings(device) for part in ("--set", setting)]
    assert ru.main(["preflight", "--commit", NEW, *given, "--plist", str(device.plist)], system) == 1
    assert device.lines[-1] == "release.red phase=preflight reason=account_unknown exit=1"
    assert not any("doctor" in call for call in device.calls)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("disk", "disk_low"),
        ("never", "hub_never_connected"),
        ("status_not_ok", "runner_status_failed"),
        ("status_empty", "runner_status_unreadable"),
        ("status_garbage", "runner_status_unreadable"),
        ("status_no_facts", "runner_status_unreadable"),
        ("no_current", "current_missing"),
        ("bad_current", "current_invalid"),
    ],
)
def test_preflight_is_red_before_anything_changed(device: FakeDevice, change: str, reason: str) -> None:
    if change == "disk":
        device.free = 1.0
    elif change == "never":
        device.last_connect.unlink()
    elif change == "status_not_ok":
        device.status_ok = False
    elif change.startswith("status_"):
        device.status_text = {"status_empty": "", "status_garbage": "{\n", "status_no_facts": '{"ok": true}\n'}[change]
    elif change == "no_current":
        (device.base / "current").unlink()
    else:
        (device.base / "current").unlink()
        os.symlink(device.base / "releases" / "elsewhere", device.base / "current")
    assert main(device, "preflight", "--commit", NEW) == 1
    assert device.lines[-1] == f"release.red phase=preflight reason={reason} exit=1"


# -- configuration and plist ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("RELEASE_BASE=/x\nnot a line\n", "conf_invalid"),
        ("RELEASE_BASE=/x\nPYTHON=p\n", "conf_invalid"),  # another layout than the daemon starts from
        ("release_base=/x\nPYTHON=p\n", "conf_invalid"),
        ("RELEASE_BASE=/x\n", "conf_invalid"),
        ('RELEASE_BASE=/x\nPYTHON=p\nIMAGES="golden other"\n', "conf_invalid"),
        ("RELEASE_BASE=/x\nPYTHON=p\nDRAIN_WAIT_S=soon\n", "conf_invalid"),
        ("RELEASE_BASE=/x\nPYTHON=p\nDRAIN_WAIT_S=901\nHEALTH_TIMEOUT_S=10\n", "conf_invalid"),
        ("RELEASE_BASE=/x\nPYTHON=p\nDRAIN_WAIT_S=900\n", "conf_invalid"),
        ("RELEASE_BASE=/x\nPYTHON=p\nDRAIN_WAIT_S=480\n", "conf_invalid"),  # 480 + 30 + 30 + 600 + 60 = 1200
        # lines a shell would read differently (`CONF_LINE`)
        ("RELEASE_BASE=/x\nPYTHON=p\nEXTRAS = platform\n", "conf_invalid"),
        ("RELEASE_BASE=/x\nPYTHON=p\nIMAGES=golden workvm\n", "conf_invalid"),
        ("RELEASE_BASE=/x\nPYTHON=p\nIMAGES='golden workvm'\n", "conf_invalid"),
        ("RELEASE_BASE=$HOME/x\nPYTHON=p\n", "conf_invalid"),
        ('RELEASE_BASE="/x\nPYTHON=p\n', "conf_invalid"),
        ('RELEASE_BASE="/x"y\nPYTHON=p\n', "conf_invalid"),
        ("RELEASE_BASE=/x # base\nPYTHON=p\n", "conf_invalid"),
        ("RELEASE_BASE=/x;y\nPYTHON=p\n", "conf_invalid"),
        ("RELEASE_BASE=/x\nPYTHON=\n", "conf_invalid"),
        ("RELEASE_BASE=~/x\nPYTHON=p\n", "conf_invalid"),
        ("RELEASE_BASE=/x\r\nPYTHON=p\r\n", "conf_invalid"),
        ("RELEASE_BASE=/x\x0cPYTHON=p\n", "conf_invalid"),
        ("RELEASE_BASE=/x\nPYTHON=p\nHEALTH_TIMEOUT_S=²\n", "conf_invalid"),
    ],
)
def test_a_wrong_configuration_is_red(device: FakeDevice, text: str, reason: str) -> None:
    (device.base.parent / "release.conf").write_text(text, encoding="utf-8")
    assert main(device, "preflight", "--commit", NEW) == 1
    assert device.lines[-1] == f"release.red phase=preflight reason={reason} exit=1"


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (None, "plist_missing"),
        (b"not a plist", "plist_missing"),
        ({"UserName": 5}, "plist_invalid"),
        ({"UserName": "runner", "EnvironmentVariables": {}, "ProgramArguments": ["x"]}, "plist_invalid"),
        (
            {"UserName": "runner", "EnvironmentVariables": {"AGENT_RUNNER_HOME": "/h"}, "ProgramArguments": []},
            "plist_invalid",
        ),
        (
            {"UserName": "runner", "EnvironmentVariables": {"AGENT_RUNNER_HOME": "/h"}, "ProgramArguments": ["/v/py"]},
            "not_switched_over",
        ),
    ],
)
def test_a_daemon_not_installed_from_current_is_red(device: FakeDevice, data: Any, reason: str) -> None:
    plist = device.base / "plist"
    if data is None:
        plist.unlink()
    elif isinstance(data, bytes):
        plist.write_bytes(data)
    else:
        plist.write_bytes(plistlib.dumps(data))
    assert main(device, "preflight", "--commit", NEW) == 1
    assert device.lines[-1] == f"release.red phase=preflight reason={reason} exit=1"


# -- adopt: a device switches over by itself ------------------------------------------------------------------------


def legacy(device: FakeDevice, tmp_path: Path) -> list[str]:
    """The device as `service install` left it: the plist starts the venv of its installation (an editable install of a
    checkout of `OLD`), no release layout, and the release command passes no setting. Returns the arguments that name
    the plist."""
    install = tmp_path / "install"
    (install / ".venv/bin").mkdir(parents=True)
    (install / ".venv/pyvenv.cfg").write_text(
        "home = /opt\nexecutable = /opt/Cellar/3.12.1/python3.12\nversion = 3.12.1\n", encoding="utf-8"
    )
    plist = device.base / "plist"
    data = plistlib.loads(plist.read_bytes())
    data["ProgramArguments"][0] = str(install / ".venv/bin/python")
    plist.write_bytes(plistlib.dumps(data))
    device.source = str(install / "src/agent_runner/__init__.py")
    device.base = tmp_path / ru.DEFAULT_BASE  # beside the runner home
    return ["--plist", str(plist)]


def test_the_first_release_switches_a_device_over_without_a_step_by_hand(device: FakeDevice, tmp_path: Path) -> None:
    args = legacy(device, tmp_path)
    plist = Path(args[-1])
    assert ru.main(["adopt", "--commit", NEW, *args], device.system()) == 0
    assert line(device, "release.adopt").startswith(f"release.adopt commit={OLD[:12]} state=switched_over")
    assert current(device) == OLD
    assert (device.base / "releases" / OLD / ru.MARKER).is_file()
    program = plistlib.loads(plist.read_bytes())["ProgramArguments"]
    assert program == [str(device.base / "current/.venv/bin/python"), "-m", "agent_runner", "run"]
    assert not any(call[0] == "launchctl" and call[1] in ("bootout", "bootstrap") for call in device.calls)
    assert device.started == OLD  # nothing restarted: the daemon runs on, the same commit
    # the next release runs on it with the base from the plist and the Python of the running venv; adopt: nothing
    (device.base / "releases" / OLD / ".venv/pyvenv.cfg").write_text("executable = /opt/python3.12\n", encoding="utf-8")
    device.lines.clear()
    assert ru.main(["all", "--commit", NEW, *args], device.system()) == 0
    assert line(device, "release.adopt").startswith("release.adopt state=adopted")
    assert (current(device), device.started) == (NEW, NEW)


@pytest.mark.parametrize(
    ("trouble", "reason"),
    [("wheel", "adopt_source"), ("sha", "adopt_source"), ("dirty", "adopt_dirty"), ("plist", "adopt_plist")],
)
def test_a_device_that_cannot_be_adopted_stays_as_it_is(
    device: FakeDevice, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trouble: str, reason: str
) -> None:
    args = legacy(device, tmp_path)
    plist = Path(args[-1])
    before = plist.read_bytes()
    if trouble == "wheel":
        device.source = ""  # not an editable install of a checkout
    elif trouble == "sha":
        device.source_sha = "not-a-commit"
    elif trouble == "dirty":
        device.source_dirty = " M src/agent_runner/cli.py\n"  # the daemon does not run that commit
    else:
        original = os.replace

        def replace(source: Any, target: Any) -> None:
            if str(target) == str(plist):
                raise PermissionError(str(target))
            original(source, target)

        monkeypatch.setattr(ru.os, "replace", replace)
    assert ru.main(["adopt", "--commit", NEW, *args], device.system()) == 1
    assert device.lines[-1] == f"release.red phase=adopt reason={reason} exit=1"
    assert plist.read_bytes() == before  # the daemon keeps starting its installation
    assert not any(call[0] == "launchctl" and call[1] == "bootout" for call in device.calls)
    if trouble == "plist":  # the next run takes the release prepared before as it is
        monkeypatch.undo()
        pips = sum("pip" in call for call in device.calls)
        assert ru.main(["adopt", "--commit", NEW, *args], device.system()) == 0
        assert sum("pip" in call for call in device.calls) == pips
        program = plistlib.loads(plist.read_bytes())["ProgramArguments"][0]
        assert program == str(device.base / "current/.venv/bin/python")


def test_the_python_of_new_releases_is_the_one_of_the_running_venv(tmp_path: Path) -> None:
    interpreter = tmp_path / ".venv/bin/python"
    interpreter.parent.mkdir(parents=True)
    config = tmp_path / ".venv/pyvenv.cfg"
    with pytest.raises(ru.Red, match="python_unknown"):
        ru.venv_python(interpreter)  # no pyvenv.cfg
    # Homebrew: `home` is the stable `opt` link, `executable` the versioned folder an upgrade removes - `home` wins
    config.write_text(
        "home = /opt/homebrew/opt/python@3.12/bin\n"
        "executable = /opt/homebrew/Cellar/python@3.12/3.12.8/bin/python3.12\nversion = 3.12.8\n",
        encoding="utf-8",
    )
    assert ru.venv_python(interpreter) == "/opt/homebrew/opt/python@3.12/bin/python3.12"
    config.write_text("home = /opt/py/bin\n", encoding="utf-8")  # no `version`: the unversioned name
    assert ru.venv_python(interpreter) == "/opt/py/bin/python3"
    config.write_text("executable = /opt/py/bin/python3.12\n", encoding="utf-8")  # no `home`
    assert ru.venv_python(interpreter) == "/opt/py/bin/python3.12"
    for text in ("version = 3.12\n", "home = relative\n"):
        config.write_text(text, encoding="utf-8")
        with pytest.raises(ru.Red, match="python_unknown"):
            ru.venv_python(interpreter)
    config.write_bytes(b"home = /opt\xff\n")
    with pytest.raises(ru.Red, match="python_unknown"):
        ru.venv_python(interpreter)


# -- cleanup, usage and the entry point -------------------------------------------------------------------------


def test_cleanup_keeps_current_and_previous_and_needs_no_release_directory(device: FakeDevice) -> None:
    (device.base / "releases" / NEW).mkdir()
    (device.base / "releases" / OTHER).mkdir()
    os.symlink(device.base / "releases" / NEW, device.base / "previous")
    assert main(device, "cleanup", "--commit", OLD) == 0
    assert sorted(path.name for path in (device.base / "releases").iterdir()) == [OLD, NEW]
    assert line(device, "release.cleanup").startswith("release.cleanup removed=1")
    (device.base / "previous").unlink()
    os.symlink(device.base / "elsewhere", device.base / "previous")  # not a release: keeps nothing
    shutil.rmtree(device.base / "releases")
    device.lines.clear()
    assert main(device, "cleanup", "--commit", OLD) == 0
    assert line(device, "release.cleanup").startswith("release.cleanup removed=0")


def test_an_unreadable_previous_link_is_never_taken_for_absent(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    (device.base / "releases" / NEW).mkdir()
    os.symlink(device.base / "releases" / NEW, device.base / "previous")
    original = os.readlink

    def readlink(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path) == str(device.base / "previous"):
            raise PermissionError(str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(ru.os, "readlink", readlink)
    # (`current` names the commit: its runner runs, so the red is exit 4, never "nothing changed")
    assert main(device, "cleanup", "--commit", OLD) == 4
    assert device.lines[-1] == "release.red phase=cleanup reason=previous_unreadable exit=4"
    assert (device.base / "releases" / NEW).is_dir()  # the way back stays


def test_a_status_that_hangs_after_the_stop_starts_the_old_release_again(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0
    device.hang = OLD  # the old release's `status` does not end: only a probe with a timeout comes back
    assert main(device, "switch", "--commit", NEW) == 1
    assert device.lines[-1] == "release.red phase=switch reason=runner_status_unreadable exit=1"
    assert (current(device), device.started, device.resumed) == (OLD, OLD, [OLD])


def test_cleanup_keeps_the_release_it_is_given(device: FakeDevice) -> None:
    assert main(device, "prepare", "--commit", NEW) == 0  # prepared, not yet switched
    assert main(device, "cleanup", "--commit", NEW) == 0
    assert sorted(path.name for path in (device.base / "releases").iterdir()) == [OLD, NEW]


def test_prepare_never_removes_the_running_release(device: FakeDevice) -> None:
    (device.base / "releases" / OLD / ru.MARKER).unlink()  # the switch-over by hand forgot the marker
    assert main(device, "prepare", "--commit", OLD) == 0  # the running commit: nothing to deliver, nothing touched
    assert f"release.prepare commit={OLD[:12]} state=not_needed" in stripped(device)
    (device.base / ru.BUILT).unlink()  # its images unknown: they are to be built with the running release
    assert main(device, "prepare", "--commit", OLD) == 1
    assert device.lines[-1] == "release.red phase=prepare reason=current_not_prepared exit=1"
    assert (device.base / "releases" / OLD / ".venv").is_dir()
    assert not any("rm" in Path(call[5]).name for call in device.calls if call[0] == "sudo")
    (device.base / "current").unlink()  # no `current` at all: no plan, nothing prepared
    assert main(device, "prepare", "--commit", OLD) == 1
    assert device.lines[-1] == "release.red phase=prepare reason=current_missing exit=1"


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["deploy", "--commit", NEW],
        ["all"],
        ["all", "--commit", "HEAD"],
        ["images", "--commit", NEW, "--previous", "x"],
    ],
)
def test_usage_errors_exit_64(device: FakeDevice, argv: list[str]) -> None:
    assert ru.main(argv, device.system()) == 64


def test_the_script_runs_as_a_program(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["runner_update.py", "preflight", "--commit", NEW, "--set", "IMAGES=other"])
    previous = signal.getsignal(signal.SIGHUP)
    try:
        with pytest.raises(SystemExit) as ended:
            runpy.run_path(str(SCRIPT), run_name="__main__")
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN  # a dropped SSH session does not end a switch
    finally:
        signal.signal(signal.SIGHUP, previous)
    assert ended.value.code == 1
    assert capsys.readouterr().out == "release.red phase=preflight reason=conf_invalid exit=1\n"


class GoneCaller:
    """stdout of a release command whose SSH connection dropped."""

    def write(self, _text: str) -> int:
        raise BrokenPipeError

    def flush(self) -> None:
        raise BrokenPipeError


def test_lines_go_to_the_device_log_and_a_caller_that_went_away_costs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "release.log"
    monkeypatch.setattr(ru, "LOG_PATH", log)
    ru._out("release.switch state=running")
    assert capsys.readouterr().out == "release.switch state=running\n"
    monkeypatch.setattr(sys, "stdout", GoneCaller())
    ru._out("release.green phase=switch")  # no error: the step goes on
    assert log.read_text(encoding="utf-8") == "release.switch state=running\nrelease.green phase=switch\n"
    monkeypatch.undo()  # the caller is back
    monkeypatch.setattr(ru, "LOG_PATH", tmp_path)  # a directory: the log cannot be written, the caller still gets it
    ru._out("release.red phase=switch")
    assert capsys.readouterr().out == "release.red phase=switch\n"


def test_the_real_system_runs_commands_and_reads_the_disk(tmp_path: Path) -> None:
    system = ru.System()
    done = system.run([sys.executable, "-c", "import sys; print(sys.stdin.read() or 'ok')"])
    assert (done.returncode, done.stdout) == (0, "ok\n")
    assert system.free_gib(tmp_path) > 0
    assert system.executable(Path(sys.executable))
    assert not system.executable(tmp_path / "pg_ctl")


# -- the central executor on the hub host (systemd) -----------------------------------------------------------------

PLAYWRIGHT = "1.55.0"
IMAGE = "sha256:" + "cd" * 32
NEW_PLAYWRIGHT = "1.56.0"
NEW_IMAGE = "sha256:" + "ef" * 32
"""The login image a release of a newer Playwright is built with (central-executor.md §12 step 1)."""
PG_CTL = Path(ru.PG_LINUX_DIRS[0]) / "pg_ctl"
CLAUDE_URL = "https://releases.example/claude-code-linux-arm64.tgz"


def claude_tarball(version: str) -> bytes:
    """The native package of Claude Code: its fake program is what its `--version` prints."""
    return tarball([(ru.CLAUDE_MEMBER, f"{version} (Claude Code)\n".encode()), ("package/package.json", b"{}")])


def unit_text(base: Path, home: Path, program: Sequence[str] | None = None) -> str:
    """The unit as `agent-runner service install --profile platform` writes it (`agent_runner.service.unit_text`):
    the service account, its runtime directory, the container sandbox and the image ID of the login containers."""
    env = {
        "AGENT_RUNNER_HOME": str(home),
        "AGENT_RUNNER_LOGIN_SANDBOX": "container",
        ru.LOGIN_IMAGE: IMAGE,
        "HOME": "/home/agentrun",
        "PATH": "/usr/bin",
        "XDG_RUNTIME_DIR": "/run/user/1500",
        "AGENT_RUNNER_NOTE": 'a "quoted" 100% value',
    }
    words = program or [str(base / "current/.venv/bin/python"), "-m", "agent_runner", "run"]
    return "\n".join(
        [
            "[Unit]",
            "Description=agent.dfx.swiss runner (central executor)",
            "",
            "[Service]",
            "Type=simple",
            "User=agentrun",
            "Group=1500",
            "ExecStart=" + " ".join(ru.unit_quote(word) for word in words),
            "Restart=always",
            *(f"Environment={ru.unit_quote(f'{key}={value}')}" for key, value in sorted(env.items())),
            "",
            "[Install]",
            "WantedBy=multi-user.target",
            "",
        ]
    )


class FakeHubHost(FakeDevice):
    """The hub host's Linux VM as the script sees it: the runner as a systemd unit of the service account `agentrun`,
    no VM, no login browser on the host, PostgreSQL below `PG_LINUX_DIRS`, the login image in the account's rootless
    engine with the label `label`, and the release's Playwright `playwright`."""

    def __init__(self, base: Path, home: Path) -> None:
        super().__init__(base, home)
        shutil.rmtree(home / ru.BROWSERS)  # the browser of a login runs in its container
        self.plist = base / "unit"
        self.machine = "aarch64"
        self.labels = {IMAGE: PLAYWRIGHT, NEW_IMAGE: NEW_PLAYWRIGHT}
        """The label `agent.login.playwright` of each image in the service account's rootless engine."""
        self.screens = {IMAGE: "window", NEW_IMAGE: "window"}
        """The label `agent.login.screen` of each image (`window`: its browser runs with a window)."""
        self.playwright = PLAYWRIGHT
        self.docker_rc = 0
        self.executables = {PG_CTL}
        self.pg_ctl: list[str] = []
        """The `pg_ctl` of every stop of the cluster."""
        self.reloads = 0
        self.inspected: list[str] = []
        """Every image whose label was read."""
        self.claude_bin = base.parent / "local-bin" / "claude"
        """`HUB_CLAUDE` of the host (`System.hub_claude`): the program the daemon's `PATH` finds first."""
        self.claude_bin.parent.mkdir()
        self.claude_hidden = False
        """The daemon's `PATH` finds another `claude` (`claude`) before `claude_bin`."""
        self.tarballs[CLAUDE_URL] = claude_tarball(self.pin)
        self.accounts_used: set[str] = set()
        """The accounts the runner steps ran as (`sudo -u`)."""

    def pins(self, **changed: object) -> None:
        """`images/versions.json` of every commit with the pinned native package of Claude Code; `changed` replaces
        entries."""
        digest = hashlib.sha256(claude_tarball(self.pin)).hexdigest()
        self.pin_text = json.dumps(
            {
                "claude_code": self.pin,
                "claude_code_native_tarball_url": CLAUDE_URL,
                "claude_code_native_tarball_sha256": digest,
                **changed,
            }
        )

    def host_claude(self, argv: list[str]) -> Any:
        program = self.claude_bin
        if argv[-2:] == [str(program.with_name(".claude.new")), "--version"]:  # the new program, not yet in place
            program = Path(argv[-2])
            assert stat.S_IMODE(program.stat().st_mode) == 0o755
        elif self.claude_hidden or not program.exists():
            return super().host_claude(argv)
        elif argv[-1] == "command -v claude":
            return ru.Done(0, f"{program}\n")
        text = program.read_text(encoding="utf-8")
        return ru.Done(126, "", text) if text.startswith("Exec format error") else ru.Done(0, text)

    def system(self) -> Any:
        found = super().system()
        found.hub_claude = self.claude_bin
        found.system_name = lambda: "Linux"
        found.executable = lambda path: path in self.executables
        return found

    def run(self, argv: Sequence[str]) -> Any:
        argv = list(argv)
        if argv[:3] == ["sudo", "-u", "agentrun"]:  # the unit's service account: the fake's runner account
            self.accounts_used.add("agentrun")
            argv[2] = "runner"
        if argv[0] == "systemctl":
            self.calls.append(argv)
            return self.systemctl(argv[1:])
        return super().run(argv)

    def systemctl(self, args: list[str]) -> Any:  # noqa: PLR0911 - one answer per systemctl command
        failed = self.once(args)
        if failed is not None:
            return ru.Done(failed)
        if args == ["daemon-reload"]:
            self.reloads += 1
            return ru.Done(0)
        if args == ["stop", ru.UNIT_NAME]:
            return self.launchctl(["bootout", f"system/{ru.LABEL}"])
        if args == ["start", ru.UNIT_NAME]:
            return self.launchctl(["bootstrap", "system", str(self.plist)])
        assert args == ["show", ru.UNIT_NAME, "--property=ActiveState,SubState"], args
        if not self.loaded:
            return ru.Done(0, "ActiveState=inactive\nSubState=dead\n")
        if self.started is None:
            return ru.Done(0, "ActiveState=activating\nSubState=auto-restart\n")
        return ru.Done(0, "ActiveState=active\nSubState=running\n")

    def as_user(self, argv: list[str]) -> Any:
        for index, word in enumerate(argv):
            if word.endswith("/pg_ctl"):  # the cluster's stop with the `pg_ctl` the release found
                self.pg_ctl.append(word)
                argv = [*argv[:index], "pg_ctl", *argv[index + 1 :]]
        return super().as_user(argv)

    def runner(self, argv: list[str]) -> Any:
        if argv[-2:] == [str(self.claude_bin.with_name(".claude.new")), "--version"]:
            return self.host_claude(argv)
        if "docker" in argv:  # the login image in the service account's rootless engine
            assert "DOCKER_HOST=unix:///run/user/1500/docker.sock" in argv
            image = argv[-1]
            assert argv[argv.index("docker") :] == [
                "docker", "image", "inspect", "--format",
                '{{index .Config.Labels "agent.login.playwright"}}|{{index .Config.Labels "agent.login.screen"}}',
                image,
            ]  # fmt: skip
            self.inspected.append(image)
            shown = f"{self.labels.get(image, '')}|{self.screens.get(image, '')}\n"
            return ru.Done(self.docker_rc, shown if self.docker_rc == 0 else "", "")
        if ru.PLAYWRIGHT_VERSION in argv:  # the `login` extra's Playwright of the release
            return ru.Done(0, self.playwright)
        return super().runner(argv)


@pytest.fixture
def hub_host(tmp_path: Path) -> FakeHubHost:
    base = tmp_path / "base"
    home = tmp_path / "home"
    (home / "pg" / "data").mkdir(parents=True)
    (home / "pg" / "data" / "PG_VERSION").write_text("17\n", encoding="utf-8")
    (base / "releases" / OLD / ".venv" / "bin").mkdir(parents=True)
    (base / "releases" / OLD / ru.MARKER).touch()
    (base / "releases" / OLD / ru.DRAIN_MODULE).parent.mkdir(parents=True)
    (base / "releases" / OLD / ru.DRAIN_MODULE).touch()
    (base / "repo.git").mkdir()
    os.symlink(base / "releases" / OLD, base / "current")
    (base / "unit").write_text(unit_text(base, home), encoding="utf-8")
    (tmp_path / "release.conf").write_text(
        f'RELEASE_BASE="{base}"\nPYTHON=/usr/bin/python3.12\nHEALTH_TIMEOUT_S=20\n', encoding="utf-8"
    )
    fake = FakeHubHost(base, home)
    fake.versions(base / "releases" / OLD)
    fake.started = OLD
    fake.connect()
    fake.pid.write_text("1\n", encoding="utf-8")
    return fake


def on_hub_host(device: FakeHubHost, *args: str) -> int:
    given = [part for setting in settings(device) for part in ("--set", setting)]
    code: int = ru.main([*args, *given, "--unit", str(device.plist)], device.system())
    return code


def test_the_release_updates_the_central_executor_on_the_hub_host(hub_host: FakeHubHost) -> None:
    """The release command updates the hub host with the runners (central-executor.md §2): its systemd unit is
    stopped, the store copied, `current` switched and the unit started; it builds no image, installs no work VM and no
    Chromium, keeps the `login` extra, and the second program's login is `not_pinned` while the release (this fake
    one) pins no Linux build of it."""
    (hub_host.base / "releases" / OTHER).mkdir()  # an older release that goes at the cleanup
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 0
    assert (current(hub_host), hub_host.started) == (NEW, NEW)
    assert hub_host.plans[0] == [
        "--repo", str(hub_host.base / "repo.git"), "--to", NEW, "--base", f"runner={OLD}", "--extras", "platform,login",
        "--json",
    ]  # fmt: skip
    assert [found.split(" seconds=")[0] for found in hub_host.lines] == [
        "release.adopt state=adopted",
        f"release.component runner change base={OLD[:12]} paths=1 first=src/runner.py",
        f"release.plan commit={NEW[:12]} runner=switch host=keep",
        f"release.preflight active={OLD[:12]} doctor_warn=0",
        f"release.prepare commit={NEW[:12]} state=prepared",
        f"release.switch commit={NEW[:12]} previous={OLD[:12]} drain=drained state=running",
        f"release.images commit={NEW[:12]} state=unchanged",
        "release.host workvm=not_installed claude=current program=not_pinned",
        "release.cleanup removed=1",
        "release.green phase=all",
    ]
    assert not any(call[0] == "launchctl" for call in hub_host.calls)
    services = [call[1] for call in hub_host.calls if call[0] == "systemctl" and call[1] != "show"]
    assert services == ["stop", "daemon-reload", "start"]  # a start always loads the unit on disk first
    clone = next(call for call in hub_host.calls if call[5:6] == ["/bin/cp"])
    assert clone[5:] == [
        "/bin/cp",
        "-a",
        "--reflink=auto",
        str(hub_host.home / "pg"),
        str(hub_host.home / ru.STORE_CLONE),
    ]
    assert hub_host.pg_ctl == [str(PG_CTL)]  # as the runner finds it: the unit's PATH names no PostgreSQL
    assert not any("playwright" in call and "install" in call for call in hub_host.calls)  # no Chromium on the host
    pip = next(call for call in hub_host.calls if "pip" in call)
    assert pip[-1] == f"{hub_host.base / 'releases' / NEW}[platform,login]"
    assert not any(call[-3:] == ["agent_runner", "image", "build"] for call in hub_host.calls)
    assert hub_host.installs == []
    assert hub_host.fetched == []  # no download of a login program without a pin for the host
    assert hub_host.accounts_used == {"agentrun"}  # every runner step as the unit's service account
    assert hub_host.looked_up[0] == "agentrun"


@pytest.mark.parametrize(
    ("trouble", "reason", "shown"),
    [
        ("label", "login_image_stale", "1.54.0"),
        ("no_label", "login_image_stale", "none"),
        ("docker", "login_image_unreadable", None),
        ("playwright", "login_image_unreadable", None),
        ("runtime", "login_image_unreadable", None),
    ],
)
def test_a_login_image_of_another_playwright_stops_the_switch_before_anything_changes(
    hub_host: FakeHubHost, trouble: str, reason: str, shown: str | None
) -> None:
    """The runner refuses a login image whose label is not its own Playwright version, so every login would fail after
    the switch: the switch is red before the drain, nothing changed (exit 1) - also when the label, the release's
    Playwright or the account's runtime directory cannot be read. With the image of the release it goes."""
    text = hub_host.plist.read_text(encoding="utf-8")
    if trouble == "label":
        hub_host.labels[IMAGE] = "1.54.0"
    elif trouble == "no_label":
        hub_host.labels[IMAGE] = ""
    elif trouble == "docker":
        hub_host.docker_rc = 1
    elif trouble == "playwright":
        hub_host.playwright = "unknown"
    else:
        hub_host.plist.write_text(
            "\n".join(line for line in text.splitlines() if "XDG_RUNTIME_DIR" not in line) + "\n", encoding="utf-8"
        )
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 1
    assert hub_host.lines[-1] == f"release.red phase=all reason={reason} exit=1"
    if shown is not None:
        assert f"release.switch login_image={shown} wanted={PLAYWRIGHT}" in hub_host.lines
    assert (current(hub_host), hub_host.started) == (OLD, OLD)
    assert not any(call[:2] == ["systemctl", "stop"] or "drain" in call for call in hub_host.calls)
    hub_host.labels[IMAGE], hub_host.docker_rc, hub_host.playwright = PLAYWRIGHT, 0, PLAYWRIGHT
    hub_host.plist.write_text(text, encoding="utf-8")
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 0
    assert current(hub_host) == NEW


@pytest.mark.parametrize("screen", ["", "none"])
def test_a_login_image_with_a_headless_browser_stops_the_switch_before_anything_changes(
    hub_host: FakeHubHost, screen: str
) -> None:
    """2026-12-24: an image built before its browser got a window runs a headless browser, whose check for humans the
    provider repeats after every answer; the runner refuses it (`image_screen`), so the switch is red before the drain
    and nothing changed (exit 1). With an image of the release it goes."""
    hub_host.screens[IMAGE] = screen
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 1
    assert hub_host.lines[-1] == "release.red phase=all reason=login_image_stale exit=1"
    assert f"release.switch login_image_screen={screen or 'none'} wanted=window" in hub_host.lines
    assert (current(hub_host), hub_host.started) == (OLD, OLD)
    assert not any(call[:2] == ["systemctl", "stop"] or "drain" in call for call in hub_host.calls)
    hub_host.screens[IMAGE] = "window"
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 0
    assert current(hub_host) == NEW


def test_a_new_playwright_runs_with_the_image_of_the_release_written_after_the_stop(hub_host: FakeHubHost) -> None:
    """Review 1 of 213ceed: a release of another Playwright version names its image with `LOGIN_CONTAINER_IMAGE`; the
    unit is not touched before the release (the old release's doctor in the preflight and the old daemon would refuse
    the new image). The switch checks the named image, writes it into the unit only after the old daemon stopped and
    before the new one starts, and the preflight ran with the old image."""
    hub_host.playwright = NEW_PLAYWRIGHT
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 1  # the unit's image is of the old version
    assert hub_host.lines[-1] == "release.red phase=all reason=login_image_stale exit=1"
    assert ru.read_unit(hub_host.plist)["EnvironmentVariables"][ru.LOGIN_IMAGE] == IMAGE
    hub_host.calls.clear()
    assert on_hub_host(hub_host, "all", "--commit", NEW, "--set", f"LOGIN_CONTAINER_IMAGE={NEW_IMAGE}") == 0
    assert ru.read_unit(hub_host.plist)["EnvironmentVariables"][ru.LOGIN_IMAGE] == NEW_IMAGE
    assert hub_host.inspected[-1] == NEW_IMAGE
    # the former image on the same line: the way back by hand takes it from the release log
    assert f"release.switch login_image_set={NEW_IMAGE} former={IMAGE}" in hub_host.lines
    services = [call[1] for call in hub_host.calls if call[0] == "systemctl" and call[1] != "show"]
    assert services == ["stop", "daemon-reload", "daemon-reload", "start"]  # the image's write, then the start's
    doctor = next(index for index, call in enumerate(hub_host.calls) if "doctor" in call)
    stop = next(index for index, call in enumerate(hub_host.calls) if call[:2] == ["systemctl", "stop"])
    assert doctor < stop  # the preflight's doctor ran while the unit still named the old image
    assert f"{ru.LOGIN_IMAGE}={IMAGE}" in hub_host.doctor_env
    # the same release again: the unit names the image already, nothing is written
    hub_host.calls.clear()
    assert on_hub_host(hub_host, "all", "--commit", NEW, "--set", f"LOGIN_CONTAINER_IMAGE={NEW_IMAGE}") == 0
    assert not any(call[:2] == ["systemctl", "daemon-reload"] for call in hub_host.calls)


@pytest.mark.parametrize("before", [IMAGE, None])
def test_the_way_back_puts_the_former_login_image_back(hub_host: FakeHubHost, before: str | None) -> None:
    """Review 1 of 213ceed: an unhealthy release goes back to the previous one with the image it ran with (or none, when
    the unit named none)."""
    if before is None:
        text = hub_host.plist.read_text(encoding="utf-8")
        hub_host.plist.write_text(
            "\n".join(line for line in text.splitlines() if ru.LOGIN_IMAGE not in line) + "\n", encoding="utf-8"
        )
    hub_host.playwright = NEW_PLAYWRIGHT
    hub_host.healthy[NEW] = False
    assert on_hub_host(hub_host, "all", "--commit", NEW, "--set", f"LOGIN_CONTAINER_IMAGE={NEW_IMAGE}") == 2
    assert hub_host.lines[-1] == "release.red phase=all reason=unhealthy exit=2"
    assert (current(hub_host), hub_host.started) == (OLD, OLD)
    assert ru.read_unit(hub_host.plist)["EnvironmentVariables"].get(ru.LOGIN_IMAGE) == before
    assert f"release.switch login_image_back={before or 'none'}" in stripped(hub_host)
    services = [call[1] for call in hub_host.calls if call[0] == "systemctl" and call[1] != "show"]
    reload = "daemon-reload"
    assert services == ["stop", reload, reload, "start", "stop", reload, reload, "start"]


def test_the_image_on_a_shared_environment_line_changes_alone(hub_host: FakeHubHost) -> None:
    """Review 1 of 5948557: systemd allows several assignments on one `Environment=` line, and a person may write the
    unit so. The switch and its way back change only the image's assignment there (a second one of it goes); every
    other variable of the line stays."""
    lines = hub_host.plist.read_text(encoding="utf-8").splitlines()
    shared = "Environment=" + " ".join(
        ru.unit_quote(word)
        for word in ("AGENT_RUNNER_SHARED=kept 100%", f"{ru.LOGIN_IMAGE}={IMAGE}", f"{ru.LOGIN_IMAGE}={IMAGE}")
    )
    lines = [shared if ru.LOGIN_IMAGE in line else line for line in lines]
    hub_host.plist.write_text("\n".join(lines) + "\n", encoding="utf-8")
    hub_host.playwright = NEW_PLAYWRIGHT
    hub_host.healthy[NEW] = False
    assert on_hub_host(hub_host, "all", "--commit", NEW, "--set", f"LOGIN_CONTAINER_IMAGE={NEW_IMAGE}") == 2
    assert f"release.switch login_image_set={NEW_IMAGE} former={IMAGE}" in hub_host.lines
    env = ru.read_unit(hub_host.plist)["EnvironmentVariables"]
    assert (env["AGENT_RUNNER_SHARED"], env[ru.LOGIN_IMAGE]) == ("kept 100%", IMAGE)
    assert sum(ru.LOGIN_IMAGE in line for line in hub_host.plist.read_text(encoding="utf-8").splitlines()) == 1
    hub_host.healthy[NEW] = True
    assert on_hub_host(hub_host, "all", "--commit", NEW, "--set", f"LOGIN_CONTAINER_IMAGE={NEW_IMAGE}") == 0
    env = ru.read_unit(hub_host.plist)["EnvironmentVariables"]
    assert (env["AGENT_RUNNER_SHARED"], env[ru.LOGIN_IMAGE], env["AGENT_RUNNER_HOME"]) == (
        "kept 100%",
        NEW_IMAGE,
        str(hub_host.home),
    )


def test_a_unit_the_switch_cannot_write_goes_back_before_the_new_release_ran(hub_host: FakeHubHost) -> None:
    hub_host.playwright = NEW_PLAYWRIGHT
    hub_host.fail["daemon-reload"] = 1
    assert on_hub_host(hub_host, "all", "--commit", NEW, "--set", f"LOGIN_CONTAINER_IMAGE={NEW_IMAGE}") == 2
    assert hub_host.lines[-1] == "release.red phase=all reason=login_image_set exit=2"
    assert (current(hub_host), hub_host.started) == (OLD, OLD)
    assert ru.read_unit(hub_host.plist)["EnvironmentVariables"][ru.LOGIN_IMAGE] == IMAGE
    assert not (hub_host.home / ru.STORE_CLONE).exists()  # the new daemon never ran: the copy went back as the store


@pytest.mark.parametrize("value", ["latest", "sha256:" + "AB" * 32, "sha256:" + "ab" * 31, ""])
def test_a_login_image_setting_of_another_form_is_red(hub_host: FakeHubHost, value: str) -> None:
    assert on_hub_host(hub_host, "preflight", "--commit", NEW, "--set", f"LOGIN_CONTAINER_IMAGE={value}") == 1
    assert hub_host.lines[-1] == "release.red phase=preflight reason=conf_invalid exit=1"


def test_a_failed_systemctl_show_never_counts_as_a_stopped_daemon(hub_host: FakeHubHost) -> None:
    target = ru.load_device(hub_host.system(), ru.load_conf(settings(hub_host)), hub_host.plist, systemd=True)
    failed = ru.Done(1, "", "Failed to connect to bus")
    assert (ru.state_loaded(target, failed), ru.state_running(target, failed)) == (True, False)
    stopped = ru.Done(0, "ActiveState=failed\nSubState=failed\n")
    assert (ru.state_loaded(target, stopped), ru.state_running(target, stopped)) == (False, False)
    target.systemd = False  # launchd: a failed `print` is an unloaded job, as before
    assert (ru.state_loaded(target, failed), ru.state_running(target, failed)) == (False, False)
    target.systemd = True
    hub_host.started = None  # loaded, its daemon not up yet (`Restart=` between two starts)
    assert (ru.loaded(target), ru.running(target)) == (True, False)
    hub_host.started = OLD
    hub_host.plist.rename(hub_host.plist.with_name("gone"))  # a unit that went away after it was read
    with pytest.raises(ru.Red, match="unit_missing"):
        ru.unit_lines(target)
    with pytest.raises(ru.Red, match="unit_missing"):
        ru.write_unit(target, ["[Service]"], "adopt_unit")
    hub_host.plist.with_name("gone").rename(hub_host.plist)
    # in a release: one failed read during the stop is waited out, never taken for the end of the daemon
    assert on_hub_host(hub_host, "prepare", "--commit", NEW) == 0
    hub_host.fail["--property=ActiveState,SubState"] = 1  # (a word only `systemctl show` carries)
    started = hub_host.now
    assert on_hub_host(hub_host, "switch", "--commit", NEW) == 0
    assert hub_host.now - started >= 1


def test_a_hub_host_without_a_login_image_is_switched_and_its_doctor_names_it(hub_host: FakeHubHost) -> None:
    text = hub_host.plist.read_text(encoding="utf-8")
    hub_host.plist.write_text(
        "\n".join(line for line in text.splitlines() if ru.LOGIN_IMAGE not in line) + "\n", encoding="utf-8"
    )
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 0
    assert not any("docker" in call for call in hub_host.calls)


def legacy_hub_host(hub_host: FakeHubHost, tmp_path: Path) -> None:
    """The hub host as `agent-runner service install` left it: its unit starts the venv of the installation (an
    editable install of a clean checkout of `OLD`), no release layout yet."""
    install = tmp_path / "install"
    (install / ".venv/bin").mkdir(parents=True)
    (install / ".venv/pyvenv.cfg").write_text("home = /usr/bin\nversion = 3.12.3\n", encoding="utf-8")
    legacy_program = [str(install / ".venv/bin/python"), "-m", "agent_runner", "run"]
    hub_host.plist.write_text(unit_text(hub_host.base, hub_host.home, legacy_program), encoding="utf-8")
    hub_host.plist.chmod(0o644)
    hub_host.source = str(install / "src/agent_runner/__init__.py")
    (hub_host.base / "current").unlink()
    shutil.rmtree(hub_host.base / "releases")


@pytest.mark.parametrize("trouble", ["write", "reload"])
def test_a_hub_host_unit_that_cannot_be_rewritten_is_not_adopted(
    hub_host: FakeHubHost, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    legacy_hub_host(hub_host, tmp_path)
    before = hub_host.plist.read_text(encoding="utf-8")
    if trouble == "write":
        original = os.replace

        def replace(source: Any, target: Any) -> None:
            if str(target) == str(hub_host.plist):
                raise PermissionError(str(target))
            original(source, target)

        monkeypatch.setattr(ru.os, "replace", replace)
    else:
        hub_host.fail["daemon-reload"] = 1
    assert on_hub_host(hub_host, "adopt", "--commit", NEW) == 1
    assert hub_host.lines[-1] == "release.red phase=adopt reason=adopt_unit exit=1"
    # Review 2 of 04f3982: a red adopt changed nothing - a failed reload puts the former unit back, so the unit on
    # disk is the one systemd holds, and the next run adopts again instead of taking the unit for adopted
    assert hub_host.plist.read_text(encoding="utf-8") == before
    assert not any(call[:2] in (["systemctl", "stop"], ["systemctl", "start"]) for call in hub_host.calls)
    assert hub_host.started == OLD
    monkeypatch.undo()
    hub_host.lines.clear()
    hub_host.calls.clear()
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 0
    assert line(hub_host, "release.adopt").startswith(f"release.adopt commit={OLD[:12]} state=switched_over")
    services = [call[1] for call in hub_host.calls if call[0] == "systemctl" and call[1] != "show"]
    assert services == ["daemon-reload", "stop", "daemon-reload", "start"]  # adopt's reload, then the switch
    assert (current(hub_host), hub_host.started) == (NEW, NEW)


def test_a_start_on_the_hub_host_loads_the_unit_on_disk_or_is_red(hub_host: FakeHubHost) -> None:
    """Review 2 of 04f3982: systemd starts the definition it loaded, not the unit on disk, so a start reloads first; a
    reload that fails is a red start, and the way back starts the previous release (exit 2)."""
    assert on_hub_host(hub_host, "prepare", "--commit", NEW) == 0
    hub_host.fail["daemon-reload"] = 1
    assert on_hub_host(hub_host, "switch", "--commit", NEW) == 2
    assert hub_host.lines[-1] == "release.red phase=switch reason=bootstrap exit=2"
    assert (current(hub_host), hub_host.started) == (OLD, OLD)


def test_the_hub_host_is_switched_over_by_its_unit_without_a_restart(hub_host: FakeHubHost, tmp_path: Path) -> None:
    """A hub host installed with `agent-runner service install`: its unit starts the venv of the installation. `adopt`
    prepares that commit as a release, rewrites `ExecStart=` to `current` and reloads systemd; nothing restarts."""
    legacy_hub_host(hub_host, tmp_path)
    assert on_hub_host(hub_host, "adopt", "--commit", NEW) == 0
    assert line(hub_host, "release.adopt").startswith(f"release.adopt commit={OLD[:12]} state=switched_over")
    assert current(hub_host) == OLD
    unit = ru.read_unit(hub_host.plist)
    assert unit["ProgramArguments"] == [str(hub_host.base / "current/.venv/bin/python"), "-m", "agent_runner", "run"]
    assert unit["EnvironmentVariables"]["AGENT_RUNNER_NOTE"] == 'a "quoted" 100% value'  # every other line kept
    assert stat.S_IMODE(hub_host.plist.stat().st_mode) == 0o644
    assert hub_host.reloads == 1
    assert not any(call[:2] in (["systemctl", "stop"], ["systemctl", "start"]) for call in hub_host.calls)
    assert hub_host.started == OLD
    hub_host.lines.clear()
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 0
    assert (current(hub_host), hub_host.started) == (NEW, NEW)


def test_the_hub_host_gets_claude_code_at_the_pin_as_root(hub_host: FakeHubHost) -> None:
    """The login programs belong to the central executor (ADR-538 section 2): a missing or other Claude Code is
    installed at the release's pin from its pinned native package, as root and without npm, which the host does not
    have (2026-12-24)."""
    hub_host.pins()
    hub_host.claude = None
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 0
    assert "release.host workvm=not_installed claude=installed_2.1.0 program=not_pinned" in stripped(hub_host)
    assert hub_host.fetched == [CLAUDE_URL]
    assert hub_host.claude_bin.read_text(encoding="utf-8") == "2.1.0 (Claude Code)\n"
    assert os.listdir(hub_host.claude_bin.parent) == ["claude"]  # nothing left beside it
    assert not any("npm" in call for call in hub_host.calls)
    assert not any(call[:2] == ["sudo", "-u"] and call[2] != "runner" for call in hub_host.calls)  # no administrator
    # the next release finds the pin and downloads nothing
    assert on_hub_host(hub_host, "all", "--commit", OTHER) == 0
    assert "release.host workvm=not_installed claude=current program=not_pinned" in stripped(hub_host)
    assert hub_host.fetched == [CLAUDE_URL]


def test_the_hub_host_replaces_a_link_npm_left_and_not_its_target(hub_host: FakeHubHost, tmp_path: Path) -> None:
    hub_host.pins()
    former = tmp_path / "cli"
    former.write_text("2.0.9 (Claude Code)\n", encoding="utf-8")
    hub_host.claude_bin.symlink_to(former)
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 0
    assert not hub_host.claude_bin.is_symlink()
    assert hub_host.claude_bin.read_text(encoding="utf-8") == "2.1.0 (Claude Code)\n"
    assert former.read_text(encoding="utf-8") == "2.0.9 (Claude Code)\n"


@pytest.mark.parametrize(
    ("trouble", "reason"),
    [
        ("url_missing", "claude_pin_unreadable"),
        ("url_http", "claude_pin_unreadable"),
        ("digest_bad", "claude_pin_unreadable"),
        ("download", "claude_download"),
        ("digest_other", "claude_digest"),
        ("member_missing", "claude_archive"),
        ("version_other", "claude_install"),
        ("does_not_run", "claude_install"),
        ("directory", "claude_install"),
    ],
)
def test_a_red_install_on_the_hub_host_keeps_the_former_program(
    hub_host: FakeHubHost, trouble: str, reason: str
) -> None:
    """Exit 4: the new runner runs, and the program that was there is unchanged."""
    hub_host.claude_bin.write_text("2.0.9 (Claude Code)\n", encoding="utf-8")
    delivered = {
        "digest_other": claude_tarball("6.6.6"),
        "member_missing": tarball([("package/other", b"")]),
        "version_other": claude_tarball("2.0.8"),
        "does_not_run": claude_tarball("Exec format error"),  # for example a build for another architecture
    }.get(trouble, claude_tarball(hub_host.pin))
    hub_host.tarballs[CLAUDE_URL] = delivered
    if trouble == "url_missing":
        hub_host.pins(claude_code_native_tarball_url=None)
    elif trouble == "url_http":
        hub_host.pins(claude_code_native_tarball_url="http://releases.example/claude-code-linux-arm64.tgz")
    elif trouble == "digest_bad":
        hub_host.pins(claude_code_native_tarball_sha256="abc")
    elif trouble in ("member_missing", "version_other", "does_not_run"):  # a wrong pin of the delivered package
        hub_host.pins(claude_code_native_tarball_sha256=hashlib.sha256(delivered).hexdigest())
    else:
        hub_host.pins()
    system = hub_host.system()
    if trouble == "download":

        def refused(url: str, limit: int) -> bytes:
            raise ru.Red("program_download", ru.EXIT_IMAGES)

        system.fetch = refused
    elif trouble == "directory":  # nothing can be written beside the program
        (hub_host.claude_bin.parent / ".claude.new").mkdir()
    given = [part for setting in settings(hub_host) for part in ("--set", setting)]
    assert ru.main(["all", "--commit", NEW, *given, "--unit", str(hub_host.plist)], system) == 4
    assert hub_host.lines[-1] == f"release.red phase=all reason={reason} exit=4"
    if reason == "claude_install":
        assert hub_host.lines[-2].startswith("release.host claude_install_output ")
    assert hub_host.claude_bin.read_text(encoding="utf-8") == "2.0.9 (Claude Code)\n"
    assert trouble == "directory" or os.listdir(hub_host.claude_bin.parent) == ["claude"]
    assert current(hub_host) == NEW


def test_the_repository_pins_the_native_package_the_hub_host_installs() -> None:
    versions = json.loads((ROOT / "images/versions.json").read_text(encoding="utf-8"))
    assert versions["claude_code_native_tarball_url"].endswith(f"-linux-arm64-{versions['claude_code']}.tgz")
    assert ru.DIGEST.fullmatch(versions["claude_code_native_tarball_sha256"])


def test_an_install_the_path_does_not_find_names_the_program_it_finds(hub_host: FakeHubHost) -> None:
    """2026-12-24: two releases ended red `claude_install` while the doctor of the hub host still found 2.1.330. When
    the daemon's `PATH` finds another `claude` first, the red names which program and version."""
    hub_host.pins()
    hub_host.claude, hub_host.claude_hidden = "2.0.9", True
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 4
    assert hub_host.lines[-2] == "release.host claude_found=/opt/bin/claude version=2.0.9 wanted=2.1.0"
    assert hub_host.lines[-1] == "release.red phase=all reason=claude_install exit=4"


def test_the_hub_host_follows_a_pinned_linux_build_of_the_second_program(hub_host: FakeHubHost) -> None:
    url = "https://releases.example/rust-v0.166.0/codex-aarch64-unknown-linux-musl.tar.gz"
    hub_host.tarballs[url] = tarball([(ru.program_member(url), program_content("linux-arm64"))])
    hub_host.program_lock["codex"]["linux-arm64"] = {
        "url": url,
        "sha256": hashlib.sha256(hub_host.tarballs[url]).hexdigest(),
    }
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 0
    assert "release.host workvm=not_installed claude=current program=installed_0.166.0" in stripped(hub_host)
    assert hub_host.fetched == [url]


def test_the_hub_host_takes_the_repositorys_linux_build_of_the_second_program(hub_host: FakeHubHost) -> None:
    """The repository's lock pins the central executor's build (#787): on the hub host (Linux aarch64) `program_pin`
    reads the golden's musl tarball from it, `hub_host_pin` is no longer None and the host part wants the program.
    The download is checked against that digest before anything is installed; its member is extracted and installed
    at the runner's fixed login command (`config.PROGRAM_LOGIN_ARGV`), which the runner then announces as
    `login.program` (`sync.ws.program_login_ready`)."""
    real = json.loads((ROOT / ru.PROGRAM_LOCK).read_text(encoding="utf-8"))[ru.PROGRAM]
    versions = json.loads((ROOT / "images/versions.json").read_text(encoding="utf-8"))
    hub_host.program_lock["codex"] = real
    target = ru.load_device(hub_host.system(), ru.load_conf(settings(hub_host)), hub_host.plist, systemd=True)
    assert ru.program_build(target) == "linux-arm64"
    pin = ru.program_pin(target, NEW)
    assert pin == ru.ProgramPin(
        versions["codex"],
        versions["codex_tarball_url"],
        versions["codex_tarball_sha256"],
        "codex-aarch64-unknown-linux-musl",
    )
    assert ru.hub_host_pin(target, NEW) == pin
    assert ru.program_wanted(target, NEW) is True
    # a download that is not the pinned tarball is refused before anything is installed
    hub_host.tarballs[pin.url] = tarball([(pin.member, program_content("linux-arm64"))])
    assert on_hub_host(hub_host, "all", "--commit", NEW) == 4
    assert hub_host.lines[-1] == "release.red phase=all reason=program_digest exit=4"
    assert hub_host.fetched == [pin.url]
    assert current(hub_host) == NEW  # a red host part is exit 4: the new runner runs
    assert not hub_host.tools.exists()  # nothing installed


@pytest.mark.parametrize(
    ("pg_bin", "path", "found"),
    [
        ("/opt/pg/bin", "/usr/bin", "/opt/pg/bin/pg_ctl"),  # `AGENT_PG_BIN` first
        (None, "/usr/bin:/usr/lib/pg/bin", "/usr/lib/pg/bin/pg_ctl"),  # then the daemon's PATH
        (None, "/usr/bin", str(PG_CTL)),  # then the directories the runner knows
        (None, "relative:/usr/bin", "pg_ctl"),  # none: the bare name, `postmaster.pid` decides
    ],
)
def test_pg_ctl_is_found_on_the_hub_host_as_the_runner_finds_it(
    hub_host: FakeHubHost, pg_bin: str | None, path: str, found: str
) -> None:
    hub_host.executables = {Path("/opt/pg/bin/pg_ctl"), Path("/usr/lib/pg/bin/pg_ctl"), Path("relative/pg_ctl")}
    if found == str(PG_CTL):
        hub_host.executables.add(PG_CTL)
    target = ru.load_device(hub_host.system(), ru.load_conf(settings(hub_host)), hub_host.plist, systemd=True)
    target.env = {**target.env, "PATH": path, **({"AGENT_PG_BIN": pg_bin} if pg_bin else {})}
    assert ru.pg_ctl(target) == found
    target.systemd = False
    assert ru.pg_ctl(target) == "pg_ctl"  # a Mac: through the daemon's PATH, as before


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (None, "unit_missing"),
        ("undecodable", "unit_missing"),
        (
            '[Service]\nUser=agentrun\nExecStart="$HOME/python" run\nEnvironment="AGENT_RUNNER_HOME=/h"\n',
            "unit_invalid",
        ),
        ("[Service]\nExecStart=/x/python run\n", "unit_invalid"),  # no account
        ('[Service]\nUser=agentrun\nExecStart="/x/python\n', "unit_invalid"),  # an open quote
        ('[Service]\nUser=agentrun\nEnvironment="AGENT_RUNNER_HOME=/h"\n', "unit_invalid"),  # no program
        ('[Service]\nUser=agentrun\nExecStart=python run\nEnvironment="AGENT_RUNNER_HOME=/h"\n', "unit_invalid"),
        ('[Service]\nUser=agentrun\nExecStart=/x/python run\nEnvironment="NOVALUE"\n', "unit_invalid"),
        ("[Service]\nUser=agentrun\nExecStart=/x/python run\n", "unit_invalid"),  # no runner home
        ('[Service]\nUser=Agent Run\nExecStart=/x/python\nEnvironment="AGENT_RUNNER_HOME=/h"\n', "unit_invalid"),
        (
            '[Service]\nUser=agentrun\nExecStart=/x/python run\nEnvironment="AGENT_RUNNER_HOME=/h"\n',
            "not_switched_over",
        ),
    ],
)
def test_a_hub_host_unit_that_cannot_be_read_is_red(hub_host: FakeHubHost, text: str | None, reason: str) -> None:
    if text is None:
        hub_host.plist.unlink()
    elif text == "undecodable":
        hub_host.plist.write_bytes(b"[Service]\nUser=agentrun\xff\n")
    else:
        hub_host.plist.write_text(text, encoding="utf-8")
    assert on_hub_host(hub_host, "preflight", "--commit", NEW) == 1
    assert hub_host.lines[-1] == f"release.red phase=preflight reason={reason} exit=1"


def test_the_unit_words_are_read_as_the_runner_writes_them() -> None:
    from agent_runner import service  # noqa: PLC0415 - the writer of the unit, for the check

    words = ["/opt/a b/python", 'say "hi"', "50%", "back\\slash", "plain"]
    written = " ".join(service._unit_quote(word) for word in words)
    assert written == " ".join(ru.unit_quote(word) for word in words)
    assert ru.unit_words(written) == words
    assert ru.unit_words('  /usr/bin/python  -m "agent_runner" ') == ["/usr/bin/python", "-m", "agent_runner"]
    assert ru.unit_words("") == []
    # every form systemd reads with its own unquoting, C escapes or specifiers, which the runner never writes: refused,
    # never read differently from systemd (Review 1 and Review 2 of 04f3982 and 1b774d5)
    refused = (
        '"/usr/bin/python',  # an open quote
        '"ends with a backslash\\',  # an open quote after a lone backslash
        "'AGENT_RUNNER_HOME=/h'",  # single quotes
        'AGENT_RUNNER_X="a b"',  # a quote inside a word
        '"a"b',  # text after the closing quote
        "back\\slash",  # a backslash in an unquoted word
        '"line\\nbreak"',  # a C escape in a quoted word
        '"%h/runner"',  # a specifier in a quoted word
        "%h/runner",  # a specifier in an unquoted word
        '"100%"',  # a lone % in a quoted word
    )
    for value in refused:
        with pytest.raises(ru.Red, match="unit_invalid"):
            ru.unit_words(value)
    # `ExecStart=` expands `$NAME` and `${NAME}` (also quoted), `Environment=` does not (Review 1 of ab29ee3)
    for value in ("$HOME/python", '"${HOME}/python"'):
        with pytest.raises(ru.Red, match="unit_invalid"):
            ru.program_words(value)
    assert ru.program_words('"/usr/bin/python" run') == ["/usr/bin/python", "run"]
    assert ru.unit_words('"AGENT_RUNNER_X=$HOME"') == ["AGENT_RUNNER_X=$HOME"]  # literal in `Environment=`


def test_a_hub_host_daemon_that_does_not_stop_is_exit_3(hub_host: FakeHubHost) -> None:
    assert on_hub_host(hub_host, "prepare", "--commit", NEW) == 0
    hub_host.stuck = True  # `systemctl stop` leaves the daemon active
    assert on_hub_host(hub_host, "switch", "--commit", NEW) == 3
    assert hub_host.lines[-1] == "release.red phase=switch reason=daemon_did_not_stop exit=3"


def test_a_new_release_on_the_hub_host_without_hub_connection_goes_back(hub_host: FakeHubHost) -> None:
    assert on_hub_host(hub_host, "prepare", "--commit", NEW) == 0
    hub_host.healthy[NEW] = False
    assert on_hub_host(hub_host, "switch", "--commit", NEW) == 2
    assert hub_host.lines[-1] == "release.red phase=switch reason=unhealthy exit=2"
    assert (current(hub_host), hub_host.started) == (OLD, OLD)
    services = [call[1] for call in hub_host.calls if call[0] == "systemctl" and call[1] != "show"]
    assert services == ["stop", "daemon-reload", "start", "stop", "daemon-reload", "start"]


# -- the update service of a Mac (ADR-1821 section 14) ------------------------------------------------------------

KEY, SECOND_KEY = "SHA256:" + "A" * 43, "SHA256:" + "B" * 42 + "+"
DEVICE_ID = "0193002d-0000-7000-8000-0000000000d1"


def names(device: FakeDevice, *keys: str) -> None:
    """The release command names the approval keys from now on."""
    conf = device.base.parent / "release.conf"
    kept = [found for found in conf.read_text(encoding="utf-8").splitlines() if "RELEASE_APPROVERS" not in found]
    conf.write_text("\n".join([*kept, f"RELEASE_APPROVERS={','.join(keys)}"]) + "\n", encoding="utf-8")


@pytest.fixture
def mac(device: FakeDevice) -> FakeDevice:
    """A device whose operator named one approval key."""
    (device.home / "device.json").write_text(json.dumps({"device_id": DEVICE_ID}), encoding="utf-8")
    names(device, KEY)
    return device


def test_the_first_release_command_that_names_the_keys_installs_the_update_service(mac: FakeDevice) -> None:
    assert main(mac, "all", "--commit", NEW) == 0
    assert "release.host update=installed" in mac.lines
    url = f"https://raw.githubusercontent.com/DFXswiss/agent/{NEW}/scripts/release/self_update.py"
    assert url in mac.fetched  # as root from GitHub, never from the runner account's clone
    assert (mac.service / "self_update.py").read_text(encoding="utf-8") == mac.service_script
    assert json.loads((mac.service / "config.json").read_bytes()) == {
        "approvers": [KEY],
        "device_id": DEVICE_ID,
        "order": str(mac.home / "release" / "order.json"),
        "current": str(mac.base / "current"),
    }
    plist = plistlib.loads(mac.service.with_suffix(".plist").read_bytes())
    assert plist["Label"] == "swiss.dfx.agent-runner.update"
    assert plist["ProgramArguments"] == [str(mac.service_python), "-I", str(mac.service / "self_update.py")]
    assert plist["EnvironmentVariables"] == {"PATH": "/usr/bin", "SUDO_USER": "admin"}
    assert (plist["StartInterval"], plist["RunAtLoad"], "UserName" in plist) == (60, True, False)
    assert mac.service_loaded
    assert (mac.service / "floor").read_text(encoding="ascii") == NEW
    files = [mac.service / name for name in ("self_update.py", "config.json", "floor")]
    for path in (*files, mac.service.with_suffix(".plist")):
        assert stat.S_IMODE(path.stat().st_mode) == 0o644


@pytest.mark.parametrize("value", [None, ""], ids=["no setting", "an empty one"])
def test_without_named_keys_a_device_gets_no_update_service(device: FakeDevice, value: str | None) -> None:
    if value is not None:
        names(device)
    assert main(device, "all", "--commit", NEW) == 0
    assert not device.service.exists()
    assert device.service_calls == []
    assert not any("update=" in found for found in device.lines)


def test_a_release_without_keys_keeps_whom_the_device_trusts_and_the_running_service(mac: FakeDevice) -> None:
    """The service's own run names no key: it takes the new script along and never ends itself."""
    assert main(mac, "all", "--commit", NEW) == 0
    trusted = (mac.service / "config.json").read_bytes()
    conf = mac.base.parent / "release.conf"
    conf.write_text(conf.read_text(encoding="utf-8").replace(f"RELEASE_APPROVERS={KEY}\n", ""), encoding="utf-8")
    mac.service_calls.clear()
    mac.service_script = "# self_update.py of the next release\n"
    assert main(mac, "all", "--commit", OTHER) == 0
    assert (mac.service / "self_update.py").read_text(encoding="utf-8") == mac.service_script
    assert (mac.service / "config.json").read_bytes() == trusted
    assert mac.service_calls == []
    assert mac.service_loaded


@pytest.mark.parametrize("comes_up", [True, False])
def test_a_release_command_notes_the_release_it_starts_to_install(mac: FakeDevice, comes_up: bool) -> None:
    """The update service then takes no older one, also when this release goes back (ADR-1821 section 14)."""
    assert main(mac, "all", "--commit", NEW) == 0
    mac.healthy[OTHER] = comes_up
    assert main(mac, "all", "--commit", OTHER) == (0 if comes_up else 2)
    assert current(mac) == (OTHER if comes_up else NEW)
    assert (mac.service / "floor").read_text(encoding="ascii") == OTHER


def test_a_release_that_keeps_the_runner_is_noted_too(mac: FakeDevice) -> None:
    """Its images and host parts are installed; one that waits for its switch is not started yet."""
    assert main(mac, "all", "--commit", NEW) == 0
    assert main(mac, "images", "--commit", OTHER) == 1
    assert "reason=not_switched" in line(mac, "release.red ")
    assert (mac.service / "floor").read_text(encoding="ascii") == NEW
    mac.changes = {"runner": False, "golden": True, "workvm": False}
    assert main(mac, "all", "--commit", OTHER) == 0
    assert current(mac) == NEW
    assert (mac.service / "floor").read_text(encoding="ascii") == OTHER


def test_the_next_release_command_repairs_a_service_that_cannot_read_its_files(mac: FakeDevice) -> None:
    assert main(mac, "all", "--commit", NEW) == 0
    floor, left, result = (mac.service / name for name in ("floor", "not-ready", "result.json"))
    floor.write_text("damaged", encoding="ascii")
    result.write_text("{", encoding="utf-8")
    left.touch()
    mac.lines.clear()
    assert main(mac, "plan", "--commit", NEW) == 0
    assert "host=do" in line(mac, "release.plan ")
    assert main(mac, "images", "--commit", NEW) == 0
    assert "release.host update=installed" in mac.lines
    assert floor.read_text(encoding="ascii") == NEW
    assert not left.exists()
    assert not result.exists()
    mac.lines.clear()
    assert main(mac, "plan", "--commit", NEW) == 0
    assert "host=keep" in line(mac, "release.plan ")


def _writable_by_others(config: Path) -> None:
    config.chmod(0o666)


def _through_a_link(config: Path) -> None:
    config.rename(config.with_name("elsewhere"))
    config.symlink_to(config.with_name("elsewhere"))


def _no_file(config: Path) -> None:
    config.unlink()
    config.mkdir()


def _content(**changed: Any) -> Callable[[Path], None]:
    def change(config: Path) -> None:
        document = {**json.loads(config.read_bytes()), **changed}
        config.write_text(json.dumps(document), encoding="utf-8")

    return change


@pytest.mark.parametrize("marked", [True, False])
@pytest.mark.parametrize(
    "breaks",
    [
        _writable_by_others,
        _through_a_link,
        _no_file,
        lambda config: config.write_text("[]", encoding="utf-8"),
        lambda config: config.write_text("{", encoding="utf-8"),
        _content(more="x"),
        _content(approvers=[]),
        _content(approvers=["SHA256:short"]),
        _content(approvers=[7]),
        _content(device_id="x"),
        _content(order="order.json"),
        # the service reads no file of that size, so it would stay not ready
        lambda config: config.write_text(config.read_text(encoding="utf-8") + " " * 300 * 1024, encoding="utf-8"),
    ],
)
def test_a_release_command_without_keys_never_makes_an_untrusted_configuration_trusted(
    mac: FakeDevice, breaks: Callable[[Path], None], marked: bool
) -> None:
    """Someone else may have chosen its approval keys: it stays as it is, and only a command that names the keys
    replaces it."""
    assert main(mac, "all", "--commit", NEW) == 0
    config, left = mac.service / "config.json", mac.service / "not-ready"
    breaks(config)
    if marked:
        left.touch()
    before = config.lstat()
    names(mac)
    assert main(mac, "images", "--commit", NEW) == 4
    assert mac.lines[-1] == "release.red phase=images reason=update_config_untrusted exit=4"
    assert (config.lstat().st_ino, config.lstat().st_mode) == (before.st_ino, before.st_mode)
    assert left.exists() is marked
    if config.is_dir():
        config.rmdir()
    names(mac, KEY)
    assert main(mac, "images", "--commit", NEW) == 0
    assert json.loads(config.read_bytes())["approvers"] == [KEY]
    assert stat.S_IMODE(config.lstat().st_mode) == 0o644
    assert not left.exists()


def test_a_configuration_of_another_account_is_not_trusted(mac: FakeDevice, monkeypatch: pytest.MonkeyPatch) -> None:
    assert main(mac, "all", "--commit", NEW) == 0
    names(mac)
    own = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: own + 1)
    assert main(mac, "images", "--commit", NEW) == 4
    assert "reason=update_config_untrusted" in line(mac, "release.red phase=images")


def test_a_file_that_cannot_be_read_is_never_a_missing_one(mac: FakeDevice, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the note the service could take an older release later, so the switch does not begin."""
    assert main(mac, "all", "--commit", NEW) == 0
    stat_of = Path.stat

    def broken(name: str) -> Callable[..., Any]:
        def answer(path: Path, **kwargs: Any) -> Any:
            if path == mac.service / name:
                raise OSError(errno.EIO, "input/output error")
            return stat_of(path, **kwargs)

        return answer

    with monkeypatch.context() as patched:
        patched.setattr(Path, "stat", broken("config.json"))
        assert main(mac, "all", "--commit", OTHER) == 1
    assert mac.lines[-1] == "release.red phase=all reason=update_floor exit=1"
    assert current(mac) == NEW
    mac.lines.clear()
    assert main(mac, "plan", "--commit", NEW) == 0
    assert "host=keep" in line(mac, "release.plan ")
    mac.lines.clear()
    with monkeypatch.context() as patched:
        patched.setattr(Path, "stat", broken("not-ready"))
        assert main(mac, "plan", "--commit", NEW) == 0
    assert "host=do" in line(mac, "release.plan ")


def test_a_note_that_cannot_be_read_again_stops_the_update_before_the_runner_stops(mac: FakeDevice) -> None:
    assert main(mac, "all", "--commit", NEW) == 0
    mac.bootouts.clear()
    (mac.service / "floor").unlink()
    (mac.service / "floor").mkdir()
    assert main(mac, "all", "--commit", OTHER, "--exact") == 1
    assert mac.lines[-1] == "release.red phase=all reason=update_floor exit=1"
    assert (current(mac), mac.bootouts) == (NEW, [])


def test_a_newer_release_started_meanwhile_stops_an_update_the_device_began(mac: FakeDevice) -> None:
    """A release command noted a newer release after the service's checks and went back; this run asks once more."""
    assert main(mac, "all", "--commit", NEW) == 0
    mac.fail["merge-base"] = 1  # what is noted is no part of the release
    assert main(mac, "all", "--commit", OTHER, "--exact") == 1
    assert "reason=older_than_installed" in line(mac, "release.red ")
    assert (mac.service / "floor").read_text(encoding="ascii") == NEW
    assert current(mac) == NEW
    [asked] = [call for call in mac.calls if "merge-base" in call]
    assert asked[-3:] == ["--is-ancestor", NEW, OTHER]
    assert asked[asked.index("--git-dir") + 1] == str(mac.service / "repo.git")
    assert main(mac, "all", "--commit", OTHER, "--exact") == 0
    assert (mac.service / "floor").read_text(encoding="ascii") == OTHER


@pytest.mark.parametrize("passes", [True, False])
def test_git_without_an_answer_calls_no_release_older(
    mac: FakeDevice, monkeypatch: pytest.MonkeyPatch, passes: bool
) -> None:
    assert main(mac, "all", "--commit", NEW) == 0
    own_git = ru.own_git

    def fatal(device: Any, *args: str, **kwargs: Any) -> Any:
        return ru.Done(128) if args[0] == "merge-base" else own_git(device, *args, **kwargs)

    if passes:
        mac.fail["merge-base"] = 128
        assert main(mac, "all", "--commit", OTHER, "--exact") == 0
        return
    monkeypatch.setattr(ru, "own_git", fatal)
    assert main(mac, "all", "--commit", OTHER, "--exact") == 1
    assert "reason=update_floor" in line(mac, "release.red ")
    assert current(mac) == NEW


def test_a_release_that_cannot_be_noted_changes_nothing(mac: FakeDevice) -> None:
    assert main(mac, "all", "--commit", NEW) == 0
    (mac.service / "floor").unlink()
    (mac.service / "floor").mkdir()
    assert main(mac, "all", "--commit", OTHER) == 1
    assert "reason=update_floor" in line(mac, "release.red ")
    assert current(mac) == NEW


def test_a_changed_key_list_alone_is_work_for_the_host(mac: FakeDevice) -> None:
    """The release command skips a device whose plan has nothing to do, so the plan names a changed list."""
    assert main(mac, "all", "--commit", NEW) == 0
    mac.lines.clear()
    assert main(mac, "plan", "--commit", NEW) == 0
    assert "host=keep" in line(mac, "release.plan ")
    names(mac, SECOND_KEY)
    mac.lines.clear()
    assert main(mac, "plan", "--commit", NEW) == 0
    assert "host=do" in line(mac, "release.plan ")
    assert main(mac, "images", "--commit", NEW) == 0
    assert json.loads((mac.service / "config.json").read_bytes())["approvers"] == [SECOND_KEY]
    assert mac.service_calls[-2:] == ["bootout", "bootstrap"]
    assert mac.service_loaded


@pytest.mark.parametrize("keys", [[KEY, "SHA256:short"], [KEY] * 101], ids=["another form", "too many"])
def test_keys_the_service_could_not_read_stop_the_release_command(mac: FakeDevice, keys: list[str]) -> None:
    names(mac, *keys)
    assert main(mac, "all", "--commit", NEW) == 1
    assert "reason=conf_invalid" in line(mac, "release.red ")
    assert current(mac) == OLD


def _python_of_the_runner(mac: FakeDevice) -> None:
    mac.python_foreign = False


def _python_that_lacks_a_module(mac: FakeDevice) -> None:
    mac.python_lacks = True


def _no_python_download(mac: FakeDevice) -> None:
    mac.fail["python_download"] = 1


def _another_python(mac: FakeDevice) -> None:
    mac.python_tarball = python_build("3.12.15")


def _no_python_archive(mac: FakeDevice) -> None:
    mac.python_tarball = b"no archive"
    mac.python_pin = (PYTHON_URL, hashlib.sha256(b"no archive").hexdigest())


def _path_of_the_runner(mac: FakeDevice) -> None:
    mac.path_foreign = False


def _no_device(mac: FakeDevice) -> None:
    (mac.home / "device.json").unlink()


def _no_download(mac: FakeDevice) -> None:
    mac.fail["download"] = 1


def _another_checksum(mac: FakeDevice) -> None:
    mac.service_checksum = git_checksum("# another self_update.py\n")


def _no_checksum(mac: FakeDevice) -> None:
    mac.service_checksum = ""


def _no_bootstrap(mac: FakeDevice) -> None:
    mac.fail["service_bootstrap"] = 1


@pytest.mark.parametrize(
    ("breaks", "reason", "loaded"),
    [
        (_python_of_the_runner, "update_python", False),
        (_python_that_lacks_a_module, "update_python", False),
        (_no_python_download, "update_python_download", False),
        (_another_python, "update_python_digest", False),
        (_no_python_archive, "update_install", False),
        (_path_of_the_runner, "update_path", False),
        (_no_device, "update_device_unknown", False),
        (_no_download, "update_download", False),
        (_another_checksum, "update_checksum", False),
        (_no_checksum, "update_checksum", False),
        (_no_bootstrap, "update_bootstrap", False),
    ],
)
def test_a_service_that_cannot_be_installed_is_red_and_the_new_runner_stays(
    mac: FakeDevice, breaks: Callable[[FakeDevice], None], reason: str, loaded: bool
) -> None:
    breaks(mac)
    assert main(mac, "all", "--commit", NEW) == 4
    assert f"reason={reason}" in line(mac, "release.red ")
    assert current(mac) == NEW
    assert mac.service_loaded is loaded
    assert (mac.service / "self_update.py").exists() is (reason == "update_bootstrap")  # nothing unproven is written


RUNNER_UID, ADMIN_UID, OTHER_UID, OTHER_GID = 501, 502, 503, 20
PYTHON = "/opt/homebrew/bin/python3"


def _path_found(uid: int = 0, gid: int = 0, mode: int = 0o755) -> Any:
    return SimpleNamespace(st_uid=uid, st_gid=gid, st_mode=mode)


@pytest.mark.parametrize(
    ("found", "groups", "admin", "trusted"),
    [
        ({}, [OTHER_GID], None, True),
        ({"/opt/homebrew": _path_found(ADMIN_UID, 80, 0o775)}, [OTHER_GID], "operator", True),
        ({"/opt/homebrew": _path_found(ADMIN_UID, 80, 0o775)}, [OTHER_GID], None, False),  # no administrator is named
        ({"/opt/homebrew": _path_found(ADMIN_UID, 80, 0o775)}, [OTHER_GID, 80], "operator", False),
        ({"/opt/homebrew": _path_found(ADMIN_UID, OTHER_GID, 0o775)}, [80], "operator", False),
        ({"/opt/homebrew/bin": _path_found(OTHER_UID)}, [OTHER_GID], "operator", False),
        ({"/opt/homebrew/bin": _path_found(RUNNER_UID)}, [OTHER_GID], "operator", False),
        ({"/opt": _path_found(mode=0o1777)}, [OTHER_GID], "operator", False),
        ({}, [OTHER_GID], "runner", False),  # the runner account is no administrator
    ],
)
def test_root_starts_only_a_python_of_root_or_the_administrator(
    monkeypatch: pytest.MonkeyPatch,
    found: dict[str, Any],
    groups: list[int],
    admin: str | None,
    trusted: bool,
) -> None:
    home = Path("/var/runner/agent-runner")
    paths = {str(home): _path_found(RUNNER_UID), **found}
    people = {"runner": RUNNER_UID, "operator": ADMIN_UID}
    for name in ("stat", "lstat"):
        monkeypatch.setattr(ru.Path, name, lambda path, **_more: paths.get(str(path), _path_found()))
    monkeypatch.setattr(ru.os, "getgrouplist", lambda _name, _gid: groups)
    monkeypatch.setattr(ru.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_uid=uid, pw_name="runner", pw_gid=OTHER_GID))
    monkeypatch.setattr(ru.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=people[name]))
    result = ru.foreign_python(PYTHON, home, admin)
    monkeypatch.undo()
    assert result is trusted


class Owners:
    """Real directories and links whose owner is root, or the runner account for the paths in `runners`."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home, self.monkeypatch = tmp_path / "home", monkeypatch
        self.home.mkdir(exist_ok=True)
        self.runners = {str(self.home)}

    def _state(self, path: Path, **more: Any) -> Any:
        found = os.stat(path, **more)
        mode = stat.S_IFMT(found.st_mode) | (0o777 if stat.S_ISLNK(found.st_mode) else 0o755)  # a link's says nothing
        return _path_found(RUNNER_UID if str(path) in self.runners else 0, mode=mode)

    def ask(self, question: Callable[[str, Path, str | None], bool], value: str) -> bool:
        def state(path: Path, *, follow_symlinks: bool = True) -> Any:
            return self._state(path, follow_symlinks=follow_symlinks)

        person = SimpleNamespace(pw_uid=RUNNER_UID, pw_name="runner", pw_gid=OTHER_GID)
        with self.monkeypatch.context() as patched:
            patched.setattr(ru.Path, "stat", state)
            patched.setattr(ru.Path, "lstat", lambda path: self._state(path, follow_symlinks=False))
            patched.setattr(ru.os, "getgrouplist", lambda _name, _gid: [OTHER_GID])
            patched.setattr(ru.pwd, "getpwuid", lambda _uid: person)
            return question(value, self.home, None)


@pytest.fixture
def owners(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Owners:
    return Owners(tmp_path, monkeypatch)


def test_every_link_on_the_way_to_the_python_counts(tmp_path: Path, owners: Owners) -> None:
    """A link of the runner account between two trusted places could be pointed elsewhere later."""
    first, middle, last = (tmp_path / name / "python3" for name in ("first", "middle", "last"))
    for path in (first, middle, last):
        path.parent.mkdir()
    last.touch()
    middle.symlink_to(last)
    first.symlink_to(middle)
    assert owners.ask(ru.foreign_python, str(first))
    for path in (middle, middle.parent):
        owners.runners = {str(owners.home), str(path)}
        assert not owners.ask(ru.foreign_python, str(first))


def test_a_link_between_two_directories_counts(tmp_path: Path, owners: Owners) -> None:
    """`opt/python3` where `opt` is a link into a directory of the runner account that links on to a trusted one."""
    real, between, opt = tmp_path / "real", tmp_path / "between", tmp_path / "opt"
    (real / "bin").mkdir(parents=True)
    (real / "python3").touch()
    between.mkdir()
    (between / "link").symlink_to("../real/bin/..")
    opt.symlink_to("between/link")
    assert owners.ask(ru.foreign_python, str(opt / "python3"))
    for path in (between, between / "link", opt, real / "bin"):
        owners.runners = {str(owners.home), str(path)}
        assert not owners.ask(ru.foreign_python, str(opt / "python3"))


def test_a_python_that_is_not_there_or_links_in_a_circle_is_not_started(tmp_path: Path, owners: Owners) -> None:
    (tmp_path / "circle").symlink_to("circle")
    for value in (str(tmp_path / "missing"), str(tmp_path / "circle"), "python3"):
        assert not owners.ask(ru.foreign_python, value)


def test_root_looks_programs_up_only_where_the_runner_account_cannot_write(tmp_path: Path, owners: Owners) -> None:
    good, bad, missing = (tmp_path / name for name in ("good", "bad", "missing"))
    good.mkdir()
    bad.mkdir()
    owners.runners.add(str(bad))
    assert owners.ask(ru.foreign_path, f"{good}:{missing}/bin")
    for value in (f"{good}:{bad}", f"{bad}/none:{good}", f"{good}:", "", "bin"):
        assert not owners.ask(ru.foreign_path, value)


# -- the update service's own Python --------------------------------------------------------------------------------


def runner_python(mac: FakeDevice, folder: Path) -> Path:
    """The running venv was made with the Python in `folder`, and the release command names no other."""
    conf = mac.base.parent / "release.conf"
    conf.write_text(conf.read_text(encoding="utf-8").replace("PYTHON=/opt/python3.12\n", ""), encoding="utf-8")
    folder.mkdir(parents=True)
    (folder / "python3.12").touch()
    venv = mac.base / "releases" / OLD / ".venv"
    (venv / "pyvenv.cfg").write_text(f"home = {folder}\nversion = 3.12.8\n", encoding="utf-8")
    return folder / "python3.12"


@pytest.mark.parametrize("managed_by", ["uv", "homebrew"])
def test_the_service_gets_its_own_python_whatever_the_runner_was_made_with(
    mac: FakeDevice, tmp_path: Path, owners: Owners, managed_by: str
) -> None:
    """2026-12-27: on every production Mac uv keeps the runner's Python in the runner account's home, so root may not
    start it. New releases still get their venv from it, and one ordinary run sets the service up."""
    uv = mac.home / ".local/share/uv/python/cpython-3.12-macos-aarch64-none/bin"
    python = runner_python(mac, uv if managed_by == "uv" else tmp_path / "opt/homebrew/opt/python@3.12/bin")
    mac.owners = owners
    assert owners.ask(ru.foreign_python, str(python)) is (managed_by == "homebrew")
    assert main(mac, "all", "--commit", NEW) == 0
    assert "release.host update=installed" in mac.lines
    assert mac.service_loaded
    plist = plistlib.loads(mac.service.with_suffix(".plist").read_bytes())
    assert plist["ProgramArguments"][0] == str(mac.service_python)
    [venv] = [call for call in mac.calls if call[-3:-1] == ["-m", "venv"]]
    assert venv[5] == str(python)
    mac.lines.clear()
    mac.fetched.clear()
    assert main(mac, "all", "--commit", NEW, "--set", f"PYTHON={python}") == 0
    assert "host=keep" in line(mac, "release.plan ")
    assert mac.fetched == []


def test_root_puts_and_starts_no_python_where_the_runner_account_can_write(mac: FakeDevice, owners: Owners) -> None:
    mac.owners = owners
    mac.service.mkdir()
    owners.runners.add(str(mac.service))
    assert main(mac, "all", "--commit", NEW) == 4
    assert "reason=update_python exit=4" in line(mac, "release.red ")
    assert mac.lines[-2] == "release.host update_python_output not_trusted"
    assert PYTHON_URL not in mac.fetched
    assert list(mac.service.iterdir()) == []
    owners.runners.discard(str(mac.service))
    assert main(mac, "images", "--commit", NEW) == 0
    mac.lines.clear()
    owners.runners.add(str(mac.service_python.with_name("python3.12")))
    assert main(mac, "plan", "--commit", NEW) == 0
    assert "host=do" in line(mac, "release.plan ")
    assert main(mac, "images", "--commit", NEW) == 4
    assert "reason=update_python exit=4" in line(mac, "release.red ")
    assert "release.host update_python_output not_trusted" in mac.lines


def test_the_python_of_the_service_is_whole_and_writable_by_root_alone(mac: FakeDevice) -> None:
    mask = os.umask(0)
    try:
        assert main(mac, "all", "--commit", NEW) == 0
    finally:
        os.umask(mask)
    folder = mac.service_python.parents[1]
    assert os.readlink(mac.service_python) == "python3.12"
    assert mac.service_python.read_text(encoding="utf-8") == "Python 3.12.16\n"
    places = [folder, *(path for path in folder.rglob("*") if not path.is_symlink())]
    assert len(places) == 6
    for path in places:
        assert (path.stat().st_uid, stat.S_IMODE(path.stat().st_mode)) == (os.geteuid(), 0o755)
    assert [path.name for path in mac.service.glob("*python*")] == [folder.name]


@pytest.mark.parametrize("keys", [True, False], ids=["keys", "no keys"])
def test_a_release_command_brings_a_newer_python_and_removes_the_older(mac: FakeDevice, keys: bool) -> None:
    """The loaded service is loaded again with it, also by a command that names no key: the older one goes."""
    assert main(mac, "all", "--commit", NEW) == 0
    older = mac.service_python.parents[1]
    (mac.service / ".python.killed").mkdir()
    if not keys:
        names(mac)
    mac.python_tarball = python_build("3.12.17")
    mac.python_pin = (PYTHON_URL, hashlib.sha256(mac.python_tarball).hexdigest())
    mac.service_calls.clear()
    assert main(mac, "all", "--commit", OTHER) == 0
    assert mac.service_calls == ["bootout", "bootstrap"]
    assert mac.running_python() == str(mac.service_python)
    assert not older.exists()
    assert not (mac.service / ".python.killed").exists()


@pytest.mark.parametrize("keys", [True, False], ids=["keys", "no keys"])
@pytest.mark.parametrize("takes", [5.0, float("inf")], ids=["late", "never"])
def test_the_older_python_stays_until_the_older_service_is_gone(mac: FakeDevice, takes: float, keys: bool) -> None:
    """Review 2 of b3f3bf3: launchd still finds the older service for a while after `bootout`, or for good."""
    assert main(mac, "all", "--commit", NEW) == 0
    older, plist = mac.service_python, mac.service.with_suffix(".plist")
    before = plist.read_bytes()
    if not keys:
        names(mac)
    mac.python_tarball = python_build("3.12.17")
    mac.python_pin = (PYTHON_URL, hashlib.sha256(mac.python_tarball).hexdigest())
    mac.service_takes = takes
    mac.service_calls.clear()
    if takes == 5.0:
        assert main(mac, "all", "--commit", OTHER) == 0
    else:
        assert main(mac, "all", "--commit", OTHER) == 4
        assert "reason=update_bootout exit=4" in line(mac, "release.red ")
        assert (mac.service_loaded, mac.service_calls) == (True, ["bootout"])
        assert older.is_file()
        assert plist.read_bytes() == before
        mac.service_takes = 0.0
        mac.service_calls.clear()
        assert main(mac, "images", "--commit", OTHER) == 0
    assert (mac.service_loaded, mac.service_calls) == (True, ["bootout", "bootstrap"])
    assert mac.running_python() == str(mac.service_python)
    assert not older.exists()


@pytest.mark.parametrize("answer", [ru.TIMED_OUT, 1])
def test_an_unclear_answer_of_launchd_is_no_stopped_service(mac: FakeDevice, answer: int) -> None:
    """Review 2 of 9420a46: only "not found" lets the older Python go."""
    assert main(mac, "all", "--commit", NEW) == 0
    older = mac.service_python
    mac.python_tarball = python_build("3.12.17")
    mac.python_pin = (PYTHON_URL, hashlib.sha256(mac.python_tarball).hexdigest())
    mac.service_answer = answer
    mac.service_calls.clear()
    assert main(mac, "all", "--commit", OTHER) == 4
    assert "reason=update_bootout exit=4" in line(mac, "release.red ")
    assert mac.service_calls == ["bootout"]
    assert older.is_file()
    mac.service_answer = None
    assert main(mac, "images", "--commit", OTHER) == 0
    assert mac.service_loaded
    assert not older.exists()


@pytest.mark.parametrize(
    ("code", "text", "loaded"), [(0, "", True), (113, "", False), (3, "Could not find service", False), (124, "", None)]
)
def test_what_launchd_says_of_the_update_service(mac: FakeDevice, code: int, text: str, loaded: bool | None) -> None:
    system = dataclasses.replace(mac.system(), probe=lambda _argv, _timeout: ru.Done(code, "", text))
    assert ru.update_loaded(SimpleNamespace(system=system)) is loaded


def test_files_that_cannot_be_written_after_the_stop_are_red_and_the_next_run_repairs_them(
    mac: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of 9420a46: the service is stopped by then."""
    assert main(mac, "all", "--commit", NEW) == 0
    replace_file, plist = ru.replace_file, mac.service.with_suffix(".plist")

    def full(path: Path, content: bytes, mode: int) -> None:
        if path == plist:
            raise OSError(errno.ENOSPC, "no space")
        replace_file(path, content, mode)

    mac.service_script = "# self_update.py of the next release\n"
    with monkeypatch.context() as patched:
        patched.setattr(ru, "replace_file", full)
        assert main(mac, "all", "--commit", OTHER) == 4
    assert "reason=update_install exit=4" in line(mac, "release.red ")
    assert not mac.service_loaded
    mac.lines.clear()
    assert main(mac, "images", "--commit", OTHER) == 0
    assert "release.host update=installed" in mac.lines
    assert mac.service_loaded


def damaged(mac: FakeDevice) -> Path:
    """The installed service runs with a Python somebody changed, and says so."""
    assert main(mac, "all", "--commit", NEW) == 0
    program = mac.service_python.with_name("python3.12")
    program.write_text("changed", encoding="utf-8")
    (mac.service / "not-ready").touch()
    mac.service_calls.clear()
    return program


def test_a_python_of_the_same_build_is_replaced_only_once_the_service_is_stopped(mac: FakeDevice) -> None:
    """Review 2 of 9420a46: the running service still uses the one that is there."""
    program = damaged(mac)
    launch_service, seen = mac.launch_service, []

    def launched(action: str, args: list[str]) -> Any:
        if action == "bootout":
            seen.append(program.read_text(encoding="utf-8"))
        return launch_service(action, args)

    mac.launch_service = launched  # type: ignore[method-assign]
    assert main(mac, "images", "--commit", NEW) == 0
    assert seen == ["changed"]
    assert mac.service_calls == ["bootout", "bootstrap"]  # stopped once: a second stop could end red after the change
    assert program.read_text(encoding="utf-8") == "Python 3.12.16\n"
    assert mac.service_loaded


def test_a_new_python_that_does_not_work_leaves_the_service_as_it_is(mac: FakeDevice) -> None:
    program = damaged(mac)
    mac.python_lacks = True
    assert main(mac, "images", "--commit", NEW) == 4
    assert "reason=update_python exit=4" in line(mac, "release.red ")
    assert mac.lines[-2] == "release.host update_python_output ModuleNotFoundError: No module named 'ssl'"
    assert (mac.service_loaded, mac.service_calls) == (True, [])
    assert program.read_text(encoding="utf-8") == "changed"


@pytest.mark.parametrize("there", [True, False], ids=["replaced", "first"])
def test_a_python_that_cannot_be_put_in_place_gives_the_former_back(
    mac: FakeDevice, monkeypatch: pytest.MonkeyPatch, there: bool
) -> None:
    program = damaged(mac) if there else mac.service_python.with_name("python3.12")
    rename = Path.rename

    def refused(path: Path, target: Path) -> Path:
        if path.name == "python":
            raise OSError(errno.EIO, "input/output error")
        return rename(path, target)

    with monkeypatch.context() as patched:
        patched.setattr(ru.Path, "rename", refused)
        assert main(mac, "all", "--commit", NEW) == 4
    assert "reason=update_install exit=4" in line(mac, "release.red ")
    assert program.exists() is there
    assert not there or program.read_text(encoding="utf-8") == "changed"
    assert main(mac, "images", "--commit", NEW) == 0
    assert program.read_text(encoding="utf-8") == "Python 3.12.16\n"
    assert mac.service_loaded


def python_archive(name: str, kind: bytes, link: str = "") -> bytes:
    """An archive with one entry."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo(name)
        info.type, info.linkname = kind, link
        archive.addfile(info)
    return gzip.compress(buffer.getvalue(), mtime=0)


def test_a_python_is_unpacked_without_the_filters_of_a_newer_tarfile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of b3f3bf3: Python 3.11.0 to 3.11.3 have none, and the release command may run with one of them."""
    monkeypatch.delattr(tarfile, "data_filter", raising=False)
    for name in ("extract", "extractall"):
        monkeypatch.delattr(tarfile.TarFile, name)
    ru.unpack(python_build("3.12.16"), tmp_path)
    assert (tmp_path / "python/bin/python3").read_text(encoding="utf-8") == "Python 3.12.16\n"
    assert stat.S_IMODE((tmp_path / "python/bin/python3.12").stat().st_mode) == 0o755
    assert (tmp_path / "python/bin/python3.12").stat().st_mtime == 0
    ru.unpack(python_archive("python/share", tarfile.DIRTYPE), tmp_path)
    ru.unpack(python_archive("python/plain", tarfile.REGTYPE), tmp_path)
    assert stat.S_IMODE((tmp_path / "python/plain").stat().st_mode) == 0o644


@pytest.mark.parametrize(
    ("name", "kind", "link"),
    [
        ("../out", tarfile.REGTYPE, ""),
        ("/out", tarfile.REGTYPE, ""),
        ("//out", tarfile.REGTYPE, ""),
        ("python/out", tarfile.SYMTYPE, "//etc"),
        ("python/out", tarfile.SYMTYPE, "/etc"),
        ("python/out", tarfile.SYMTYPE, "../../out"),
        ("python/out", tarfile.LNKTYPE, "python/bin/python3"),
        ("python/out", tarfile.FIFOTYPE, ""),
    ],
)
def test_an_archive_that_leads_out_of_its_directory_is_not_unpacked(
    tmp_path: Path, name: str, kind: bytes, link: str
) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    with pytest.raises(tarfile.TarError):
        ru.unpack(python_archive(name, kind, link), folder)
    assert [path.name for path in tmp_path.rglob("*")] == ["folder"]


def test_an_update_of_the_device_itself_keeps_the_python_it_runs_with(mac: FakeDevice) -> None:
    """It gets nothing but its own release from GitHub (KONZEPT E-93 point 11)."""
    assert main(mac, "all", "--commit", NEW) == 0
    python = mac.service_python
    mac.python_pin = (PYTHON_URL, "0" * 64)
    mac.service_script = "# self_update.py of the next release\n"
    mac.fetched.clear()
    mac.service_calls.clear()
    names(mac)
    assert main(mac, "all", "--commit", OTHER, "--exact") == 0
    assert (mac.service / "self_update.py").read_text(encoding="utf-8") == mac.service_script
    assert PYTHON_URL not in mac.fetched
    assert mac.running_python() == str(python)
    assert python.is_file()
    assert mac.service_calls == []


@pytest.mark.parametrize("trouble", ["lacks a module", "not ready"])
def test_a_python_of_the_service_that_is_damaged_is_installed_again(mac: FakeDevice, trouble: str) -> None:
    assert main(mac, "all", "--commit", NEW) == 0
    if trouble == "lacks a module":
        mac.service_python.unlink()
    else:
        mac.service_python.with_name("python3.12").write_text("changed", encoding="utf-8")
        (mac.service / "not-ready").touch()
    mac.lines.clear()
    assert main(mac, "plan", "--commit", NEW) == 0
    assert "host=do" in line(mac, "release.plan ")
    assert main(mac, "images", "--commit", NEW) == 0
    assert mac.service_python.read_text(encoding="utf-8") == "Python 3.12.16\n"


def test_the_check_of_the_python_names_all_the_service_needs() -> None:
    """Both scripts run with it: every module they import is in the check, which a Python of this package passes and an
    older one does not. The pin is the build the runner's package ships, but never from GitHub: a device gets nothing
    but its own release there (KONZEPT E-93 point 11)."""
    needed: set[str] = set()
    for script in (SCRIPT, SCRIPT.with_name("self_update.py")):
        for node in ast.walk(ast.parse(script.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                needed |= {name.name for name in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module not in ("__future__", "collections.abc"):
                needed.add(str(node.module))
    imports, _, verdict = ru.UPDATE_PYTHON_CHECK.partition("; ")
    assert needed <= set(imports.removeprefix("import ").split(", "))
    assert {name.partition(".")[0] for name in needed} <= sys.stdlib_module_names
    python = ru.System().python()
    assert subprocess.run([python, "-I", "-S", "-c", ru.UPDATE_PYTHON_CHECK], check=False).returncode == 0
    older = f"import sys; sys.version_info = (3, 10, 14); {verdict}"
    assert subprocess.run([python, "-I", "-S", "-c", older], check=False).returncode == 1
    assert 'requires-python = ">=3.11"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    pin = json.loads((ROOT / "scripts/macos-package/lock.json").read_text(encoding="utf-8"))["python"]
    url, digest = ru.System().update_python
    assert (url.partition("/releases/")[2], digest) == (pin["url"].partition("/releases/")[2], pin["sha256"])
    assert url.startswith("https://releases.astral.sh/")
