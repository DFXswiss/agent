"""`agent-ci install` / `agent-ci uninstall` (`agent_runner.ci.install`, spec 16 section 18.7) against a double of the
system calls (`dscl`, `launchctl`, the interpreter and `pip`, commands as the controller's account, files as root): the
controller's account and group, the directories, the configuration, the runner's `area.json`, the program the service
starts and the controller's own program environment, the launchd service, idempotent re-runs, `--dry-run` and an
uninstall that removes exactly what install created. `MacHost` itself is exercised on the test machine's file
system."""

from __future__ import annotations

import json
import os
import plistlib
import stat
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci import install
from agent_runner.ci.controller import _parser, main
from agent_runner.ci.install import (
    DSCL,
    LAUNCHCTL,
    PLIST,
    InstallFailed,
    MacHost,
    Options,
    configuration,
    plan_install,
    plan_uninstall,
    repository_option,
)
from agent_runner.ci.repos import MISSING, cpus_error, parse
from agent_runner.workvm import firewall

from .kit import FIXED_SESSION, FIXED_TASK, ORG, REPO, SIZES, WG

BASE = Path("/var/agent-ci")
RECORD_DIR = Path("/var/db/agent-ci")
RECORD = RECORD_DIR / "install.json"
CONFIG = BASE / "config.json"
PROGRAM = Path("/opt/venv/bin/agent-ci")
HOME = "/var/agentrunner"
"""The runner account's home (a service account's home outside the users' directory)."""
RUNNER_HOME = Path(HOME) / ".local/share/agent-runner"
USERS = "/Users"
"""The directory service's record path of the accounts (`dscl . -read <USERS>/<name>`)."""
AREA = RUNNER_HOME / "ci" / "area.json"
REPOSITORY = f"repo={REPO},org={ORG},wg={WG},task={FIXED_TASK},session={FIXED_SESSION}"
PROGRAM_DIR = Path("/usr/local/agent-ci")
PYTHON = Path("/opt/homebrew/bin/python3")
"""The first interpreter of `install.PYTHONS`."""
COMMITS = ("1" * 40, "2" * 40, "3" * 40)
CHECKOUT = Path("/opt/agent-checkout")
"""A checkout root owns, outside the runner's home (`--source <path>`)."""
CONTROLLER_HELP = _parser().format_help()
"""What the controller answers to `--help`: the real parser's text, so the double cannot drift from it."""
METRICS = BASE / "metrics"
SERVICE_ARGS = ["--config", str(CONFIG), "--textfile-dir", str(METRICS)]
"""The arguments the plist gives the program, which the check of the program passes too."""


class FakeHost:
    """The directory service, launchd and the file system of a pool device in memory."""

    def __init__(self) -> None:
        self.users: dict[str, dict[str, str]] = {
            "root": {"UniqueID": "0", "PrimaryGroupID": "0", "NFSHomeDirectory": "/var/root"},
            "agentrunner": {"UniqueID": "600", "PrimaryGroupID": "20", "NFSHomeDirectory": HOME},
        }
        self.groups: dict[str, dict[str, Any]] = {"staff": {"PrimaryGroupID": "20", "GroupMembership": []}}
        self.dirs: dict[Path, tuple[int, int, int]] = {
            Path(p): (0o755, 0, 0)
            for p in ("/", "/var", "/var/db", "/Library", "/Library/LaunchDaemons", "/usr", "/usr/local")
        }
        for path in (HOME, f"{HOME}/.local", f"{HOME}/.local/share", str(RUNNER_HOME)):
            self.dirs[Path(path)] = (0o700, 600, 20)
        self.files: dict[Path, tuple[bytes, int, int, int]] = {}
        self.calls: list[list[str]] = []
        self.as_calls: list[tuple[list[str], int, int]] = []
        """What ran as another account: argv, uid and gid."""
        self.timeouts: list[float | None] = []
        self.loaded = False
        self.fail: dict[str, tuple[int, str]] = {}
        self.fail_as: dict[str, tuple[int, str]] = {}
        """Answers of `run_as` by a part of the command line (once each), like `fail` for `run`."""
        self.real: dict[Path, tuple[Path, int, int]] = {}
        """`resolve` answers; any other existing path is its own real path, root's, 0755."""
        self.links: dict[Path, Path] = {}
        """Symbolic links of root inside a checkout and where they lead (`untrusted`)."""
        self.installed: dict[Path, str | None] = {}
        """Program environments this double made -> the requirement `pip` installed into them (None: nothing yet)."""
        self.root = True
        self.clock = 0.0
        """Seconds that passed (`sleep`)."""
        self.slept: list[float] = []
        self.exit_s = 0.0
        """How long launchd still knows the service after `bootout` returned (the controller stopping): meanwhile
        `launchctl print` finds it and `bootstrap` fails with `5: Input/output error`, as on the device."""
        self.gone_at = 0.0

    # -- Host --------------------------------------------------------------------------------------------------------

    def run(self, argv: Sequence[str], *, timeout: float | None = None) -> tuple[int, str]:
        call = list(argv)
        self.calls.append(call)
        self.timeouts.append(timeout)
        for needle, answer in list(self.fail.items()):
            if needle in " ".join(call):
                del self.fail[needle]
                return answer
        if call[0] == DSCL:
            return self._dscl(call[2:])
        if call[0] != LAUNCHCTL:
            return self._python(call)
        return self._launchctl(call)

    def _launchctl(self, call: list[str]) -> tuple[int, str]:
        going = self.clock < self.gone_at  # `bootout` returned, launchd still removes the service
        if call[1] == "bootout":
            if not self.loaded:
                return 3, "Boot-out failed: 3: No such process"
            self.loaded = False
            self.gone_at = self.clock + self.exit_s
            return 0, ""
        if call[1] == "print":
            assert call[2] == "system/swiss.dfx.agent-ci"
            if self.loaded or going:
                return 0, "system/swiss.dfx.agent-ci = {\n\tstate = running\n}\n"
            return 113, 'Could not find service "swiss.dfx.agent-ci" in domain for system'
        assert call[1:3] == ["bootstrap", "system"]
        if going:
            return 5, "Bootstrap failed: 5: Input/output error\n"
        self.loaded = True
        return 0, ""

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.clock += seconds

    def _python(self, call: list[str]) -> tuple[int, str]:
        """`python -m venv <env>` makes the environment's directories and interpreter; `<env>/bin/python -m pip install
        <requirement>` records what the environment holds (`installed`); `--help` succeeds."""
        if call[1:3] == ["-m", "venv"]:
            env = Path(call[3])
            if env.parent not in self.dirs:
                return 1, "Error: [Errno 2] No such file or directory"
            self.dirs[env] = self.dirs[env / "bin"] = (0o755, 0, 0)
            self.files[env / "bin" / "python"] = (b"", 0o755, 0, 0)
            self.files[env / "pyvenv.cfg"] = (f"home = {Path(call[0]).parent}\n".encode(), 0o644, 0, 0)
            self.installed[env] = None
            return 0, ""
        if call[1:4] == ["-m", "pip", "install"]:
            self.installed[Path(call[0]).parent.parent] = call[-1]
        return 0, CONTROLLER_HELP

    def run_as(self, argv: Sequence[str], *, uid: int, gid: int) -> tuple[int, str]:
        """As the real program: the controller module of an environment this double made imports `psycopg_pool` at
        start, which only the extra `platform` installs - without it `--help` fails as `python -m` does; a bare
        interpreter (`python3` without `-m`, `-I` or `-c`) refuses the controller's options as CPython does and
        answers its own usage to `--help` alone; the controller answers its usage."""
        call = list(argv)
        self.as_calls.append((call, uid, gid))
        for needle, answer in list(self.fail_as.items()):
            if needle in " ".join(call):
                del self.fail_as[needle]
                return answer
        env = Path(call[0]).parent.parent
        if Path(call[0]).name.startswith("python") and call[1] not in ("-m", "-I", "-c"):
            if call[1] == "--help":
                return 0, "usage: python3 [option] ... [-c cmd | -m mod | file | -] [arg] ...\n"
            return 2, (
                f"unknown option {call[1]}\nusage: python3 [option] ... [-c cmd | -m mod | file | -] [arg] ...\n"
                "Try `python -h' for more information.\n"
            )
        if call[1:3] == ["-m", install.MODULE] and env in self.installed:
            requirement = self.installed[env] or ""
            if "[platform]" not in requirement.split(" @ ")[0]:
                return 1, "ModuleNotFoundError: No module named 'psycopg_pool'"
        return 0, CONTROLLER_HELP

    def resolve(self, path: Path) -> tuple[Path, int, int] | None:
        if path in self.real:
            return self.real[path]
        return (path, 0, 0o755) if self.exists(path) else None

    def untrusted(self, path: Path, *, below: bool = True) -> Path | None:
        """The rule of `MacHost.untrusted`: the directory and every one above it root's with 0o022 clear (else `path`
        itself), then (with `below`) the first entry below it (in sorted order) that is not root's, has 0o022 set or
        is a link (`links`, root's) leading outside."""
        for part in (path, *path.parents):
            found = self.dirs.get(part)
            if found is None or found[1] != 0 or found[0] & 0o022:
                return path
        if not below:
            return None
        entries = sorted(entry for entry in [*self.dirs, *self.files, *self.links] if path in entry.parents)
        for entry in entries:
            if entry in self.links:
                target = self.links[entry]
                if target != path and path not in target.parents:
                    return entry
                continue
            mode, uid = self.dirs[entry][:2] if entry in self.dirs else self.files[entry][1:3]
            if uid != 0 or mode & 0o022:
                return entry
        return None

    def remove_tree(self, path: Path) -> None:
        for found in [*self.files, *self.dirs]:
            if found == path or path in found.parents:
                self.files.pop(found, None)
                self.dirs.pop(found, None)

    def _records(self, path: str) -> tuple[dict[str, dict[str, Any]], str]:
        kind, _, name = path.strip("/").partition("/")
        return (self.users if kind == "Users" else self.groups), name

    def _dscl(self, words: list[str]) -> tuple[int, str]:
        verb, path, rest = words[0], words[1], words[2:]
        records, name = self._records(path)
        if verb == "-list":
            listed = "".join(f"{key} {value[rest[0]]}\n" for key, value in records.items() if rest[0] in value)
            return 0, listed + "_unlisted\n_nobody -2\n"  # a record without the attribute, a negative ID
        if verb == "-read":
            found = records.get(name)
            if found is None or rest[0] not in found:
                return 56, "No such key"
            value = found[rest[0]]
            return 0, f"{rest[0]}: {' '.join(value) if isinstance(value, list) else value}\n"
        if verb == "-create":
            entry = records.setdefault(name, {})
            if rest:
                entry[rest[0]] = rest[1]
            return 0, ""
        if verb == "-append":
            records[name].setdefault(rest[0], []).append(rest[1])
            return 0, ""
        assert verb == "-delete"
        if rest:
            records[name][rest[0]].remove(rest[1])
        else:
            del records[name]
        return 0, ""

    def read(self, path: Path) -> bytes | None:
        found = self.files.get(path)
        return None if found is None else found[0]

    def write(self, path: Path, data: bytes, *, mode: int, uid: int, gid: int) -> None:
        if path.parent not in self.dirs:
            raise FileNotFoundError(str(path.parent))
        self.files[path] = (data, mode, uid, gid)

    def mkdir(self, path: Path, *, mode: int, uid: int, gid: int) -> None:
        if path.parent not in self.dirs:
            raise FileNotFoundError(str(path.parent))
        self.dirs[path] = (mode, uid, gid)

    def exists(self, path: Path) -> bool:
        return path in self.files or path in self.dirs

    def remove(self, path: Path) -> None:
        self.files.pop(path, None)

    def rmdir(self, path: Path) -> bool:
        if any(other.parent == path for other in [*self.files, *self.dirs]):
            return False
        self.dirs.pop(path, None)
        return True

    def euid(self) -> int:
        return 0 if self.root else 501

    # -- reading back ------------------------------------------------------------------------------------------------

    def service_loaded(self) -> bool:
        return self.loaded

    def json(self, path: Path) -> Any:
        return json.loads(self.files[path][0])


def _options(**changes: Any) -> Options:
    values: dict[str, Any] = {
        "config": CONFIG,
        "program": (str(PROGRAM),),
        "repositories": (repository_option(REPOSITORY),),
        "task_url": "https://agent.example/o/x/t/{task_id}",
        "poll_seconds": 30,
    }
    values.update(changes)
    return Options(**values)


def _install(host: FakeHost, **changes: Any) -> tuple[int, list[str]]:
    lines: list[str] = []
    return install.install(_options(**changes), lines.append, host), lines


def _uninstall(host: FakeHost, *, purge: bool = False, dry_run: bool = False) -> tuple[int, list[str]]:
    lines: list[str] = []
    return install.uninstall(BASE, CONFIG, lines.append, purge=purge, dry_run=dry_run, host=host), lines


def test_install_creates_the_controller_and_switches_the_runner_area_on() -> None:
    host = FakeHost()
    code, lines = _install(host, dry_run=True)
    assert code == 0
    assert lines[-1] == "agent-ci install: dry run, nothing changed"
    assert all(line.startswith("would ") for line in lines[:-1])
    assert "would create group agentci (gid 601)" in lines
    assert host.files == {}
    assert "agentci" not in host.users
    code, lines = _install(host)
    assert (code, lines[-1]) == (0, "agent-ci install: done")
    assert host.users["agentci"]["UniqueID"] == "601"
    assert host.users["agentci"]["UserShell"] == "/usr/bin/false"
    assert host.users["agentci"]["NFSHomeDirectory"] == str(BASE)
    assert host.groups["agentci"]["PrimaryGroupID"] == "601"
    assert host.groups["agentci"]["GroupMembership"] == ["agentrunner"]
    assert host.dirs[BASE] == (0o750, 601, 601)
    assert host.dirs[BASE / "spool"] == (0o750, 601, 601)
    assert host.dirs[BASE / "run"] == (0o750, 600, 601)
    assert host.dirs[BASE / "metrics"] == (0o755, 601, 601)
    assert host.dirs[BASE / "images"] == (0o770, 600, 601)  # the runner writes, the controller reads and deletes
    assert host.dirs[BASE / "registry"] == (0o700, 601, 601)  # the registry tokens: the controller's account only
    assert host.dirs[RUNNER_HOME / "ci"] == (0o750, 600, 20)
    data, mode, uid, gid = host.files[CONFIG]
    assert (mode, uid, gid) == (0o600, 601, 601)
    config = parse(json.loads(data))
    assert not config.ready  # `agent-ci setup` writes the app
    assert config.socket == BASE / "run" / "ci.sock"
    assert config.spool == BASE / "spool"
    assert config.images == BASE / "images"
    assert config.registries == {}  # no build rule: no registry
    assert config.key_file == BASE / "app.pem"
    assert (config.poll_seconds, config.task_url) == (30, "https://agent.example/o/x/t/{task_id}")
    assert config.repositories[0].task_id == FIXED_TASK
    assert host.json(AREA) == {
        "socket": str(BASE / "run" / "ci.sock"),
        "gid": 601,
        "spool": str(BASE / "spool"),
        "images": str(BASE / "images"),
    }
    assert host.files[AREA][1:] == (0o640, 600, 20)
    service = plistlib.loads(host.files[PLIST][0])
    assert service["ProgramArguments"] == [
        str(PROGRAM),
        "--config",
        str(CONFIG),
        "--textfile-dir",
        str(BASE / "metrics"),
    ]
    assert (service["UserName"], service["GroupName"], service["KeepAlive"]) == ("agentci", "agentci", True)
    assert host.files[PLIST][1:] == (0o644, 0, 0)
    assert not host.loaded  # loaded with --start, after the setup
    record = host.json(RECORD)
    assert record["created"] == {"group": True, "user": True, "membership": True}
    assert record["config"] == str(CONFIG)
    assert record["area"] == {"path": str(AREA), "previous": None, "owner": [600, 20]}
    assert record["plist"] is True
    assert host.files[RECORD][1:] == (0o600, 0, 0)
    assert host.dirs[RECORD_DIR] == (0o700, 0, 0)  # root's own directory, outside the controller's base
    assert not any(path.parent == BASE and path.name == "install.json" for path in host.files)


def test_a_second_install_keeps_what_setup_wrote_and_starts_the_service() -> None:
    host = FakeHost()
    host.files[AREA] = (json.dumps({"socket": "/old.sock", "gid": 5, "merge_gate": [REPO]}).encode(), 0o640, 600, 20)
    assert _install(host)[0] == 0
    data = host.json(CONFIG)
    data["app"].update({"client_id": "Iv23-made", "app_id": 4242, "slug": "agent-ci"})
    data["repositories"][0]["installation_id"] = 77
    host.files[CONFIG] = (json.dumps(data).encode(), 0o600, 601, 601)
    calls = len(host.calls)
    second = f"repo=example-org/second,org={ORG},wg={WG},task={FIXED_TASK},session={FIXED_SESSION},statuses=checks"
    code, lines = _install(
        host, repositories=(repository_option(REPOSITORY), repository_option(second)), start=True, task_url=None
    )
    assert code == 0
    assert not any("create" in line or "add agentrunner" in line for line in lines)
    assert not any(call[2] == "-create" for call in host.calls[calls:] if call[0] == DSCL)
    again = host.json(CONFIG)
    assert again["app"] == {
        "key_file": str(BASE / "app.pem"),
        "client_id": "Iv23-made",
        "app_id": 4242,
        "slug": "agent-ci",
    }
    assert [entry.get("installation_id") for entry in again["repositories"]] == [77, None]
    assert again["task_url"] == "https://agent.example/o/x/t/{task_id}"
    assert host.json(AREA)["merge_gate"] == [REPO]  # never written by install
    assert host.json(AREA)["socket"] == str(BASE / "run" / "ci.sock")
    record = host.json(RECORD)
    assert record["area"]["previous"] == {"socket": "/old.sock", "gid": 5}  # the first run's view stays
    assert record["created"] == {"group": True, "user": True, "membership": True}
    assert host.loaded
    assert [call[1] for call in host.calls if call[0] == LAUNCHCTL] == ["bootout", "bootstrap"]  # nothing to unload
    assert _install(host, repositories=(), start=True)[0] == 0  # without --repository the repositories stay
    assert len(host.json(CONFIG)["repositories"]) == 2
    assert [call[1] for call in host.calls if call[0] == LAUNCHCTL][-3:] == ["bootout", "print", "bootstrap"]


def test_uninstall_removes_exactly_what_install_created() -> None:
    host = FakeHost()
    host.files[AREA] = (json.dumps({"socket": "/old.sock", "merge_gate": [REPO]}).encode(), 0o640, 600, 20)
    assert _install(host, start=True)[0] == 0
    host.files[BASE / "app.pem"] = (b"key", 0o600, 601, 601)  # written by `agent-ci setup`
    host.files[BASE / "spool" / "x.tar.gz"] = (b"x", 0o640, 601, 601)
    code, lines = _uninstall(host, dry_run=True)
    assert code == 0
    assert "would remove /var/db/agent-ci/install.json" in lines
    assert host.service_loaded()
    code, lines = _uninstall(host)
    assert (code, lines[-1]) == (0, "agent-ci uninstall: done")
    assert not host.service_loaded()
    assert PLIST not in host.files
    assert host.json(AREA) == {"socket": "/old.sock", "merge_gate": [REPO]}
    assert host.files[AREA][1:] == (0o640, 600, 20)
    assert CONFIG not in host.files
    assert "agentci" not in host.users
    assert "agentci" not in host.groups
    assert RECORD not in host.files
    assert f"kept {BASE / 'spool'} (not empty)" in lines
    assert f"kept {BASE} (not empty)" in lines  # the app key stays without --purge
    assert BASE / "app.pem" in host.files
    assert RUNNER_HOME / "ci" in host.dirs  # it holds the restored area.json
    assert BASE / "metrics" not in host.dirs
    assert RECORD_DIR not in host.dirs
    assert _uninstall(host) == (1, [f"agent-ci uninstall failed: nothing_installed {RECORD}"])


def test_uninstall_with_purge_and_a_created_area_file() -> None:
    host = FakeHost()
    host.users["agentci"] = {"UniqueID": "650", "PrimaryGroupID": "650"}  # an existing account is taken as it is
    host.groups["agentci"] = {"PrimaryGroupID": "650", "GroupMembership": ["agentrunner"]}
    assert _install(host)[0] == 0
    assert host.json(RECORD)["created"] == {"group": False, "user": False, "membership": False}
    host.files[BASE / "app.pem"] = (b"key", 0o600, 650, 650)
    host.files[CONFIG.with_name("config.json.setup.json")] = (b"{}", 0o600, 650, 650)
    code, lines = _uninstall(host, purge=True)
    assert code == 0, lines
    assert host.files == {}
    assert BASE not in host.dirs
    assert "agentci" in host.users  # it was there before install
    assert host.groups["agentci"]["GroupMembership"] == ["agentrunner"]
    # an area.json that vanished meanwhile is not written again
    host2 = FakeHost()
    host2.files[AREA] = (b"{}", 0o640, 600, 20)
    assert _install(host2)[0] == 0
    del host2.files[AREA]
    host2.users.pop("agentci")  # removed by someone else: nothing to delete
    host2.groups["agentci"]["GroupMembership"] = []
    del host2.groups["agentci"]
    code, lines = _uninstall(host2)
    assert code == 0, lines
    assert AREA not in host2.files
    assert not any("delete" in line for line in lines)


def test_install_refusals() -> None:
    host = FakeHost()
    host.root = False
    assert _install(host) == (1, ["agent-ci install: run it as root (sudo)"])
    assert _uninstall(host) == (1, ["agent-ci uninstall: run it as root (sudo)"])
    host.root = True
    assert _install(host, account="Bad Name")[1] == ["agent-ci install failed: account_invalid Bad Name"]
    assert _install(host, runner_account="nobody")[1] == ["agent-ci install failed: directory_unreadable nobody"]
    host.users["agentrunner"]["NFSHomeDirectory"] = "relative"
    assert _install(host)[1] == ["agent-ci install failed: runner_home_unknown agentrunner"]
    host.users["agentrunner"]["NFSHomeDirectory"] = HOME
    host.fail["-list /Users"] = (1, "refused")
    assert _install(host)[1] == ["agent-ci install failed: directory_unreadable /Users"]
    host.fail["-create /Groups/agentci PrimaryGroupID"] = (1, "eDSPermissionError")
    code, lines = _install(host)
    assert code == 1
    assert lines[-1].startswith("agent-ci install failed: command_failed /usr/bin/dscl . -create /Groups/agentci")
    host.files[CONFIG] = (b"not json", 0o600, 0, 0)
    assert _install(host)[1] == [f"agent-ci install failed: config_invalid {CONFIG}"]
    host.files[CONFIG] = (b"[]", 0o600, 0, 0)
    assert _install(host)[1] == [f"agent-ci install failed: config_invalid {CONFIG}"]
    del host.files[CONFIG]
    assert _install(host, repositories=())[1] == ["agent-ci install failed: config_invalid /repositories"]
    host.files[AREA] = (b"[1]", 0o640, 600, 20)
    assert _install(host)[1] == [f"agent-ci install failed: area_invalid {AREA}"]
    del host.files[AREA]
    host.files[RECORD] = (b"{", 0o600, 0, 0)
    assert _install(host)[1] == [f"agent-ci install failed: record_invalid {RECORD}"]
    del host.files[RECORD]
    host.dirs.pop(RUNNER_HOME)  # the runner was never started: its home is missing
    code, lines = _install(host)
    assert (code, lines[-1]) == (1, "agent-ci install failed: FileNotFoundError")
    host.dirs[RUNNER_HOME] = (0o700, 600, 20)
    host.fail["bootout"] = (5, "Boot-out failed: 5: Input/output error")
    code, lines = _install(host, start=True)
    assert (code, lines[-1]) == (
        1,
        "agent-ci install failed: command_failed launchctl bootout: Boot-out failed: 5: Input/output error",
    )
    host.users["agentrunner"]["UniqueID"] = "x"
    assert _install(host)[1] == ["agent-ci install failed: directory_unreadable agentrunner"]


def test_an_uninstall_that_fails_keeps_its_record() -> None:
    host = FakeHost()
    assert _install(host)[0] == 0
    host.fail[f"-delete {USERS}/agentci"] = (1, "refused")
    code, lines = _uninstall(host)
    assert code == 1
    assert lines[-1].startswith(f"agent-ci uninstall failed: command_failed /usr/bin/dscl . -delete {USERS}/agentci")
    assert RECORD in host.files
    assert _uninstall(host)[0] == 0  # a second run finishes, the steps done before are skipped or harmless


def test_an_install_that_fails_half_way_is_recorded_and_uninstalled() -> None:
    """The record is written before each step that creates something: an install that fails after creating the
    account leaves a record of it, a second install goes on, and uninstall removes exactly what was created."""
    host = FakeHost()
    host.fail["-append /Groups/agentci GroupMembership"] = (1, "eDSPermissionError")
    code, lines = _install(host)
    assert code == 1
    assert lines[-1].startswith("agent-ci install failed: command_failed /usr/bin/dscl . -append /Groups/agentci")
    assert "agentci" in host.users
    record = host.json(RECORD)
    assert record["created"] == {"group": True, "user": True, "membership": True}
    assert "dirs" not in record or record["dirs"] == []  # nothing below the base was created yet
    assert CONFIG not in host.files
    assert _install(host)[0] == 0
    assert host.json(RECORD)["created"] == {"group": True, "user": True, "membership": True}
    code, lines = _uninstall(host)
    assert code == 0, lines
    assert "agentci" not in host.users
    assert "agentci" not in host.groups
    assert host.files == {}
    assert BASE not in host.dirs
    assert RECORD_DIR not in host.dirs


def test_uninstall_takes_only_a_record_of_root_that_names_install_s_paths() -> None:
    """A record in the controller's base is no record; a record naming a path install never uses is refused."""
    host = FakeHost()
    host.dirs[BASE] = (0o750, 601, 601)
    host.files[BASE / "install.json"] = (json.dumps({"config": "/etc/passwd"}).encode(), 0o600, 601, 601)
    assert _uninstall(host) == (1, [f"agent-ci uninstall failed: nothing_installed {RECORD}"])
    assert _install(host)[0] == 0
    good = host.json(RECORD)
    for changes, code in (
        ({"dirs": ["/etc"]}, "record_invalid dirs"),
        ({"dirs": [f"{BASE}/../etc"]}, "record_invalid dirs"),
        ({"dirs": [5]}, "record_invalid dirs"),
        ({"config": "/etc/passwd"}, "record_invalid config"),
        ({"area": {"path": "/etc/passwd", "previous": None}}, "record_invalid area"),
        ({"area": {"path": "relative/ci/area.json", "previous": None}}, "record_invalid area"),
    ):
        host.files[RECORD] = (json.dumps({**good, **changes}).encode(), 0o600, 0, 0)
        assert _uninstall(host) == (1, [f"agent-ci uninstall failed: {code}"])
    host.files[RECORD] = (json.dumps({**good, "textfile_dirs": [5, str(BASE / "metrics")]}).encode(), 0o600, 0, 0)
    assert _uninstall(host)[0] == 0


def test_the_mac_host_refuses_links_below_a_less_privileged_home(tmp_path: Path) -> None:
    """A link the runner's account planted in its home (`ci` -> elsewhere) never makes root change, create or read a
    file there; a link root owns in a directory root owns is followed (the system's own links)."""
    uid, gid = os.getuid(), os.getgid()
    host = MacHost(trusted_uid=None)
    home, outside = tmp_path / "home", tmp_path / "outside"
    home.mkdir()
    outside.mkdir(mode=0o755)
    os.chmod(outside, 0o755)
    (home / "ci").symlink_to(outside)
    with pytest.raises(OSError, match=r"."):
        host.mkdir(home / "ci", mode=0o700, uid=uid, gid=gid)
    assert stat.S_IMODE(outside.stat().st_mode) == 0o755
    with pytest.raises(OSError, match=r"."):
        host.write(home / "ci" / "area.json", b"{}", mode=0o640, uid=uid, gid=gid)
    assert list(outside.iterdir()) == []
    (outside / "secret").write_text("x", encoding="utf-8")
    with pytest.raises(OSError, match=r"."):
        host.read(home / "ci" / "secret")
    (home / "file").symlink_to(outside / "secret")
    with pytest.raises(OSError, match=r"."):
        host.read(home / "file")
    os.mkfifo(home / "pipe")  # a FIFO in place of area.json: refused at once, never waited on
    with pytest.raises(OSError, match="not a regular file"):
        host.read(home / "pipe")
    (home / "folder").mkdir()
    with pytest.raises(OSError, match="not a regular file"):
        host.read(home / "folder")
    (home / "plain").write_text("y", encoding="utf-8")
    with pytest.raises(OSError, match=r"."):
        host.mkdir(home / "plain", mode=0o700, uid=uid, gid=gid)  # a file in place of the directory
    assert host.rmdir(home / "ci") is False  # a link in place of a directory is kept
    assert host.rmdir(home / "ci" / "sub") is False  # a link on the way
    assert host.rmdir(home / "missing" / "sub") is True
    host.remove(home / "ci")  # the link itself goes, not what it points to
    assert outside.is_dir()
    assert not os.path.lexists(home / "ci")
    with pytest.raises(OSError, match=r"."):
        host.read(Path("relative/file"))
    with pytest.raises(OSError, match=r"."):
        host.read(home / ".." / "outside" / "secret")
    (home / "mine").symlink_to(outside)
    trusting = MacHost(trusted_uid=os.getuid())  # a link of the trusted owner in its own directory is followed
    trusting.write(home / "mine" / "ok.json", b"{}", mode=0o600, uid=uid, gid=gid)
    assert (outside / "ok.json").read_bytes() == b"{}"


def test_a_second_install_with_another_account_is_refused() -> None:
    """The record names the accounts uninstall removes: a run with another `--account` or `--runner-account` is
    refused, so uninstall never removes an account install did not create."""
    host = FakeHost()
    assert _install(host)[0] == 0
    host.users["otherci"] = {"UniqueID": "700", "PrimaryGroupID": "700"}
    host.groups["otherci"] = {"PrimaryGroupID": "700", "GroupMembership": []}
    assert _install(host, account="otherci")[1] == ["agent-ci install failed: account_changed account agentci"]
    host.users["otherrunner"] = {"UniqueID": "701", "PrimaryGroupID": "20", "NFSHomeDirectory": HOME}
    assert _install(host, runner_account="otherrunner")[1] == [
        "agent-ci install failed: account_changed runner_account agentrunner"
    ]
    assert host.json(RECORD)["account"] == "agentci"
    assert _uninstall(host)[0] == 0
    assert "agentci" not in host.users
    assert "otherci" in host.users
    assert host.groups["otherci"]["GroupMembership"] == []


def test_a_second_install_with_another_base_or_runner_home_is_refused() -> None:
    """Uninstall takes only paths below the recorded base and the recorded `area.json`: a run with another `--base` or
    `--runner-home` is refused before anything changes, so uninstall still accepts the record."""
    host = FakeHost()
    assert _install(host)[0] == 0
    before = dict(host.files)
    other = Path("/var/other-ci")
    assert _install(host, base=other)[1] == [f"agent-ci install failed: base_changed {BASE}"]
    assert _install(host, runner_home=Path("/var/elsewhere"))[1] == [
        f"agent-ci install failed: runner_home_changed {AREA}"
    ]
    assert host.files == before
    assert not any(path == other or other in path.parents for path in host.files)
    assert _install(host, runner_home=RUNNER_HOME)[0] == 0  # the same home, named explicitly
    assert _uninstall(host)[0] == 0
    assert not host.exists(RECORD)
    assert not host.exists(AREA)


def test_install_and_uninstall_on_a_fresh_tree_with_the_real_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`MacHost` end to end on an empty tree (no record directory, no base, no `ci/` in the runner's home): the
    directory service and launchd are the double's, owners are recorded instead of set (the test does not run as
    root); the files, modes, links and walks are the real ones."""
    fake = FakeHost()
    home = tmp_path / "home"
    runner_home = home / ".local/share/agent-runner"
    runner_home.mkdir(parents=True)
    (tmp_path / "var" / "db").mkdir(parents=True)
    (tmp_path / "LaunchDaemons").mkdir()
    fake.users["agentrunner"]["NFSHomeDirectory"] = str(home)
    owners: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "fchown", lambda _fd, uid, gid: owners.append((uid, gid)))
    monkeypatch.setattr(install, "PLIST", tmp_path / "LaunchDaemons" / "swiss.dfx.agent-ci.plist")

    accounts: list[dict[str, Any]] = []

    def runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "user" in kwargs:
            accounts.append({key: kwargs[key] for key in ("user", "group", "extra_groups", "cwd", "env")})
        code, out = fake.run(argv)
        return subprocess.CompletedProcess(argv, code, out, "")

    class RootHost(MacHost):
        def euid(self) -> int:
            return 0

    host = RootHost(runner=runner)
    base, record_dir = tmp_path / "var" / "agent-ci", tmp_path / "var" / "db" / "agent-ci"
    options = _options(config=base / "config.json", base=base, record_dir=record_dir)
    assert host.read(record_dir / "install.json") is None  # a directory on the way is missing: no file
    lines: list[str] = []
    assert install.install(replace(options, dry_run=True), lines.append, host) == 0
    assert not base.exists()
    assert not record_dir.exists()
    lines.clear()
    assert install.install(options, lines.append, host) == 0, lines
    # the program ran with the controller's planned uid and group before its account existed
    assert accounts[-1] == {
        "user": 601,
        "group": 601,
        "extra_groups": [601],
        "cwd": "/",
        "env": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
    }
    assert stat.S_IMODE(record_dir.stat().st_mode) == 0o700
    assert json.loads((record_dir / "install.json").read_text())["created"]["user"] is True
    assert parse(json.loads((base / "config.json").read_text())).socket == base / "run" / "ci.sock"
    area = json.loads((runner_home / "ci" / "area.json").read_text())
    assert area == {
        "socket": str(base / "run" / "ci.sock"),
        "gid": 601,
        "spool": str(base / "spool"),
        "images": str(base / "images"),
    }
    assert stat.S_IMODE((runner_home / "ci" / "area.json").stat().st_mode) == 0o640
    assert stat.S_IMODE((base / "images").stat().st_mode) == 0o770
    assert stat.S_IMODE((base / "registry").stat().st_mode) == 0o700
    assert (601, 601) in owners
    assert (0, 0) in owners
    assert install.install(options, lines.append, host) == 0  # a second run on the real tree
    lines.clear()
    assert (
        install.uninstall(
            base, base / "config.json", lines.append, purge=False, dry_run=False, host=host, record_dir=record_dir
        )
        == 0
    ), lines
    assert not base.exists()
    assert not record_dir.exists()
    assert not (runner_home / "ci").exists()
    assert not install.PLIST.exists()
    assert "agentci" not in fake.users
    lines.clear()
    assert (
        install.uninstall(
            base, base / "config.json", lines.append, purge=False, dry_run=False, host=host, record_dir=record_dir
        )
        == 1
    )
    assert lines == [f"agent-ci uninstall failed: nothing_installed {record_dir / 'install.json'}"]


def test_repository_options() -> None:
    assert "size" not in repository_option(REPOSITORY)  # each check names its cores in `.agent/ci.json`
    assert "build_cpus" not in repository_option(REPOSITORY)  # no build rule: no build VM to size
    assert "releases" not in repository_option(REPOSITORY)
    releases = repository_option(REPOSITORY + ",release=develop>main,release=release/2026.12>main")["releases"]
    assert releases == [{"head": "develop", "base": "main"}, {"head": "release/2026.12", "base": "main"}]
    chain = repository_option(REPOSITORY + ",release=develop>staging,release=staging>main")["releases"]
    assert chain == [{"head": "develop", "base": "staging"}, {"head": "staging", "base": "main"}]
    written = configuration(None, _options(repositories=({**repository_option(REPOSITORY), "releases": chain},)))
    assert parse(written).repositories[0].releases == (("develop", "staging"), ("staging", "main"))
    assert "statuses" not in repository_option(REPOSITORY)  # the default of the configuration applies
    assert parse(written).repositories[0].statuses == "both"
    for mode in ("checks", "both", "aggregate"):
        entry = repository_option(REPOSITORY + f",statuses={mode}")
        assert entry["statuses"] == mode
        assert parse(configuration(None, _options(repositories=(entry,)))).repositories[0].statuses == mode
    for bad in (
        REPOSITORY + ",statuses=all",
        REPOSITORY + ",statuses=",
        "repo=example-org/x",
        REPOSITORY + ",color=red",
        REPOSITORY + ",size",
        REPOSITORY.replace(REPO, "no-slash"),
        REPOSITORY.replace(ORG, "not-a-uuid"),
        REPOSITORY + ",release=develop",
        REPOSITORY + ",release=develop>main>x",
        REPOSITORY + ",release=main>main",
        REPOSITORY + ",release=dev elop>main",
        REPOSITORY + ",release=develop>main,release=develop>main",
    ):
        with pytest.raises(InstallFailed, match="repository_invalid"):
            repository_option(bad)


@pytest.mark.parametrize("name", ["standard", "large", "xlarge", "huge", "4"])
def test_the_former_size_option_is_refused_vm_size_invalid(name: str) -> None:
    """`size=` named the repository's default size of its checks; each check names its own `cpus` now (D10)."""
    with pytest.raises(InstallFailed) as refused:
        repository_option(REPOSITORY + f",size={name}")
    assert refused.value.code == "vm_size_invalid"
    sentence = cpus_error(None).message.removesuffix(MISSING).rstrip()  # as `vm_size` words it
    assert refused.value.detail == f"size=: {sentence} size names are gone: {name}"


@pytest.mark.parametrize("cpus", SIZES)
def test_every_one_of_the_twelve_sizes_is_a_build_cpus_option(cpus: int) -> None:
    rule = ",build=develop>example-org/example-api:beta"
    entry = repository_option(REPOSITORY + rule + f",build_cpus={cpus}")
    assert entry["build_cpus"] == cpus
    assert parse(configuration(None, _options(repositories=(entry,)))).repositories[0].build_cpus == cpus


@pytest.mark.parametrize(
    ("option", "reason"),
    [
        (",build=develop>example-org/example-api:beta", "cores missing"),  # required with a build rule
        (",build=develop>example-org/example-api:beta,build_cpus=0", "cores out of range: 0"),
        (",build=develop>example-org/example-api:beta,build_cpus=13", "cores out of range: 13"),
        (",build_cpus=13", "cores out of range: 13"),
        (",build_cpus=large", "cores out of range: large"),
    ],
)
def test_a_build_cpus_option_out_of_range_is_refused_vm_size_invalid(option: str, reason: str) -> None:
    with pytest.raises(InstallFailed) as refused:
        repository_option(REPOSITORY + option)
    assert refused.value.code == "vm_size_invalid"
    assert refused.value.detail.endswith(reason)


def test_install_writes_and_changes_the_release_rules() -> None:
    """`--repository ...,release=develop>main` goes into the configuration; a later install without it keeps the
    repository's `installation_id` and drops the rule, as every other key of `--repository` (the option is the
    repository's whole entry)."""
    host = FakeHost()
    rule = repository_option(REPOSITORY + ",release=develop>main")
    assert _install(host, repositories=(rule,))[0] == 0
    assert host.json(CONFIG)["repositories"][0]["releases"] == [{"head": "develop", "base": "main"}]
    assert parse(host.json(CONFIG)).repositories[0].releases == (("develop", "main"),)
    data = host.json(CONFIG)
    data["repositories"][0]["installation_id"] = 77
    host.files[CONFIG] = (json.dumps(data).encode(), 0o600, 601, 601)
    assert _install(host, repositories=())[0] == 0  # without --repository the repositories and their rules stay
    assert host.json(CONFIG)["repositories"][0]["releases"] == [{"head": "develop", "base": "main"}]
    assert _install(host)[0] == 0
    assert "releases" not in host.json(CONFIG)["repositories"][0]
    assert host.json(CONFIG)["repositories"][0]["installation_id"] == 77


def test_the_configuration_keeps_unknown_shapes_out() -> None:
    kept = configuration({"app": "x", "repositories": "y"}, _options())
    assert kept["app"] == {"key_file": str(BASE / "app.pem")}
    plan = plan_install(FakeHost(), _options(textfile_dir=Path("/var/node-exporter"), runner_home=Path("/opt/runner")))
    assert any(step.text.startswith("directory /var/node-exporter") for step in plan.steps)
    assert any(step.text.startswith("write /opt/runner/ci/area.json") for step in plan.steps)
    with pytest.raises(InstallFailed, match="nothing_installed"):
        plan_uninstall(FakeHost(), BASE, CONFIG, purge=False)
    record_host = FakeHost()
    record_host.files[RECORD] = (json.dumps({"area": "x"}).encode(), 0o600, 0, 0)
    texts = [step.text for step in plan_uninstall(record_host, BASE, CONFIG, purge=False).steps]
    assert texts == ["unload the service swiss.dfx.agent-ci", f"remove {RECORD}"]


def test_the_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    host = FakeHost()
    argv = ["--config", str(CONFIG), "--textfile-dir", "/var/metrics", "install", "--repository", REPOSITORY]
    assert main([*argv, "--program", str(PROGRAM), "--poll-seconds", "45", "--dry-run"], host=host) == 0
    assert host.files == {}
    assert main([*argv, "--program", str(PROGRAM)], host=host) == 0
    assert "poll_seconds" not in host.json(CONFIG)  # the controller's default (60 s)
    assert plistlib.loads(host.files[PLIST][0])["ProgramArguments"][-1] == "/var/metrics"
    assert main(["--config", str(CONFIG), "install", "--repository", "repo=x"], host=host) == 2
    assert main(["--config", str(CONFIG), "uninstall", "--dry-run"], host=host) == 0
    assert main(["--config", str(CONFIG), "uninstall", "--purge"], host=host) == 0
    out = capsys.readouterr().out
    assert "agent-ci install failed: repository_invalid" in out
    assert "agent-ci uninstall: done" in out


def test_the_mac_host_on_the_file_system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[0] == "/missing":
            raise FileNotFoundError(argv[0])
        return subprocess.CompletedProcess(argv, 3, "out\n", "err\n")

    host = MacHost(runner=runner)
    assert host.run(["/bin/echo", "x"]) == (3, "out\nerr\n")
    assert host.run(["/missing"]) == (127, "FileNotFoundError")
    uid, gid = os.getuid(), os.getgid()
    folder = tmp_path / "base"
    host.mkdir(folder, mode=0o750, uid=uid, gid=gid)
    host.mkdir(folder, mode=0o700, uid=uid, gid=gid)  # an existing directory gets the mode
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    target = folder / "config.json"
    assert host.read(target) is None
    host.write(target, b"{}", mode=0o600, uid=uid, gid=gid)
    assert host.read(target) == b"{}"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert host.exists(target)

    def refuse(_source: Any, _target: Any, **_kwargs: Any) -> None:
        raise OSError("read-only")

    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", refuse)
        with pytest.raises(OSError, match="read-only"):
            host.write(target, b"[]", mode=0o600, uid=uid, gid=gid)
    assert sorted(path.name for path in folder.iterdir()) == ["config.json"]  # no temporary file is left
    assert host.read(target) == b"{}"
    assert host.rmdir(folder) is False
    host.remove(target)
    host.remove(target)
    assert host.rmdir(folder) is True
    assert host.rmdir(folder) is True
    assert host.euid() == os.geteuid()


# -- the program the service starts and the controller's own program environment (module docstring step 5) ----------


def _python_host() -> FakeHost:
    host = FakeHost()
    host.files[PYTHON] = (b"", 0o755, 0, 0)
    return host


def _program(host: FakeHost) -> dict[str, Any]:
    entry: dict[str, Any] = host.json(RECORD)["program"]
    return entry


def _service(host: FakeHost) -> list[str]:
    arguments: list[str] = plistlib.loads(host.files[PLIST][0])["ProgramArguments"]
    return arguments


def test_install_refuses_a_program_the_controller_cannot_run_before_anything_changes() -> None:
    """The program the plist would start runs with `--help` as the controller's account (its planned uid and group,
    before the account exists); one it cannot run - a home of 0750, a `.venv` or interpreter of 0700 - is refused
    before anything changes instead of a plist that never starts."""
    host = FakeHost()
    host.fail_as["--help"] = (127, "env: python3: Permission denied\n")
    assert _install(host) == (
        1,
        [
            f"agent-ci install failed: program_not_executable {PROGRAM} (exit 127: env: python3: Permission denied)"
            + install.PROGRAM_HINT
        ],
    )
    assert host.as_calls == [([str(PROGRAM), *SERVICE_ARGS, "--help"], 601, 601)]
    assert host.files == {}
    assert "agentci" not in host.users
    assert not any(call[2] == "-create" for call in host.calls if call[0] == DSCL)
    host.fail_as["--help"] = (1, "")
    assert _install(host)[1] == [
        f"agent-ci install failed: program_not_executable {PROGRAM} (exit 1){install.PROGRAM_HINT}"
    ]
    # without --program and without a program environment the service starts this interpreter with the module
    code, lines = _install(host, program=None)
    assert code == 0, lines
    assert _service(host)[:3] == [sys.executable, "-m", "agent_runner.ci.controller"]
    assert f"+ check that agentci can run {sys.executable} -m agent_runner.ci.controller as the controller" in lines
    # a dry run without root runs nothing as the controller's account
    host.root = False
    calls = len(host.as_calls)
    code, lines = _install(host, dry_run=True)
    assert code == 0
    assert f"would check that agentci can run {PROGRAM} as the controller" in lines
    assert len(host.as_calls) == calls


def test_install_with_a_source_builds_the_controller_s_own_program_environment() -> None:
    """`--source <commit>`: a virtual environment of root below the program directory (group the controller's, 0750),
    the package from that commit, the service started from its interpreter with the module; the same commit again
    keeps it, another commit builds a new one and keeps the one before, and uninstall removes them all."""
    host = _python_host()
    code, lines = _install(host, program=None, source=COMMITS[0])
    assert code == 0, lines
    first = _program(host)["current"]
    assert _program(host) == {"dir": str(PROGRAM_DIR), "envs": [first], "current": first, "source": COMMITS[0]}
    env = PROGRAM_DIR / first
    python = str(env / "bin" / "python")
    assert host.dirs[PROGRAM_DIR] == (0o750, 0, 601)  # root's: the service cannot rewrite its own program
    assert str(PROGRAM_DIR) in host.json(RECORD)["dirs"]
    assert [call for call in host.calls if call[0] in (str(PYTHON), python)] == [
        [str(PYTHON), "-m", "venv", str(env)],
        [
            python,
            "-m",
            "pip",
            "install",
            "--no-cache-dir",
            "--disable-pip-version-check",
            f"dfx-agent[platform] @ git+https://github.com/DFXswiss/agent@{COMMITS[0]}",
        ],
    ]
    assert install.BUILD_TIMEOUT in host.timeouts
    program = [python, "-m", "agent_runner.ci.controller"]
    assert ([str(PYTHON), "-I", "-c", install.PYTHON_CHECK], 601, 601) in host.as_calls
    assert host.as_calls[-1] == ([*program, *SERVICE_ARGS, "--help"], 601, 601)
    assert _service(host)[:3] == program
    # the same commit again: the environment stays, nothing is built
    calls = len(host.calls)
    code, lines = _install(host, program=None, source=COMMITS[0], start=True)
    assert code == 0, lines
    assert f"+ check that agentci can run {' '.join(program)} as the controller" in lines
    assert not any("venv" in call or "pip" in call for call in host.calls[calls:])
    assert _program(host)["loaded"] == first  # --start records what launchd runs
    # without --source the recorded environment stays the program
    assert _install(host, program=None)[0] == 0
    assert _service(host)[:3] == program
    # another commit builds a new environment; the one before stays
    assert _install(host, program=None, source=COMMITS[1])[0] == 0
    second = _program(host)["current"]
    assert second.startswith("222222222222-")
    assert _program(host)["envs"] == [first, second]
    code, lines = _install(host, program=None, source=COMMITS[2])
    assert code == 0, lines
    third = _program(host)["current"]
    assert _program(host)["envs"] == [first, second, third]  # a run without --start removes none
    assert not any("remove the program environment" in line for line in lines)
    # an environment that lost its interpreter is built again; with --start the new one is loaded first, then all but
    # it and the one made before it go
    del host.files[PROGRAM_DIR / third / "bin" / "python"]
    code, lines = _install(host, program=None, source=COMMITS[2], start=True)
    assert code == 0, lines
    fourth = _program(host)["current"]
    assert _program(host)["envs"] == [third, fourth]
    assert _program(host)["loaded"] == fourth
    assert f"+ remove the program environment {env}" in lines
    assert f"+ remove the program environment {PROGRAM_DIR / second}" in lines
    assert env not in host.dirs
    assert Path(python) not in host.files
    code, lines = _uninstall(host)
    assert code == 0, lines
    assert not any(path == PROGRAM_DIR or PROGRAM_DIR in path.parents for path in [*host.files, *host.dirs])


def test_the_environment_needs_the_platform_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    """The controller imports `psycopg_pool` at start (runner metrics and store), which only the extra `platform`
    installs: install asks `pip` for `dfx-agent[platform]`; without the extra the program check refuses it and the
    environment goes again (the double fails `--help` as the real interpreter does)."""
    host = _python_host()
    monkeypatch.setattr(install, "EXTRA", "test")  # an extra that does not bring psycopg-pool
    code, lines = _install(host, program=None, source=COMMITS[0])
    assert code == 1
    assert lines[-1].endswith("/bin/python (exit 1: ModuleNotFoundError: No module named 'psycopg_pool')")
    assert lines[-1].startswith(f"agent-ci install failed: program_not_executable {PROGRAM_DIR}/111111111111-")
    assert _program(host)["envs"] == []
    assert [path for path in host.dirs if path.parent == PROGRAM_DIR] == []
    monkeypatch.undo()
    assert _install(host, program=None, source=COMMITS[0])[0] == 0
    requirement = host.installed[PROGRAM_DIR / _program(host)["current"]]
    assert requirement == f"dfx-agent[platform] @ git+https://github.com/DFXswiss/agent@{COMMITS[0]}"


def test_an_install_stopped_before_the_build_leaves_a_record_uninstall_takes() -> None:
    """The program directory is named in the record the `_dir` step's mark saves, so an install that stops between
    creating it and the build (here: the directory cannot be made) still leaves a record uninstall accepts."""
    host = _python_host()
    made = host.mkdir

    def refuse(path: Path, *, mode: int, uid: int, gid: int) -> None:
        if path == PROGRAM_DIR:
            raise PermissionError(str(path))
        made(path, mode=mode, uid=uid, gid=gid)

    host.mkdir = refuse  # type: ignore[method-assign]
    code, lines = _install(host, program=None, source=COMMITS[0])
    assert (code, lines[-1]) == (1, "agent-ci install failed: PermissionError")
    record = host.json(RECORD)
    assert str(PROGRAM_DIR) in record["dirs"]
    assert record["program"] == {"dir": str(PROGRAM_DIR), "envs": []}
    code, lines = _uninstall(host)
    assert code == 0, lines
    assert RECORD not in host.files


def test_a_dry_run_without_root_builds_and_runs_nothing() -> None:
    host = _python_host()
    host.root = False
    code, lines = _install(host, program=None, source=COMMITS[0], dry_run=True)
    assert code == 0, lines
    assert any(line.startswith(f"would build the program environment {PROGRAM_DIR}/111111111111-") for line in lines)
    assert PROGRAM_DIR not in host.dirs
    assert host.as_calls == []
    assert not any(call[0] == str(PYTHON) for call in host.calls)


def test_only_a_run_with_start_removes_environments_also_across_a_reboot() -> None:
    """A loaded with `--start`; B without it points the plist at B, and after a reboot launchd runs B (`RunAtLoad`),
    whatever was loaded before; C and D without `--start` remove nothing. Then `--start` with D loads D and removes
    everything except D and the one made before it (C). A `--start` of a program that is no environment removes none."""
    host = _python_host()
    assert _install(host, program=None, source=COMMITS[0], start=True)[0] == 0
    first = _program(host)["current"]
    assert _program(host)["loaded"] == first
    code, lines = _install(host, program=None, source=COMMITS[1])
    assert code == 0, lines
    second = _program(host)["current"]
    # a reboot: launchd starts what the plist names - B, not the recorded `loaded` A
    assert _service(host)[0] == str(PROGRAM_DIR / second / "bin" / "python")
    assert _program(host)["loaded"] == first
    for commit in (COMMITS[2], "4" * 40):
        code, lines = _install(host, program=None, source=commit)
        assert code == 0, lines
        assert not any("remove the program environment" in line for line in lines)
    third, fourth = _program(host)["envs"][2:]
    assert _program(host)["envs"] == [first, second, third, fourth]
    assert all(PROGRAM_DIR / name / "bin" / "python" in host.files for name in (first, second, third, fourth))
    code, lines = _install(host, program=None, source="4" * 40, start=True, dry_run=True)
    assert code == 0, lines
    assert f"would remove the program environment {PROGRAM_DIR / first}" in lines
    assert len(_program(host)["envs"]) == 4  # a dry run removes nothing
    code, lines = _install(host, program=None, source="4" * 40, start=True)  # D is reused and loaded
    assert code == 0, lines
    assert lines.index(f"+ remove the program environment {PROGRAM_DIR / first}") > lines.index(
        "+ load the service swiss.dfx.agent-ci"
    )
    assert _program(host)["envs"] == [third, fourth]
    assert _program(host)["loaded"] == fourth
    assert PROGRAM_DIR / first not in host.dirs
    assert PROGRAM_DIR / second not in host.dirs
    assert _install(host, start=True)[0] == 0  # --program: no environment of install is loaded, none is removed
    assert "loaded" not in _program(host)
    assert _program(host)["envs"] == [third, fourth]


LOAD_COMMAND = f"sudo {LAUNCHCTL} bootstrap system {PLIST}"


def test_a_reinstall_waits_until_launchd_has_removed_the_service() -> None:
    """Defect of live operation: `bootout` returns before launchd has removed the service, and the `bootstrap` right
    after it failed with `5: Input/output error`, leaving the service unloaded. Install waits until `launchctl print`
    no longer finds the service, then loads it at the first try."""
    host = FakeHost()
    assert _install(host, start=True)[0] == 0
    host.exit_s = 3.2  # the controller takes 3.2 s to stop
    calls = len(host.calls)
    code, lines = _install(host, start=True)
    assert (code, lines[-1]) == (0, "agent-ci install: done")
    assert host.loaded
    launchctl = [call[1] for call in host.calls[calls:] if call[0] == LAUNCHCTL]
    assert launchctl == ["bootout", *["print"] * 5, "bootstrap"]  # gone at the fifth poll, then one bootstrap
    assert host.slept == [firewall.POLL_SECONDS] * 4  # the firewall watcher's window for the same race


def test_a_bootstrap_is_tried_again_while_launchd_answers_input_output_error() -> None:
    """A service that takes longer to go than the window: while launchd answers `5: Input/output error`, install waits
    again until it is gone and tries anew (as the firewall watcher's reload), and loads it - within a bound."""
    host = FakeHost()
    assert _install(host, start=True)[0] == 0
    window = firewall.UNLOAD_POLLS * firewall.POLL_SECONDS
    host.exit_s = window + 3.0
    calls = len(host.calls)
    code, lines = _install(host, start=True)
    assert (code, lines[-1]) == (0, "agent-ci install: done")
    assert host.loaded
    assert [call[1] for call in host.calls[calls:] if call[0] == LAUNCHCTL].count("bootstrap") == 2
    assert sum(host.slept) <= window * firewall.BOOTSTRAP_ATTEMPTS  # bounded
    # another refusal of launchd is not tried again
    host.exit_s = 0.0
    host.fail["bootstrap system"] = (37, "Bootstrap failed: 37: Operation already in progress")
    code, lines = _install(host, start=True)
    assert lines[-1] == (
        "agent-ci install failed: service_not_loaded swiss.dfx.agent-ci is NOT running (Bootstrap failed: 37: "
        f"Operation already in progress, 1 tries); load it with: {LOAD_COMMAND}"
    )


def test_a_load_that_still_fails_says_the_service_is_not_running_and_keeps_a_record() -> None:
    """A service launchd never lets go of: after `BOOTSTRAP_ATTEMPTS` the run fails with exit status 1 and
    `service_not_loaded`, which says that the service is NOT running and names the command that loads it. The plist and
    the record are written (without `loaded`: nothing is loaded), no environment is removed, and a second run - or
    that command - loads it; uninstall removes everything."""
    host = _python_host()
    for commit in COMMITS:
        assert _install(host, program=None, source=commit)[0] == 0
    assert _install(host, program=None, source=COMMITS[2], start=True)[0] == 0
    assert "loaded" in _program(host)
    host.exit_s = 10_000.0
    code, lines = _install(host, program=None, source=COMMITS[2], start=True)
    assert code == 1
    assert lines[-1] == (
        "agent-ci install failed: service_not_loaded swiss.dfx.agent-ci is NOT running (Bootstrap failed: 5: "
        f"Input/output error, {firewall.BOOTSTRAP_ATTEMPTS} tries); load it with: {LOAD_COMMAND}"
    )
    assert not host.loaded
    record = host.json(RECORD)
    assert "loaded" not in record["program"]  # nothing is loaded
    assert record["plist"] is True
    assert record["service_program"] == _service(host)[:3]
    assert len(record["program"]["envs"]) == 2  # pruned by the earlier --start, not by this one
    assert not any("remove the program environment" in line for line in lines)
    host.exit_s = 0.0
    host.clock = host.gone_at  # launchd let go meanwhile
    code, lines = _install(host, program=None, start=True)  # the second run loads it
    assert code == 0, lines
    assert host.service_loaded()
    assert _program(host)["loaded"] == _program(host)["current"]
    code, lines = _uninstall(host)
    assert code == 0, lines
    assert not host.service_loaded()
    assert PLIST not in host.files


def test_a_bootout_waits_for_the_service_in_uninstall_as_well() -> None:
    host = FakeHost()
    assert _install(host, start=True)[0] == 0
    host.exit_s = 1.5
    code, lines = _uninstall(host)
    assert code == 0, lines
    assert host.slept == [firewall.POLL_SECONDS] * 2


def test_a_program_environment_that_fails_is_removed_and_the_plist_stays() -> None:
    """A build or check that fails removes the new environment again (rollback): the record names only what exists,
    and the plist still starts the program before it."""
    fresh = _python_host()
    fresh.fail["-m venv"] = (1, "")
    code, lines = _install(fresh, program=None, source=COMMITS[0])
    assert code == 1
    assert lines[-1].startswith(f"agent-ci install failed: program_build_failed -m venv {PROGRAM_DIR}/111111111111-")
    assert lines[-1].endswith(" (exit 1)")
    assert PLIST not in fresh.files
    assert _program(fresh) == {"dir": str(PROGRAM_DIR), "envs": []}
    assert "plist" not in fresh.json(RECORD)
    host = _python_host()
    assert _install(host, program=None, source=COMMITS[0])[0] == 0
    plist, first = host.files[PLIST], _program(host)["current"]
    host.fail["pip install"] = (1, "Collecting dfx-agent\nERROR: could not fetch\n")
    code, lines = _install(host, program=None, source=COMMITS[1])
    assert code == 1
    assert lines[-1] == "agent-ci install failed: program_build_failed -m pip install (exit 1: ERROR: could not fetch)"
    assert host.files[PLIST] == plist
    assert _program(host)["envs"] == [first]
    assert [path.name for path in host.dirs if path.parent == PROGRAM_DIR] == [first]
    host.fail_as["-m agent_runner.ci.controller --config"] = (1, "ModuleNotFoundError: No module named 'httpx'\n")
    code, lines = _install(host, program=None, source=COMMITS[1])
    assert code == 1
    assert lines[-1].startswith(f"agent-ci install failed: program_not_executable {PROGRAM_DIR}/222222222222-")
    assert lines[-1].endswith("/bin/python (exit 1: ModuleNotFoundError: No module named 'httpx')")
    assert host.files[PLIST] == plist
    assert _program(host) == {"dir": str(PROGRAM_DIR), "envs": [first], "current": first, "source": COMMITS[0]}
    assert [path.name for path in host.dirs if path.parent == PROGRAM_DIR] == [first]


def test_the_interpreter_and_the_source_of_a_program_environment() -> None:
    """The interpreter must not lie below the runner's home, must not belong to the runner's or the controller's
    account and must start as the controller's account; a path source must be a checkout of root outside the runner's
    home."""
    host = FakeHost()
    hint = "; " + install.PYTHON_HINT
    assert _install(host, program=None, source=COMMITS[0])[1] == [
        "agent-ci install failed: python_unusable none of " + ", ".join(str(path) for path in install.PYTHONS) + hint
    ]
    other = install.PYTHONS[1]
    host.files[PYTHON] = host.files[other] = (b"", 0o755, 0, 0)
    host.real[PYTHON] = (Path(HOME) / ".local/share/uv/python/bin/python3.12", 0, 0o700)
    host.real[other] = (other, 600, 0o755)
    assert _install(host, program=None, source=COMMITS[0])[1] == [
        f"agent-ci install failed: python_unusable {PYTHON}: below the runner's home; {other}: owned by uid 600{hint}"
    ]
    host.real[other] = (other, 0, 0o755)
    host.fail_as["-I -c"] = (1, "")
    assert _install(host, program=None, source=COMMITS[0])[1] == [
        f"agent-ci install failed: python_unusable {PYTHON}: below the runner's home; "
        f"{other}: not Python 3.11 with venv as the controller's account (exit 1){hint}"
    ]
    assert _install(host, program=None, source=COMMITS[0])[0] == 0  # the next usable interpreter
    assert next(call for call in host.calls if "venv" in call)[0] == str(other)
    explicit = Path("/opt/python/bin/python3")
    assert _install(host, program=None, source=COMMITS[1], python=explicit)[1] == [
        f"agent-ci install failed: python_unusable {explicit}: missing{hint}"
    ]
    assert _install(host, python=explicit)[1] == [f"agent-ci install failed: python_without_source {explicit}"]
    for text in ("main", "relative/checkout", "/missing"):
        assert _install(host, program=None, source=text)[1] == [
            "agent-ci install failed: source_invalid a full commit SHA or the absolute path of a checkout"
        ]
    opt = CHECKOUT.parent
    for checkout, parent in (
        ((0o755, 501, 20), (0o755, 0, 0)),  # the checkout of another account
        ((0o775, 0, 0), (0o755, 0, 0)),  # group-writable
        ((0o755, 0, 0), (0o777, 0, 0)),  # root's, but in a directory anyone can write: swappable before pip runs
        ((0o755, 0, 0), (0o755, 501, 20)),  # root's, but in a directory of another account
    ):
        host.dirs[CHECKOUT], host.dirs[opt] = checkout, parent
        assert _install(host, program=None, source=str(CHECKOUT))[1] == [
            f"agent-ci install failed: source_untrusted {CHECKOUT}"
        ]
    host.dirs[CHECKOUT], host.dirs[opt] = (0o755, 0, 0), (0o755, 0, 0)
    host.real[CHECKOUT] = (RUNNER_HOME / "checkout", 0, 0o755)  # a link into the runner's home
    assert _install(host, program=None, source=str(CHECKOUT))[1] == [
        f"agent-ci install failed: source_untrusted {RUNNER_HOME / 'checkout'}"
    ]
    del host.real[CHECKOUT]
    # every entry below the checkout: root's, not group/other-writable, a link only to a place inside
    sub, module = CHECKOUT / "src", CHECKOUT / "src" / "module.py"
    cases: list[tuple[dict[Path, Any], dict[Path, Any], dict[Path, Path], Path]] = [
        ({module: (b"", 0o644, 501, 20)}, {}, {}, module),  # a file of another account
        ({module: (b"", 0o664, 0, 20)}, {}, {}, module),  # a group-writable file
        ({}, {sub: (0o755, 501, 20)}, {}, sub),  # a subdirectory of another account
        ({}, {sub: (0o775, 0, 20)}, {}, sub),  # a group-writable subdirectory
        ({}, {}, {sub / "escape": Path("/etc")}, sub / "escape"),  # a link leading outside the checkout
    ]
    for files, dirs, links, offending in cases:
        host.dirs[sub], host.files[module], host.links = (0o755, 0, 0), (b"", 0o644, 0, 0), dict(links)
        host.files.update(files)
        host.dirs.update(dirs)
        assert _install(host, program=None, source=str(CHECKOUT))[1] == [
            f"agent-ci install failed: source_untrusted {offending}"
        ]
    host.dirs[sub], host.files[module], host.links = (0o755, 0, 0), (b"", 0o644, 0, 0), {sub / "same": module}
    assert _install(host, program=None, source=str(CHECKOUT))[0] == 0  # a link to a place inside is fine
    entry = _program(host)
    assert entry["current"].startswith("path-")
    assert entry["source"] == str(CHECKOUT)
    assert next(call for call in reversed(host.calls) if "pip" in call)[-1] == f"{CHECKOUT}[platform]"
    assert _install(host, program=None, source=str(CHECKOUT))[0] == 0  # a path is built again: it may have changed
    assert _program(host)["current"] != entry["current"]


def test_the_program_directory_and_its_record() -> None:
    """The program directory needs its parent, stays the same on every later run (`program_dir_changed`), and a
    record that names anything else than environments below it is refused by install and uninstall alike."""
    host = _python_host()
    assert _install(host, program=None, source=COMMITS[0], program_dir=Path("/missing/agent-ci"))[1] == [
        "agent-ci install failed: program_dir_invalid /missing"
    ]
    assert _install(host, program=None, source=COMMITS[0])[0] == 0
    assert _install(host, program_dir=Path("/opt/other-ci"))[1] == [
        f"agent-ci install failed: program_dir_changed {PROGRAM_DIR}"
    ]
    good = host.json(RECORD)
    for program in (
        "x",
        {"dir": 5, "envs": []},
        {"dir": str(PROGRAM_DIR), "envs": "x"},
        {"dir": "relative/agent-ci", "envs": []},
        {"dir": "/usr", "envs": []},
        {"dir": "/usr/local/../etc", "envs": []},
        {"dir": str(PROGRAM_DIR), "envs": ["../etc"]},
        {"dir": str(PROGRAM_DIR), "envs": [5]},
        {"dir": str(PROGRAM_DIR), "envs": [], "current": "gone"},
        {"dir": str(PROGRAM_DIR), "envs": [], "loaded": "gone"},
    ):
        host.files[RECORD] = (json.dumps({**good, "program": program}).encode(), 0o600, 0, 0)
        assert _install(host)[1] == ["agent-ci install failed: record_invalid program"]
        assert _uninstall(host) == (1, ["agent-ci uninstall failed: record_invalid program"])


def test_the_command_line_of_the_program_environment(capsys: pytest.CaptureFixture[str]) -> None:
    host = _python_host()
    argv = ["--config", str(CONFIG), "install", "--repository", REPOSITORY]
    with pytest.raises(SystemExit):
        main([*argv, "--program", str(PROGRAM), "--source", COMMITS[0]], host=host)
    assert "not allowed with argument" in capsys.readouterr().err
    other = Path("/opt/agent-programs")
    host.dirs[Path("/opt")] = (0o755, 0, 0)
    assert main([*argv, "--source", COMMITS[0], "--python", str(PYTHON), "--program-dir", str(other)], host=host) == 0
    assert _program(host)["dir"] == str(other)
    assert any(call[:3] == [str(PYTHON), "-m", "venv"] for call in host.calls)
    assert _service(host)[0].startswith(f"{other}/111111111111-")


def test_the_mac_host_runs_as_an_account_resolves_and_removes_trees(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []

    def runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(kwargs)
        if kwargs.get("user") == 99:
            raise PermissionError("not root")
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    host = MacHost(runner=runner, timeout=7.0)
    assert host.run(["/bin/true"], timeout=60.0) == (0, "ok")
    assert seen[-1]["timeout"] == 60.0
    assert host.run(["/bin/true"]) == (0, "ok")
    assert seen[-1]["timeout"] == 7.0
    assert host.run_as(["/bin/true"], uid=601, gid=602) == (0, "ok")
    assert {key: seen[-1][key] for key in ("user", "group", "extra_groups", "cwd", "env", "timeout")} == {
        "user": 601,
        "group": 602,
        "extra_groups": [602],
        "cwd": "/",
        "env": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
        "timeout": 7.0,
    }
    assert host.run_as(["/bin/true"], uid=99, gid=99) == (127, "PermissionError")
    interpreter = tmp_path / "python3.12"
    interpreter.write_text("", encoding="utf-8")
    interpreter.chmod(0o755)
    (tmp_path / "python3").symlink_to(interpreter)
    assert host.resolve(tmp_path / "python3") == (interpreter.resolve(), os.getuid(), 0o755)
    assert host.resolve(tmp_path / "missing") is None
    env = tmp_path / "programs" / "env"
    (env / "bin").mkdir(parents=True)
    (env / "bin" / "python").write_text("", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x", encoding="utf-8")
    (env / "link").symlink_to(outside)
    walking = MacHost(trusted_uid=None)
    walking.remove_tree(env)
    assert not os.path.lexists(env)
    assert (outside / "keep").exists()  # a link below is removed, not followed
    walking.remove_tree(env)  # already gone
    walking.remove_tree(tmp_path / "missing" / "env")  # a directory on the way is missing


def test_the_mac_host_checks_a_source_checkout_and_everything_in_it(tmp_path: Path) -> None:
    """`untrusted`: `profiling.install.check_tree` on the checkout and every directory above it (up to `top`), then
    every entry below it by `lstat`, never following a link; the first path that is not the owner's alone."""
    tree = tmp_path / "tree"
    checkout = tree / "checkout"
    sub = checkout / "sub"
    sub.mkdir(parents=True)
    (sub / "module.py").write_text("", encoding="utf-8")
    (checkout / "a.py").write_text("", encoding="utf-8")
    (checkout / "inside").symlink_to(sub / "module.py")
    for path in (tree, checkout, sub):
        path.chmod(0o755)
    for path in (sub / "module.py", checkout / "a.py"):
        path.chmod(0o644)
    mine = MacHost(trusted_uid=os.getuid(), top=tree)
    assert mine.untrusted(checkout) is None
    tree.chmod(0o777)  # a parent anyone can write
    assert mine.untrusted(checkout) == checkout
    tree.chmod(0o755)
    assert mine.untrusted(tree / "missing") == tree / "missing"
    assert MacHost(trusted_uid=None, top=tree).untrusted(checkout) == (None if os.getuid() == 0 else checkout)
    (sub / "module.py").chmod(0o664)  # a group-writable file inside
    assert mine.untrusted(checkout) == sub / "module.py"
    assert mine.untrusted(checkout, below=False) is None  # the directory and those above it only (`--program-dir`)
    tree.chmod(0o777)
    assert mine.untrusted(checkout, below=False) == checkout
    tree.chmod(0o755)
    (sub / "module.py").chmod(0o644)
    sub.chmod(0o775)  # a group-writable subdirectory
    assert mine.untrusted(checkout) == sub
    sub.chmod(0o755)
    (sub / "escape").symlink_to(tmp_path)  # a link leading outside the checkout
    assert mine.untrusted(checkout) == sub / "escape"
    (sub / "escape").unlink()
    if os.getuid() != 0:  # root reads every directory
        sub.chmod(0o000)  # a directory that cannot be read is no proof
        assert mine.untrusted(checkout) == sub
        sub.chmod(0o755)
    # an entry of another account (only root could make one here): its `lstat` as such
    other = os.stat_result((stat.S_IFREG | 0o644, 0, 0, 1, os.getuid() + 1, 0, 0, 0, 0, 0))
    assert install._owned(other, sub / "module.py", checkout, os.getuid()) is False


def test_the_mac_host_sleeps_with_its_sleeper() -> None:
    seen: list[float] = []
    MacHost(sleeper=seen.append).sleep(0.5)
    assert seen == [0.5]


# -- defects of live operation ----------------------------------------------------------------------------------------


def test_the_controller_answers_the_usage_the_program_check_expects(capsys: pytest.CaptureFixture[str]) -> None:
    """The check of the program (`_check_program`) runs it with the plist's arguments and `--help`; the real controller
    answers exactly what install expects, before it reads any configuration."""
    with pytest.raises(SystemExit) as done:
        main([*SERVICE_ARGS, "--help"])
    assert done.value.code == 0
    assert capsys.readouterr().out.startswith(install.CONTROLLER_USAGE)
    assert CONTROLLER_HELP.startswith(install.CONTROLLER_USAGE)


def test_install_refuses_a_program_that_is_not_the_controller_before_anything_changes() -> None:
    """Defect of live operation: `--program <venv>/bin/python --start` passed the check `python --help` and wrote a
    plist launchd restarted as `python --config ...` in a loop. The check runs the program with the plist's own
    arguments: a bare interpreter refuses `--config`, a program that starts but is no controller does not answer its
    usage; both are refused before anything is written or loaded."""
    host = FakeHost()
    python = "/opt/venv/bin/python"
    code, lines = _install(host, program=(python,), start=True)
    assert code == 1
    assert lines == [
        f"agent-ci install failed: program_not_executable {python} (exit 2: Try `python -h' for more information.)"
        + install.PROGRAM_HINT
    ]
    assert host.as_calls == [([python, *SERVICE_ARGS, "--help"], 601, 601)]
    assert (host.files, host.loaded, "agentci" in host.users) == ({}, False, False)
    assert not any(call[0] == LAUNCHCTL for call in host.calls)
    host.fail_as["/usr/bin/true"] = (0, "")
    code, lines = _install(host, program=("/usr/bin/true",), start=True)
    assert (code, lines) == (
        1,
        [
            "agent-ci install failed: program_not_controller /usr/bin/true (no `usage: agent-ci` on --help)"
            + install.PROGRAM_HINT
        ],
    )
    assert (host.files, host.loaded) == ({}, False)
    # a program environment install built is checked the same way, without the hint of --program
    built = _python_host()
    built.fail_as["-m agent_runner.ci.controller --config"] = (0, "usage: something else\n")
    code, lines = _install(built, program=None, source=COMMITS[0])
    assert code == 1
    assert lines[-1].startswith(f"agent-ci install failed: program_not_controller {PROGRAM_DIR}/111111111111-")
    assert lines[-1].endswith("/bin/python (no `usage: agent-ci` on --help)")
    assert _program(built)["envs"] == []  # removed again
    assert PLIST not in built.files


def test_a_change_of_the_configuration_alone_keeps_the_recorded_program() -> None:
    """Defect of live operation: changing only `--repository` (a release rule) needed `--program` or `--source` again.
    Without both, install keeps the program the record names as the one the plist starts, says so (also in a dry run)
    and checks it again."""
    host = FakeHost()
    assert _install(host)[0] == 0
    assert host.json(RECORD)["service_program"] == [str(PROGRAM)]
    rule = repository_option(REPOSITORY + ",release=develop>main")
    code, lines = _install(host, program=None, repositories=(rule,), dry_run=True)
    assert code == 0, lines
    assert f"would keep the recorded program {PROGRAM} (neither --program nor --source given)" in lines
    calls = len(host.as_calls)
    code, lines = _install(host, program=None, repositories=(rule,), start=True)
    assert code == 0, lines
    assert f"+ keep the recorded program {PROGRAM} (neither --program nor --source given)" in lines
    assert _service(host)[0] == str(PROGRAM)
    assert host.as_calls[calls:] == [([str(PROGRAM), *SERVICE_ARGS, "--help"], 601, 601)]  # checked again
    assert host.json(CONFIG)["repositories"][0]["releases"] == [{"head": "develop", "base": "main"}]
    assert host.loaded
    # `--program` after a program environment: the plist's program, not the environment, is kept
    envs = _python_host()
    assert _install(envs, program=None, source=COMMITS[0], start=True)[0] == 0
    current = _program(envs)["current"]
    assert envs.json(RECORD)["service_program"] == [str(PROGRAM_DIR / current / "bin/python"), "-m", install.MODULE]
    assert _install(envs, program=None, start=True)[0] == 0  # the environment is kept and recorded as loaded
    assert _program(envs)["loaded"] == current
    assert _install(envs, start=True)[0] == 0
    assert _install(envs, program=None, start=True)[0] == 0
    assert _service(envs)[0] == str(PROGRAM)
    assert "loaded" not in _program(envs)
    # a record from before `service_program` keeps the recorded environment, as before
    record = envs.json(RECORD)
    record.pop("service_program")
    envs.files[RECORD] = (json.dumps(record).encode(), 0o600, 0, 0)
    assert _install(envs, program=None)[0] == 0
    assert _service(envs)[:3] == [str(PROGRAM_DIR / current / "bin/python"), "-m", install.MODULE]
    for bad in ("x", [], ["relative/agent-ci"], [str(PROGRAM), 5], [str(PROGRAM), ""]):
        envs.files[RECORD] = (json.dumps({**record, "service_program": bad}).encode(), 0o600, 0, 0)
        assert _install(envs, program=None)[1] == ["agent-ci install failed: record_invalid service_program"]


def test_python_unusable_names_the_version_and_the_documented_way() -> None:
    """Defect of live operation: a device whose only Python was 3.9 got `python_unusable` without a way out. The
    refusal names the version and the runbook section, which exists; install downloads nothing."""
    assert "Python 3.11 or later outside the runner's home" in install.PYTHON_HINT
    runbook = Path(__file__).parents[4] / "docs/platform/runbooks/ci-controller.md"
    assert "docs/platform/runbooks/ci-controller.md, section 1.1" in install.PYTHON_HINT
    assert "### 1.1 A Python for the program environment" in runbook.read_text(encoding="utf-8")
    host = FakeHost()
    host.files[Path("/usr/bin/python3")] = (b"", 0o755, 0, 0)
    host.fail_as["-I -c"] = (1, "")  # Python 3.9: the check ends with 1
    code, lines = _install(host, program=None, source=COMMITS[0])
    assert code == 1
    assert lines == [
        "agent-ci install failed: python_unusable /usr/bin/python3: not Python 3.11 with venv as the controller's "
        f"account (exit 1); {install.PYTHON_HINT}"
    ]
    assert not any("curl" in call or "installer" in call for call in host.calls)
    assert host.files == {Path("/usr/bin/python3"): (b"", 0o755, 0, 0)}


def test_the_program_directory_is_checked_before_anything_is_recorded() -> None:
    """Review finding of #684: `--program-dir` went into the record unchecked, and a shape the record reader refuses
    blocked every later install and uninstall. Now the shape, the place and the owners are checked first."""
    host = _python_host()
    host.dirs[Path("/opt")] = (0o755, 0, 0)
    host.dirs[Path("/srv")] = (0o755, 0, 0)
    shape = "(absolute, without .., two levels below / at least)"
    place = "(inside the base or a runner's home, or holds one)"
    owners = "(not root's alone, or a directory above it is not)"
    cases: list[tuple[Path, dict[str, Any], str]] = [
        (Path("relative/agent-ci"), {}, f"relative/agent-ci {shape}"),
        (Path("/opt"), {}, f"/opt {shape}"),
        (Path("/usr/local/../agent-ci"), {}, f"/usr/local/../agent-ci {shape}"),
        (BASE / "programs", {}, f"{BASE / 'programs'} {place}"),
        (RUNNER_HOME / "programs", {}, f"{RUNNER_HOME / 'programs'} {place}"),
        (Path(HOME) / "programs", {}, f"{Path(HOME) / 'programs'} {place}"),
        (Path("/srv/ci"), {"base": Path("/srv/ci/base")}, f"/srv/ci {place}"),
    ]
    for directory, changes, reason in cases:
        assert _install(host, program=None, source=COMMITS[0], program_dir=directory, **changes)[1] == [
            f"agent-ci install failed: program_dir_invalid {reason}"
        ]
    for opt in ((0o775, 0, 0), (0o755, 501, 20)):  # a parent others can write or own
        host.dirs[Path("/opt")] = opt
        assert _install(host, program=None, source=COMMITS[0], program_dir=Path("/opt/agent-ci"))[1] == [
            f"agent-ci install failed: program_dir_invalid /opt {owners}"
        ]
    host.dirs[Path("/opt")] = (0o755, 0, 0)
    host.dirs[Path("/opt/agent-ci")] = (0o755, 501, 20)  # the directory itself belongs to another account
    assert _install(host, program=None, source=COMMITS[0], program_dir=Path("/opt/agent-ci"))[1] == [
        f"agent-ci install failed: program_dir_invalid /opt/agent-ci {owners}"
    ]
    host.real[Path("/opt")] = (Path(HOME) / "opt", 600, 0o755)  # a link to a directory of the runner
    assert _install(host, program=None, source=COMMITS[0], program_dir=Path("/opt/agent-ci"))[1] == [
        f"agent-ci install failed: program_dir_invalid {Path(HOME) / 'opt'} {owners}"
    ]
    assert host.files == {PYTHON: (b"", 0o755, 0, 0)}  # nothing recorded, nothing written
    del host.real[Path("/opt")]
    host.dirs[Path("/opt/agent-ci")] = (0o750, 0, 0)
    code, lines = _install(host, program=None, source=COMMITS[0], program_dir=Path("/opt/agent-ci"))
    assert code == 0, lines
    assert _program(host)["dir"] == "/opt/agent-ci"
    assert _uninstall(host)[0] == 0


def test_every_failure_ends_with_a_non_zero_exit_status(tmp_path: Path) -> None:
    """Defect of live operation: an operator script must rely on the exit status of `install` and `uninstall`, not on
    their text. The process itself (`python -m agent_runner.ci.controller`, as the runbook runs it) ends with 1 when
    install or uninstall fails; `main` returns 1 for a load that fails and 0 only when done."""
    config = str(tmp_path / "config.json")
    for argv in (
        ["install", "--dry-run", "--runner-account", "nosuchrunner", "--program", "/bin/false"],
        ["uninstall", "--dry-run", "--base", str(tmp_path)],
    ):
        done = subprocess.run(
            [sys.executable, "-m", "agent_runner.ci.controller", "--config", config, *argv],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert done.returncode == 1, done.stdout + done.stderr
        assert f"agent-ci {argv[0]} failed: " in done.stdout
    host = FakeHost()
    argv = ["--config", str(CONFIG), "install", "--repository", REPOSITORY, "--program", str(PROGRAM), "--start"]
    assert main(argv, host=host) == 0
    host.exit_s = 10_000.0
    assert main(argv, host=host) == 1
    assert main(["--config", str(CONFIG), "uninstall"], host=host) == 0
    host.fail[f"-delete {USERS}/agentci"] = (1, "refused")
    assert _install(host)[0] == 0
    assert main(["--config", str(CONFIG), "uninstall"], host=host) == 1
