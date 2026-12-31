"""`agent-runner workvm install|uninstall|status` and `workvm firewall render|check` through `run_cli` (spec 13 sections
6.1-6.4): a recording fake `Machine` answers every command and keeps every written file, the effective UID comes from
the injected host, so nothing needs root or touches the machine."""

from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.cli import run_cli
from agent_runner.errors import RunnerError
from agent_runner.vm.lima import Lima
from agent_runner.workvm import accounts, firewall, service, unquota, volume
from agent_runner.workvm import cli as workvm_cli

SUDO = (firewall.SUDO, "-n")
DS_USERS = "/" + "Users"  # dscl record directory, joined so no home path literal appears
CONTAINER_PLIST = plistlib.dumps({"APFSContainerReference": "disk3"}).decode()
VOLUME_UUID = "0A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D"
FSTAB_ENTRY = f"UUID={VOLUME_UUID} /var/agent-workvm apfs rw\n"
HOOKED_MAIN = 'scrub-anchor "com.apple/*" all\nanchor "com.apple/*" all\nanchor "com.cloudflare.warp_svc" all\n'


@dataclass
class FakeMachine:
    """Answers the commands of the work VM CLI; `answers` overrides one exact argv."""

    uids: dict[str, int] = field(default_factory=lambda: {"runner": 501})
    gid: int | None = None
    mounted: bool = False
    dirs: set[str] = field(default_factory=set)
    """Directories that exist (`remove_dir` removes one only when it is not in `full_dirs`)."""
    full_dirs: set[str] = field(default_factory=set)
    visudo_ok: bool = True
    egress: str | None = "utun3"
    answers: dict[tuple[str, ...], tuple[int, str]] = field(default_factory=dict)
    calls: list[tuple[str, ...]] = field(default_factory=list)
    files: dict[str, tuple[str, int]] = field(default_factory=dict)
    pf_conf: str = 'scrub-anchor "com.apple/*"\nanchor "com.apple/*"\nload anchor "com.apple" from "x"\n'
    main: str = HOOKED_MAIN
    flushed: bool = False
    removed: list[str] = field(default_factory=list)
    given: list[tuple[str, int, int]] = field(default_factory=list)
    """`give_lima_config` calls (home, uid, gid); `give_fails` makes it refuse like a planted link."""
    give_fails: bool = False
    volume_at: str | None = None
    """Where the volume hangs when it is not mounted at the home root ("" unmounted); None: no volume (unless
    `mounted`)."""
    fstab: str | None = None
    """`/etc/fstab` before the test (None: no such file)."""
    watcher: bool = True
    """The watcher's LaunchDaemon is loaded and runs (`launchctl print`); `bootout` unloads it, `bootstrap` loads it
    unless `watcher_sticks` is false (the bootstrap that did not stick, HOT-57)."""
    watcher_sticks: bool = True
    state: str | None = "ok utun3"
    """The state line the running watcher writes (`watcher_state` answers None while no watcher runs)."""
    slept: list[float] = field(default_factory=list)

    def volumes(self) -> str:
        """`diskutil list -plist` with the volume when there is one, beside the system volume."""
        entries: list[dict[str, str]] = [
            {"VolumeName": "Data", "DeviceIdentifier": "disk3s5", "VolumeUUID": "F" * 8 + "-FFFF-FFFF-FFFF-" + "F" * 12}
        ]
        if self.mounted or self.volume_at is not None:
            entry = {"VolumeName": accounts.VOLUME_NAME, "DeviceIdentifier": "disk3s7", "VolumeUUID": VOLUME_UUID}
            where = accounts.HOME_ROOT if self.mounted else self.volume_at
            if where:
                entry["MountPoint"] = where
            entries.append(entry)
        return plistlib.dumps({"AllDisksAndPartitions": [{"APFSVolumes": entries}, {"Partitions": []}]}).decode()

    def live(self, argv: tuple[str, ...]) -> tuple[int, str]:
        slots = [
            firewall.Slot(index=i, account=name, uid=uid, ssh_port=47200 + i)
            for i, (name, uid) in enumerate((n, u) for n, u in self.uids.items() if n != "runner")
        ]
        anchor = firewall.render(slots, self.egress, 500)
        if firewall.ANCHOR_UP_PATH in self.files and self.egress:  # what the watcher loads from what install wrote
            anchor = self.files[firewall.ANCHOR_UP_PATH][0].replace(firewall.EGRESS_TOKEN, self.egress)
        elif firewall.ANCHOR_PATH in self.files:
            anchor = self.files[firewall.ANCHOR_PATH][0]
        outputs = {
            firewall.READ_COMMANDS[0]: "Status: Enabled for 1 days\n",
            firewall.READ_COMMANDS[1]: "" if self.flushed else anchor,
            firewall.READ_COMMANDS[2]: self.main,
            firewall.READ_COMMANDS[3]: "lo0\nen0\n",
            firewall.READ_COMMANDS[4]: "\n".join((*firewall.BLOCKED_V4, *firewall.BLOCKED_V6)) + "\n",
            firewall.READ_COMMANDS[5]: f"  {firewall.ANCHOR}\n  com.apple/200.AirDrop\n",
        }
        return 0, outputs[argv]

    def run(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        key = tuple(argv)
        self.calls.append(key)
        bare = key[2:] if key[:2] == SUDO else key
        if key in self.answers:
            code, out = self.answers[key]
        elif bare in firewall.READ_COMMANDS:
            code, out = self.live(bare)
        elif key[0] == workvm_cli.ID:
            uid = self.uids.get(key[-1])
            code, out = (1, "") if uid is None else (0, f"{uid}\n")
        elif key[:3] == (accounts.DSCL, ".", "-read"):
            code, out = (1, "") if self.gid is None else (0, f"PrimaryGroupID: {self.gid}\n")
        elif key[:3] == (accounts.DSCL, ".", "-list") and key[3] == "/Users":
            code, out = (
                0,
                "root 0\nnobody -2\nrunner 501\nweird\n" + "".join(f"{n} {u}\n" for n, u in self.uids.items()),
            )
        elif key[:3] == (accounts.DSCL, ".", "-list"):
            code, out = 0, "wheel 0\nstaff 20\nother 600\n"
        elif key[:2] == (accounts.DISKUTIL, "info"):
            code, out = 0, CONTAINER_PLIST
        elif key == (accounts.DISKUTIL, "list", "-plist"):
            code, out = 0, self.volumes()
        elif key == (firewall.LAUNCHCTL, "print", f"system/{firewall.DAEMON_LABEL}"):
            code, out = (0, "\tstate = running\n") if self.watcher else (113, "")
        else:
            code, out = 0, ""
            self.effect(key)
        return subprocess.CompletedProcess(list(argv), code, out, "")

    def effect(self, key: tuple[str, ...]) -> None:
        """What a changing command does to the fake machine."""
        if key[:3] == (accounts.DSCL, ".", "-delete") and key[3].startswith(DS_USERS + "/"):
            self.uids.pop(key[3].rsplit("/", 1)[1], None)
        elif key[:3] == (accounts.DSCL, ".", "-delete"):
            self.gid = None
        elif key == (firewall.PFCTL, "-a", firewall.ANCHOR, "-F", "all"):
            self.flushed = True
        elif key == (firewall.LAUNCHCTL, "bootout", f"system/{firewall.DAEMON_LABEL}"):
            self.watcher = False
        elif key == (firewall.LAUNCHCTL, "bootstrap", "system", firewall.DAEMON_PATH):
            self.watcher = self.watcher_sticks
        elif key[:3] == (accounts.DISKUTIL, "apfs", "deleteVolume"):
            self.mounted, self.volume_at = False, None
        elif key[:3] == (accounts.DISKUTIL, "apfs", "addVolume"):
            self.mounted = True
        elif key[:2] == (accounts.DISKUTIL, "unmount"):
            self.mounted, self.volume_at = False, ""
        elif key[:3] == (accounts.DISKUTIL, "mount", "-mountPoint"):
            self.mounted, self.volume_at = key[3] == accounts.HOME_ROOT, key[3]

    def run_input(self, argv: Sequence[str], text: str, timeout: float) -> subprocess.CompletedProcess[str]:
        self.calls.append((*argv, "<stdin>"))
        return subprocess.CompletedProcess(list(argv), 0 if self.visudo_ok else 1, "", "")

    def write_file(self, path: str, content: str, mode: int) -> None:
        self.files[path] = (content, mode)

    def read_file(self, path: str) -> str:
        if path in self.files:
            return self.files[path][0]
        if path == volume.FSTAB:
            if self.fstab is None:
                raise FileNotFoundError(path)
            return self.fstab
        if path == accounts.WRAPPER_PATH:  # nothing is installed yet
            raise FileNotFoundError(path)
        return self.pf_conf

    def is_mount(self, path: str) -> bool:
        return self.mounted

    def remove_file(self, path: str) -> None:
        self.files.pop(path, None)
        self.removed.append(path)

    def exists(self, path: str) -> bool:
        return path in self.files or path in self.dirs

    def remove_dir(self, path: str) -> None:
        if path not in self.full_dirs:
            self.dirs.discard(path)

    def machine(self) -> workvm_cli.Machine:
        return workvm_cli.Machine(
            run=self.run,
            run_input=self.run_input,
            write_file=self.write_file,
            read_file=self.read_file,
            is_mount=self.is_mount,
            remove_file=self.remove_file,
            exists=self.exists,
            remove_dir=self.remove_dir,
            give_lima_config=self.give_lima_config,
            sleep=self.slept.append,
            watcher_state=self.watcher_state,
        )

    def watcher_state(self) -> str | None:
        return self.state if self.watcher else None

    def give_lima_config(self, home: str, uid: int, gid: int) -> str:
        self.given.append((home, uid, gid))
        if self.give_fails:
            raise RunnerError("workvm_install_failed", "lima_config")
        return "present"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeMachine:
    machine = FakeMachine()
    monkeypatch.setattr(workvm_cli, "default_machine", machine.machine)
    return machine


@pytest.fixture(autouse=True)
def two_slot_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """A device whose RAM above the host's base need (4 GiB), with the bounded overcommit of the admission (twice it),
    holds two work VMs of one core with their host share (2256 MiB each): two slot accounts."""
    monkeypatch.setattr(workvm_cli, "physical_memory_mib", lambda: 4096 + 2256)


@pytest.fixture
def cli(make_host: Callable[..., Any], runner_home: Path) -> Callable[..., tuple[int, str, str]]:
    def call(*argv: str, euid: int = 0, **env: str) -> tuple[int, str, str]:
        values = {"AGENT_RUNNER_HOME": str(runner_home), **env}
        captured = make_host(values, geteuid=lambda: euid)
        code = run_cli(["workvm", *argv], captured.host)
        return code, captured.stdout.getvalue(), captured.stderr.getvalue()

    return call


INSTALL = ("install", "--runner-account", "runner")


def test_install_creates_everything(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    code, out, err = cli(*INSTALL)
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "runner.workvm.install step=volume action=created path=/var/agent-workvm fstab=added mount=ok",
        "runner.workvm.install step=images path=/var/agent-workvm/images",
        "runner.workvm.install step=group action=created name=workvm gid=601",
        "runner.workvm.install step=accounts count=2 created=2",
        f"runner.workvm.install step=wrapper path={accounts.WRAPPER_PATH}",
        f"runner.workvm.install step=sudoers path={accounts.SUDOERS_PATH}",
        "runner.workvm.install step=retired count=0",
        "runner.workvm.install step=firewall steps=9 anchor=com.apple/000.agent.workvm",
        "runner.workvm.install step=watcher state=ok egress=utun3",
        "runner.workvm.install result=ok slots=2",
    ]
    # the volume has no quota (#1855): it shares the container's whole free space
    assert (accounts.DISKUTIL, "apfs", "addVolume", "disk3", "APFS", "AgentWorkVM",
            "-mountpoint", "/var/agent-workvm") in fake.calls  # fmt: skip
    assert not any("-quota" in call for call in fake.calls)
    assert (accounts.DSCL, ".", "-create", "/Groups/workvm", "PrimaryGroupID", "601") in fake.calls
    assert (accounts.DSCL, ".", "-create", f"{DS_USERS}/wvm00", "UniqueID", "602") in fake.calls
    assert (accounts.DSCL, ".", "-create", f"{DS_USERS}/wvm01", "UniqueID", "603") in fake.calls
    # the wrapper knows each slot account by the UID the install gave it: no directory lookup per call
    assert fake.files[accounts.WRAPPER_PATH] == (accounts.wrapper_script({"wvm00": 602, "wvm01": 603}), 0o755)
    assert "  602) user=wvm00 ;;\n  603) user=wvm01 ;;\n" in fake.files[accounts.WRAPPER_PATH][0]
    # the daemon may mount the volume back by its UUID (bug of 2026-12-04)
    rule = accounts.sudoers("runner", ["wvm00", "wvm01"], volume_commands=volume.daemon_commands(VOLUME_UUID))
    assert fake.files[accounts.SUDOERS_PATH] == (rule, 0o440)
    slots = [firewall.Slot(0, "wvm00", 602, 47200), firewall.Slot(1, "wvm01", 603, 47201)]
    assert fake.files[firewall.ANCHOR_PATH] == (firewall.render(slots, None, 500), 0o644)
    assert fake.files[firewall.WATCH_PATH][1] == 0o755
    assert firewall.PF_CONF not in fake.files  # never written
    assert (firewall.PFCTL, "-f", firewall.PF_CONF) not in fake.calls  # the main ruleset is never loaded
    assert (firewall.PFCTL, "-a", firewall.ANCHOR, "-f", firewall.ANCHOR_PATH) in fake.calls
    assert (firewall.LAUNCHCTL, "bootstrap", "system", firewall.DAEMON_PATH) in fake.calls
    # the mount point survives a restart only through fstab (HOT-25)
    assert fake.files[volume.FSTAB] == (FSTAB_ENTRY, 0o644)


def test_install_from_a_source_tree_alone_does_the_same(
    fake: FakeMachine, monkeypatch: pytest.MonkeyPatch, runner_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`main`: how a device that updates itself runs `install` (`scripts/release/runner_update.py`)."""
    monkeypatch.setenv("AGENT_RUNNER_HOME", str(runner_home))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert workvm_cli.main(["--runner-account", "runner"]) == 0
    out, err = capsys.readouterr()
    assert (out.splitlines()[-1], err) == ("runner.workvm.install result=ok slots=2", "")
    assert fake.files[accounts.SUDOERS_PATH][1] == 0o440
    monkeypatch.setattr(os, "geteuid", lambda: 501)
    assert workvm_cli.main(["--runner-account", "runner"]) == 1
    assert capsys.readouterr() == ("", "runner.error code=workvm_root_required\n")


def test_install_creates_the_accounts_the_ram_can_use(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-059 addendum 4, ADR-075 addendum 2: as many slot accounts as the admission admits work VMs of one core
    (the RAM above the reserve with the overcommit); an old WORKVM_SLOTS changes nothing."""
    monkeypatch.setattr(workvm_cli, "physical_memory_mib", lambda: 7500)  # base 4096: twice 3404 hold 3 of 2256
    code, out, _ = cli(*INSTALL, AGENT_RUNNER_WORKVM_SLOTS="1")
    assert code == 0
    assert "runner.workvm.install step=accounts count=3 created=3" in out.splitlines()
    assert out.splitlines()[-1] == "runner.workvm.install result=ok slots=3"
    code, out, _ = cli("status", euid=501)
    assert out.splitlines()[0] == "runner.workvm.status slots=3 self=no accounts=0 missing=3"


def test_install_keeps_what_exists(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.mounted = True
    fake.gid = 650
    fake.uids.update({"wvm00": 700, "wvm01": 701})
    code, out, _ = cli(*INSTALL, "--bandwidth-mbit", "100")
    assert code == 0
    assert out.splitlines()[:4] == [
        "runner.workvm.install step=volume action=present path=/var/agent-workvm fstab=added mount=ok",
        "runner.workvm.install step=images path=/var/agent-workvm/images",
        "runner.workvm.install step=group action=present name=workvm gid=650",
        "runner.workvm.install step=accounts count=2 created=0",
    ]
    assert not any(call[:3] == (accounts.DSCL, ".", "-create") for call in fake.calls)
    assert not any(call[:3] == (accounts.DISKUTIL, "apfs", "addVolume") for call in fake.calls)
    # an installation before HOT-18 left _config root-owned: install gives it to the slot accounts
    assert fake.given == [(f"{accounts.HOME_ROOT}/wvm00", 700, 650), (f"{accounts.HOME_ROOT}/wvm01", 701, 650)]
    slots = [firewall.Slot(0, "wvm00", 700, 47200), firewall.Slot(1, "wvm01", 701, 47201)]
    assert fake.files[firewall.ANCHOR_PATH][0] == firewall.render(slots, None, 100)


def test_install_one_account_missing(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.uids["wvm00"] = 602
    code, out, _ = cli(*INSTALL)
    assert code == 0
    assert "runner.workvm.install step=accounts count=2 created=1" in out.splitlines()
    assert (accounts.DSCL, ".", "-create", f"{DS_USERS}/wvm01", "UniqueID", "603") in fake.calls
    assert fake.given == [(f"{accounts.HOME_ROOT}/wvm00", 602, 601)]


def test_install_refuses_a_lima_config_it_cannot_give(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    fake.uids.update({"wvm00": 700, "wvm01": 701})
    fake.give_fails = True
    code, _, err = cli(*INSTALL)
    assert (code, err) == (1, "runner.error code=workvm_install_failed name=lima_config\n")


@pytest.mark.parametrize(
    "case",
    [
        (INSTALL, {}, 501, "runner.error code=workvm_root_required"),
        (
            INSTALL,
            {"AGENT_RUNNER_WORKVM_SLOTS_SELF": "1", "AGENT_RUNNER_TEST_MODE": "1"},
            0,
            "runner.error code=workvm_slots_self name=WORKVM_SLOTS_SELF",
        ),
        (
            ("install", "--runner-account", "Bad Name"),
            {},
            0,
            "runner.error code=workvm_accounts_invalid name=account",
        ),
        (
            ("install", "--runner-account", "ghost"),
            {},
            0,
            "runner.error code=workvm_account_missing name=runner_account",
        ),
        (
            (*INSTALL, "--bandwidth-mbit", "0"),
            {},
            0,
            "runner.error code=workvm_firewall_invalid name=bandwidth_mbit",
        ),
    ],
)
def test_install_refusals(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]], case: tuple[tuple[str, ...], dict[str, str], int, str]
) -> None:
    argv, env, euid, error = case
    code, out, err = cli(*argv, euid=euid, **env)
    assert (code, out, err) == (1, "", error + "\n")
    assert fake.files == {}
    assert not any(call[0] in (accounts.DSCL, accounts.DISKUTIL) for call in fake.calls)


def test_install_failing_volume_command(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.answers[("/bin/mkdir", "-p", accounts.HOME_ROOT)] = (1, "")
    code, out, err = cli(*INSTALL)
    assert (code, out, err) == (1, "", "runner.error code=workvm_install_failed name=mkdir\n")


@pytest.mark.parametrize("path", ["/Users", "/Groups"])
def test_install_failing_id_listing(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]], path: str) -> None:
    fake.mounted = True
    key = "UniqueID" if path == "/Users" else "PrimaryGroupID"
    fake.answers[(accounts.DSCL, ".", "-list", path, key)] = (1, "")
    code, _, err = cli(*INSTALL)
    assert (code, err) == (1, "runner.error code=workvm_install_failed name=dscl\n")


def test_install_unreadable_group(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.mounted = True
    fake.answers[(accounts.DSCL, ".", "-read", "/Groups/workvm", "PrimaryGroupID")] = (0, "PrimaryGroupID: x\n")
    code, _, err = cli(*INSTALL)
    assert (code, err) == (1, "runner.error code=workvm_install_failed name=dscl\n")


def test_install_refused_sudoers(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.mounted = True
    fake.visudo_ok = False
    code, out, err = cli(*INSTALL)
    assert (code, err) == (1, "runner.error code=workvm_sudoers_invalid\n")
    assert accounts.SUDOERS_PATH not in fake.files
    # checked before anything of the slots changes: no wrapper, no retired accounts ended
    assert accounts.WRAPPER_PATH not in fake.files
    assert "step=wrapper" not in out
    assert "step=retired" not in out


def test_install_failing_firewall(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.mounted = True
    fake.answers[(firewall.PFCTL, "-a", firewall.ANCHOR, "-n", "-f", firewall.ANCHOR_PATH)] = (1, "")
    code, out, err = cli(*INSTALL)
    assert (code, err) == (1, "runner.error code=workvm_firewall_install name=pfctl\n")
    assert "step=firewall" not in out


def test_install_fails_when_the_watcher_does_not_stay_loaded(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    """HOT-57: the update's `workvm install` reported success although the watcher's LaunchDaemon was not loaded
    afterwards. Now a bootstrap that does not stick is retried and, when the watcher never runs, `install` ends with
    a failure and its reason - never `result=ok`."""
    fake.mounted = True
    fake.watcher_sticks = False
    code, out, err = cli(*INSTALL)
    assert (code, err) == (1, "runner.error code=workvm_firewall_install name=watcher_not_running\n")
    assert "result=ok" not in out
    bootstraps = [call for call in fake.calls if call[:2] == (firewall.LAUNCHCTL, "bootstrap")]
    assert len(bootstraps) == firewall.BOOTSTRAP_ATTEMPTS
    assert firewall.STATE_PATH in fake.removed  # no old `ok` survives the reload


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"state": "unhooked"}, "watcher_unhooked"),
        ({"egress": "utun9", "state": "ok utun3"}, None),
    ],
)
def test_install_waits_for_the_watcher_and_the_matching_anchor(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]], change: dict[str, Any], reason: str | None
) -> None:
    """The watcher runs but reports a problem: `install` fails with the watcher's reason after waiting
    `VERIFY_POLLS`. A live anchor on another interface than the watcher reports still matches its own rendering."""
    fake.mounted = True
    for name, value in change.items():
        setattr(fake, name, value)
    code, out, err = cli(*INSTALL)
    if reason is None:
        assert (code, err) == (0, "")
        assert "runner.workvm.install step=watcher state=ok egress=utun9" in out.splitlines()
        assert fake.slept == []
    else:
        assert (code, err) == (1, f"runner.error code=workvm_firewall_install name={reason}\n")
        assert fake.slept == [firewall.POLL_SECONDS] * (firewall.VERIFY_POLLS - 1)


def test_install_fails_on_an_anchor_that_does_not_match(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    fake.mounted = True
    fake.answers[firewall.READ_COMMANDS[1]] = (0, "block return out quick all user = 602\n")
    code, _, err = cli(*INSTALL)
    assert (code, err) == (1, "runner.error code=workvm_firewall_install name=anchor_mismatch\n")


def test_install_with_fewer_slots_ends_the_retired_accounts_first(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    """HOT-57 point 5: the slot number follows the RAM; an earlier install made more slot accounts. Every process of
    an account the new install no longer names is killed before its rules leave the anchor (while the old anchor
    still names it), and the new anchor blocks it entirely: no VM of it runs on without a boundary."""
    fake.mounted = True
    fake.uids.update({"wvm00": 602, "wvm01": 603, "wvm02": 604, "wvm07": 609})
    code, out, err = cli(*INSTALL)
    assert (code, err) == (0, "")
    assert "runner.workvm.install step=retired count=2" in out.splitlines()
    kills = [call for call in fake.calls if call[0] == firewall.PKILL]
    assert kills == [(firewall.PKILL, "-KILL", "-u", "wvm02"), (firewall.PKILL, "-KILL", "-u", "wvm07")]
    first_load = fake.calls.index((firewall.PFCTL, "-a", firewall.ANCHOR, "-f", firewall.ANCHOR_PATH))
    assert all(fake.calls.index(kill) < first_load for kill in kills)
    anchor = fake.files[firewall.ANCHOR_PATH][0]
    retired = "block return out quick user 604\n# retired slot account\nblock return out quick user 609\n"
    assert retired in anchor
    assert anchor.index(retired) < anchor.index("user unknown")  # the unattributed guard comes last
    assert "wvm02" not in fake.files[accounts.SUDOERS_PATH][0]
    assert "wvm02" not in fake.files[accounts.WRAPPER_PATH][0]


def _pgrep(account: str) -> tuple[str, ...]:
    return (unquota.SH, "-c", unquota.PROBE_SCRIPT, "sh", unquota.PGREP, "-l", "-u", account)


@pytest.mark.parametrize(
    "case",
    [
        ((0, f"41 distnoted\n42 limactl\n\n{unquota.EXIT_MARK}0\n"), "wvm02"),
        ((1, ""), "unknown"),  # no answer is never idle
        ((0, f"41 distnoted\n\n{unquota.EXIT_MARK}0\n"), None),
        ((0, f"\n{unquota.EXIT_MARK}1\n"), None),
    ],
    ids=["a VM", "no answer", "per-user services", "nothing"],
)
def test_an_installation_no_person_started_ends_no_running_vm(
    fake: FakeMachine,
    monkeypatch: pytest.MonkeyPatch,
    runner_home: Path,
    capsys: pytest.CaptureFixture[str],
    case: tuple[tuple[int, str], str | None],
) -> None:
    """The memory reserve grew, so the device has fewer slots: a VM of a retired slot runs on, and `main` says so."""
    answer, name = case
    monkeypatch.setenv("AGENT_RUNNER_HOME", str(runner_home))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    fake.mounted = True
    fake.uids.update({"wvm00": 602, "wvm01": 603, "wvm02": 604})
    fake.answers[_pgrep("wvm02")] = answer
    code = workvm_cli.main(["--runner-account", "runner"])
    kills = [call for call in fake.calls if call[0] == firewall.PKILL]
    if name is None:
        assert (code, kills) == (0, [(firewall.PKILL, "-KILL", "-u", "wvm02")])
        return
    assert (code, kills) == (1, [])
    assert capsys.readouterr().err == f"runner.error code=workvm_slots_busy name={name}\n"
    # what lets the runner reach that VM stays as it is
    kept = (accounts.WRAPPER_PATH, accounts.SUDOERS_PATH, firewall.ANCHOR_PATH)
    assert not any(path in fake.files for path in kept)


@pytest.mark.parametrize(
    "case",
    [
        (3, [], "wvm00", "wvm00"),  # a slot goes: the VMs of the slots that stay would end as well
        (3, [], "wvm02", "wvm02"),
        (3, [], None, None),
        (3, [604], "wvm00", None),  # the installation already retired that slot
        (2, [], "wvm00", None),  # as many slots as before
        (2, [603], "wvm00", "wvm00"),  # a slot comes back that the loaded anchor blocks
    ],
)
def test_the_check_before_a_restart_names_a_vm_the_new_runner_would_end(
    fake: FakeMachine,
    monkeypatch: pytest.MonkeyPatch,
    runner_home: Path,
    capsys: pytest.CaptureFixture[str],
    case: tuple[int, list[int], str | None, str | None],
) -> None:
    """Each case: the slot accounts that exist, the UIDs the loaded anchor blocks, the account of the VM, the answer."""
    accounts_there, blocked, running, name = case
    monkeypatch.setenv("AGENT_RUNNER_HOME", str(runner_home))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    names = [f"wvm{index:02d}" for index in range(accounts_there)]
    fake.uids.update({account: 602 + index for index, account in enumerate(names)})
    fake.files[accounts.WRAPPER_PATH] = (accounts.wrapper_script({name: fake.uids[name] for name in names}), 0o755)
    fake.files[firewall.ANCHOR_PATH] = (firewall.render([], None, 500, blocked), 0o644)
    before = dict(fake.files)
    for account in names:
        fake.answers[_pgrep(account)] = (0, f"\n{unquota.EXIT_MARK}1\n")
    if running is not None:
        fake.answers[_pgrep(running)] = (0, f"42 limactl\n\n{unquota.EXIT_MARK}0\n")
    code = workvm_cli.main(["--runner-account", "runner", "--check"])
    out, err = capsys.readouterr()
    if name is None:
        assert (code, err) == (0, "")
        assert out.startswith("runner.workvm.check result=ok slots=2 ")
    else:
        assert (code, out, err) == (1, "", f"runner.error code=workvm_slots_busy name={name}\n")
    # a runner that is not restarted knows no other slots, whether a VM runs or not
    other = "wvm02" if accounts_there == 3 and not blocked else "wvm01" if blocked == [603] else None
    assert workvm_cli.main(["--runner-account", "runner", "--check-running"]) == (0 if other is None else 1)
    err = capsys.readouterr().err
    assert err == ("" if other is None else f"runner.error code=workvm_slots_changed name={other}\n")
    assert fake.files == before
    assert not any(call[0] in (firewall.PKILL, firewall.PFCTL, firewall.LAUNCHCTL) for call in fake.calls)
    monkeypatch.setattr(os, "geteuid", lambda: 501)
    assert workvm_cli.main(["--runner-account", "runner", "--check"]) == 1
    assert capsys.readouterr().err == "runner.error code=workvm_root_required\n"


@pytest.mark.parametrize(
    ("kept", "running", "name"),
    [(2, "wvm02", "wvm02"), (2, "wvm01", None), (3, "wvm02", None), (1, "wvm01", "wvm01"), (0, None, None)],
)
def test_idle_names_a_vm_in_a_slot_an_installation_would_take_away(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]], kept: int, running: str | None, name: str | None
) -> None:
    """What the release command asks before `workvm install`, whose fewer slots end what runs in the others."""
    names = ["wvm00", "wvm01", "wvm02"]
    fake.uids.update({account: 602 + index for index, account in enumerate(names)})
    fake.files[accounts.WRAPPER_PATH] = (accounts.wrapper_script({each: fake.uids[each] for each in names}), 0o755)
    before = dict(fake.files)
    for account in names:
        fake.answers[_pgrep(account)] = (0, f"\n{unquota.EXIT_MARK}1\n")
    if running is not None:
        fake.answers[_pgrep(running)] = (0, f"42 limactl\n\n{unquota.EXIT_MARK}0\n")
    asked = ("idle", "--from", str(kept))
    if name is None:
        assert cli(*asked) == (0, f"runner.workvm.idle result=ok slots={kept} beyond={3 - kept}\n", "")
    else:
        assert cli(*asked) == (1, "", f"runner.error code=workvm_slots_busy name={name}\n")
    assert cli(*asked, euid=501)[::2] == (1, "runner.error code=workvm_root_required\n")
    del fake.uids["wvm02"]  # a lookup without an answer is no missing account
    assert cli(*asked) == (1, "", "runner.error code=workvm_slots_busy name=unknown\n")
    assert fake.files == before
    assert not any(call[0] in (firewall.PKILL, firewall.PFCTL, firewall.LAUNCHCTL) for call in fake.calls)


@pytest.mark.parametrize("running", ["wvm00", "wvm02", None])
def test_a_device_that_updates_itself_asks_whether_any_slot_runs_a_vm(
    fake: FakeMachine,
    monkeypatch: pytest.MonkeyPatch,
    runner_home: Path,
    capsys: pytest.CaptureFixture[str],
    running: str | None,
) -> None:
    """`--idle` of `main`, after an installation on the way back failed; it changes nothing."""
    monkeypatch.setenv("AGENT_RUNNER_HOME", str(runner_home))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    names = ["wvm00", "wvm01", "wvm02"]
    fake.uids.update({account: 602 + index for index, account in enumerate(names)})
    fake.files[accounts.WRAPPER_PATH] = (accounts.wrapper_script({each: fake.uids[each] for each in names}), 0o755)
    before = dict(fake.files)
    for account in names:
        fake.answers[_pgrep(account)] = (0, f"\n{unquota.EXIT_MARK}1\n")
    if running is not None:
        fake.answers[_pgrep(running)] = (0, f"42 limactl\n\n{unquota.EXIT_MARK}0\n")
    assert workvm_cli.main(["--runner-account", "runner", "--idle"]) == (0 if running is None else 1)
    err = capsys.readouterr().err
    assert err == ("" if running is None else f"runner.error code=workvm_slots_busy name={running}\n")
    assert fake.files == before


@pytest.mark.parametrize("table", [True, False], ids=["a wrapper with a table", "no wrapper"])
def test_an_installation_no_person_started_adds_no_slot(
    fake: FakeMachine,
    monkeypatch: pytest.MonkeyPatch,
    runner_home: Path,
    capsys: pytest.CaptureFixture[str],
    table: bool,
) -> None:
    """The settings allow two slots, one is installed and runs a VM: the runner that just started counts one, so the
    boundary it checks (`service.boundary_status`) must still be the one of that slot, and the VM stays."""
    monkeypatch.setenv("AGENT_RUNNER_HOME", str(runner_home))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    fake.mounted = True
    fake.uids["wvm00"] = 602
    if table:
        fake.files[accounts.WRAPPER_PATH] = (accounts.wrapper_script({"wvm00": 602}), 0o755)
    fake.answers[_pgrep("wvm00")] = (0, f"42 limactl\n\n{unquota.EXIT_MARK}0\n")
    monkeypatch.setattr(service, "installed", lambda slots: slots[0][1] in fake.uids)
    possible = accounts.slot_accounts("", 2, 47200)
    served = service.installed_slots(possible, lambda: fake.files.get(accounts.WRAPPER_PATH, ("", 0))[0])
    assert workvm_cli.main(["--runner-account", "runner", "--check"]) == 0
    assert capsys.readouterr().out == "runner.workvm.check result=ok slots=1 leaving=0\n"
    assert workvm_cli.main(["--runner-account", "runner"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "runner.workvm.install result=ok slots=1"
    assert "wvm01" not in fake.uids
    assert not any(call[0] == firewall.PKILL for call in fake.calls)
    found = service.boundary_status(served, fake.run, fake.watcher_state)
    assert found is not None
    assert found.problems == ()


@pytest.mark.parametrize(
    "case",
    [
        (wrapper, words)
        for wrapper in (accounts.wrapper_script({"xwvm00": 602}), "#!/bin/sh\n", None)
        for words in (["--check"], ["--check-running"], [])
    ],
)
def test_slots_nobody_can_tell_are_never_taken_for_none(
    fake: FakeMachine,
    monkeypatch: pytest.MonkeyPatch,
    runner_home: Path,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str | None, list[str]],
) -> None:
    """A wrapper is installed, but names none of the slots of the settings, or is an older one without a table, or is
    gone while the boundary is there: a lookup that fails would look like a slot less, so an installation no person
    started changes nothing."""
    wrapper, words = case
    monkeypatch.setenv("AGENT_RUNNER_HOME", str(runner_home))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    fake.mounted = True
    fake.uids["wvm00"] = 602
    if wrapper is None:
        fake.files[firewall.ANCHOR_PATH] = (firewall.render([], None, 500), 0o644)
    else:
        fake.files[accounts.WRAPPER_PATH] = (wrapper, 0o755)
    before = dict(fake.files)
    assert workvm_cli.main(["--runner-account", "runner", *words]) == 1
    assert capsys.readouterr().err == "runner.error code=workvm_slots_busy name=unknown\n"
    assert fake.files == before


@pytest.mark.parametrize(
    "case",
    [
        (silent, words)
        for silent in ("a slot that would go", "a slot that stays", "a slot retired before")
        for words in (["--check"], ["--check-running"], [])
    ],
)
def test_a_lookup_without_an_answer_is_no_missing_account(
    fake: FakeMachine,
    monkeypatch: pytest.MonkeyPatch,
    runner_home: Path,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str, list[str]],
) -> None:
    """The settings allow two slots, three are there: what the wrapper names and the anchor blocks must all answer."""
    silent, words = case
    monkeypatch.setenv("AGENT_RUNNER_HOME", str(runner_home))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    fake.mounted = True
    there = {"wvm00": 602, "wvm01": 603, "wvm02": 604}
    fake.uids.update(there)
    before_that = silent == "a slot retired before"
    named = {name: uid for name, uid in there.items() if not (before_that and uid == 604)}
    fake.files[accounts.WRAPPER_PATH] = (accounts.wrapper_script(named), 0o755)
    fake.files[firewall.ANCHOR_PATH] = (firewall.render([], None, 500, [604] if before_that else []), 0o644)
    for account in there:
        fake.answers[_pgrep(account)] = (0, f"\n{unquota.EXIT_MARK}1\n")
    fake.answers[(workvm_cli.ID, "-u", "wvm01" if silent == "a slot that stays" else "wvm02")] = (1, "")
    before = dict(fake.files)
    assert workvm_cli.main(["--runner-account", "runner", *words]) == 1
    assert capsys.readouterr().err == "runner.error code=workvm_slots_busy name=unknown\n"
    assert fake.files == before
    changing = (firewall.PKILL, firewall.PFCTL, firewall.LAUNCHCTL, "/bin/mkdir")
    assert not any(call[0] in changing and call not in firewall.READ_COMMANDS for call in fake.calls)


@pytest.mark.parametrize("table", [True, False], ids=["a wrapper with a table", "no wrapper"])
def test_an_account_that_answered_once_is_never_made_anew(
    fake: FakeMachine, monkeypatch: pytest.MonkeyPatch, runner_home: Path, table: bool
) -> None:
    """The lookup fails after the installation proved the account: it keeps the UID its VM runs with."""
    monkeypatch.setenv("AGENT_RUNNER_HOME", str(runner_home))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    fake.mounted = True
    there = {"wvm00": 602, "wvm01": 603}
    fake.uids.update(there)
    if table:
        fake.files[accounts.WRAPPER_PATH] = (accounts.wrapper_script(there), 0o755)
    look, asked = workvm_cli._uid, []

    def once(run: firewall.Run, account: str) -> int | None:
        asked.append(account)
        return None if account == "wvm01" and asked.count(account) > 1 else look(run, account)

    monkeypatch.setattr(workvm_cli, "_uid", once)
    assert workvm_cli.main(["--runner-account", "runner"]) == 0
    assert accounts.wrapper_accounts(fake.files[accounts.WRAPPER_PATH][0]) == there
    created = [call[3] for call in fake.calls if call[:3] == (accounts.DSCL, ".", "-create")]
    assert not any(record.startswith(DS_USERS) for record in created)


def test_uninstall_removes_the_retired_accounts_too(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    fake.uids.update({"wvm00": 602, "wvm01": 603, "wvm05": 607})
    _, out, _ = cli("uninstall", "--keep-volume")
    assert "runner.workvm.uninstall step=accounts count=3 removed=3" in out.splitlines()
    assert (firewall.PKILL, "-KILL", "-u", "wvm05") in fake.calls
    assert "wvm05" not in fake.uids


def test_check_and_status_name_a_watcher_that_does_not_run(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    """HOT-57: the anchor loaded once looks right, but no watcher runs (no fresh state): `firewall check` and `status`
    say so first instead of `ok=yes`."""
    fake.uids.update({"wvm00": 602, "wvm01": 603})
    fake.watcher = False
    code, out, _ = cli("firewall", "check", euid=501)
    assert code == 1
    assert out.splitlines() == [
        "runner.workvm.firewall ok=no internet=no egress=utun3",
        "runner.workvm.firewall.problem code=watcher_down",
    ]
    _, out, _ = cli("status", euid=501)
    assert "runner.workvm.firewall.problem code=watcher_down" in out.splitlines()


def test_render(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.uids.update({"wvm00": 602, "wvm01": 603})
    slots = [firewall.Slot(0, "wvm00", 602, 47200), firewall.Slot(1, "wvm01", 603, 47201)]
    code, out, err = cli("firewall", "render", euid=501)
    assert (code, out, err) == (0, firewall.render(slots, None, 500), "")
    code, out, _ = cli("firewall", "render", "--egress", "utun4", "--bandwidth-mbit", "50", "--json", euid=501)
    assert code == 0
    assert json.loads(out)["facts"] == [
        {"fact": "runner.workvm.firewall.anchor", "text": firewall.render(slots, "utun4", 50)}
    ]


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        (("firewall", "render"), "runner.error code=workvm_account_missing name=wvm00"),
        (("firewall", "check"), "runner.error code=workvm_account_missing name=wvm00"),
    ],
)
def test_render_and_check_need_the_accounts(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]], argv: tuple[str, ...], error: str
) -> None:
    assert cli(*argv) == (1, "", error + "\n")


@pytest.mark.parametrize("command", ["render", "check"])
def test_render_and_check_refuse_self_mode(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]], command: str
) -> None:
    code, _, err = cli("firewall", command, AGENT_RUNNER_WORKVM_SLOTS_SELF="1", AGENT_RUNNER_TEST_MODE="1")
    assert (code, err) == (1, "runner.error code=workvm_slots_self name=WORKVM_SLOTS_SELF\n")


def test_render_refuses_a_bad_egress(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.uids.update({"wvm00": 602, "wvm01": 603})
    code, _, err = cli("firewall", "render", "--egress", "en0")
    assert (code, err) == (1, "runner.error code=workvm_firewall_invalid name=egress_interface\n")


def test_check_ok_through_sudo(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.uids.update({"wvm00": 602, "wvm01": 603})
    code, out, err = cli("firewall", "check", euid=501)
    assert (code, out, err) == (0, "runner.workvm.firewall ok=yes internet=yes egress=utun3\n", "")
    assert (*SUDO, *firewall.READ_COMMANDS[0]) in fake.calls
    assert (workvm_cli.ID, "-u", "wvm00") in fake.calls


def test_check_as_root_with_problems(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.uids.update({"wvm00": 602, "wvm01": 603})
    fake.answers[firewall.READ_COMMANDS[0]] = (0, "Status: Disabled\n")
    fake.answers[firewall.READ_COMMANDS[3]] = (0, "lo0 (skip)\n")
    code, out, _ = cli("firewall", "check")
    assert code == 1
    assert out.splitlines() == [
        "runner.workvm.firewall ok=no internet=no egress=utun3",
        "runner.workvm.firewall.problem code=pf_disabled",
        "runner.workvm.firewall.problem code=skip_lo0",
    ]
    assert not any(call[:2] == SUDO for call in fake.calls)


def test_check_names_the_missing_table_ranges(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.uids.update({"wvm00": 602, "wvm01": 603})
    fake.answers[firewall.READ_COMMANDS[4]] = (0, f"   {firewall.BLOCKED_V4[1]}\n")
    code, out, _ = cli("firewall", "check")
    assert code == 1
    lines = out.splitlines()
    assert lines[:2] == [
        "runner.workvm.firewall ok=no internet=no egress=utun3",
        "runner.workvm.firewall.problem code=table_stale",
    ]
    first, private, cgnat = firewall.BLOCKED_V4[:3]
    assert lines[2].startswith(f"runner.workvm.firewall.table_missing entries={first},{cgnat},")
    assert f"{private}," not in lines[2]


def test_check_names_what_deviates_in_the_anchor(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.uids.update({"wvm00": 602, "wvm01": 603})
    fake.answers[firewall.READ_COMMANDS[1]] = (0, "pass out quick all user = 602\n")
    code, out, _ = cli("firewall", "check")
    assert code == 1
    lines = out.splitlines()
    assert lines[1] == "runner.workvm.firewall.problem code=anchor_mismatch"
    assert lines[2].startswith("runner.workvm.firewall.anchor_mismatch missing=")
    assert lines[2].endswith(" additional=1*pass-out-quick-slot")


def test_status_with_boundary(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.uids.update({"wvm00": 602, "wvm01": 603})
    fake.egress = None
    fake.mounted = True
    code, out, _ = cli("status", euid=501)
    assert code == 0
    assert out.splitlines() == [
        "runner.workvm.status slots=2 self=no accounts=2 missing=0",
        "runner.workvm.volume name=AgentWorkVM mountpoint=/var/agent-workvm ok=yes",
        "runner.workvm.firewall ok=yes internet=no egress=-",
    ]


VOLUME_LINE = "runner.workvm.volume name=AgentWorkVM mountpoint="


@pytest.mark.parametrize(
    ("where", "answer", "lines"),
    [
        ("/Volumes/AgentWorkVM", None, [VOLUME_LINE + "/Volumes/AgentWorkVM ok=no"]),
        ("", None, [VOLUME_LINE + "- ok=no"]),
        ("/private/var/agent-workvm", None, [VOLUME_LINE + "/private/var/agent-workvm ok=yes"]),
        (None, (1, ""), [VOLUME_LINE + "- ok=no", "runner.workvm.volume.problem code=diskutil"]),
    ],
)
def test_status_shows_where_the_volume_hangs(
    fake: FakeMachine,
    cli: Callable[..., tuple[int, str, str]],
    where: str | None,
    answer: tuple[int, str] | None,
    lines: list[str],
) -> None:
    """HOT-25: after a restart without the fstab entry the volume hangs under /Volumes."""
    fake.uids.update({"wvm00": 602, "wvm01": 603})
    fake.volume_at = where
    if answer is not None:
        fake.answers[(accounts.DISKUTIL, "list", "-plist")] = answer
    code, out, _ = cli("status", euid=501)
    assert code == 0
    assert out.splitlines()[1 : 1 + len(lines)] == lines


def test_status_with_missing_accounts(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.uids["wvm00"] = 602
    code, out, _ = cli("status", euid=501)
    assert code == 0
    assert out.splitlines() == [
        "runner.workvm.status slots=2 self=no accounts=1 missing=1",
        "runner.workvm.volume name=AgentWorkVM mountpoint=- ok=no",
        "runner.workvm.firewall ok=no internet=no egress=-",
        "runner.workvm.firewall.problem code=accounts_missing",
    ]
    assert not any(call[:2] == SUDO for call in fake.calls)


def test_status_self_mode(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    code, out, _ = cli("status", AGENT_RUNNER_WORKVM_SLOTS_SELF="1", AGENT_RUNNER_TEST_MODE="1")
    assert (code, out) == (0, "runner.workvm.status slots=2 self=yes accounts=0 missing=0\n")
    assert fake.calls == []


def test_real_machine(tmp_path: Path) -> None:
    machine = workvm_cli.default_machine()
    done = machine.run([sys.executable, "-c", "print('ok')"], 30.0)
    assert (done.returncode, done.stdout) == (0, "ok\n")
    missing = machine.run([str(tmp_path / "missing")], 30.0)
    assert (missing.returncode, missing.stdout) == (1, "")
    echoed = machine.run_input([sys.executable, "-c", "import sys; print(sys.stdin.read())"], "in", 30.0)
    assert echoed.stdout == "in\n"
    assert machine.is_mount("/")
    assert machine.exists("/")
    gone = tmp_path / "gone"
    gone.write_text("x")
    machine.remove_file(str(gone))
    machine.remove_file(str(gone))
    assert not gone.exists()
    target = tmp_path / "new" / "file"
    write = workvm_cli.file_writer(os.getuid(), os.getgid())
    write(str(target), "text\n", 0o640)
    assert (machine.read_file(str(target)), target.stat().st_mode & 0o777) == ("text\n", 0o640)
    with pytest.raises(TypeError):
        write(str(target), None, 0o644)  # type: ignore[arg-type]
    assert sorted(p.name for p in target.parent.iterdir()) == ["file"]
    assert target.read_text(encoding="utf-8") == "text\n"


def test_install_prepares_the_images_directory_of_the_service(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    from agent_runner.workvm import service  # noqa: PLC0415 - only for the path constant

    images = str(service.IMAGES_DIR)
    assert images == f"{accounts.HOME_ROOT}/images"
    assert cli(*INSTALL)[0] == 0
    assert [call for call in fake.calls if images in call] == [
        ("/bin/mkdir", "-p", images),
        ("/usr/sbin/chown", "runner", images),
        ("/bin/chmod", "0755", images),
    ]
    fake.answers[("/usr/sbin/chown", "runner", images)] = (1, "")
    code, _, err = cli(*INSTALL)
    assert (code, err) == (1, "runner.error code=workvm_install_failed name=chown\n")


# -- install --plan and the hook (KOR-29 operations finding 1) --------------------------------------------------


def test_install_refuses_a_device_without_the_hook(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.main = 'anchor "com.cloudflare.warp_svc" all\n'
    code, out, err = cli(*INSTALL)
    assert (code, out, err) == (1, "", "runner.error code=workvm_firewall_unhooked name=not_hooked\n")
    assert fake.files == {}
    assert not any(call[0] in (accounts.DSCL, accounts.DISKUTIL) and call[2] != "-list" for call in fake.calls)


def test_install_plan_changes_nothing(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    fake.uids["wvm00"] = 700
    code, out, err = cli(*INSTALL, "--plan")
    assert (code, err) == (0, "")
    lines = out.splitlines()
    assert lines[:7] == [
        "runner.workvm.plan step=volume action=create path=/var/agent-workvm quota=none",
        "runner.workvm.plan step=images path=/var/agent-workvm/images",
        "runner.workvm.plan step=group action=create name=workvm",
        "runner.workvm.plan step=accounts count=2 create=1",
        f"runner.workvm.plan step=wrapper path={accounts.WRAPPER_PATH}",
        f"runner.workvm.plan step=sudoers path={accounts.SUDOERS_PATH}",
        "runner.workvm.plan.firewall action=write path=/etc/pf.anchors/agent.workvm mode=0644 sha256="
        + lines[6].rsplit("=", 1)[1],
    ]
    assert (
        "runner.workvm.plan.firewall action=run"
        f' argv="/sbin/pfctl -a {firewall.ANCHOR} -f /etc/pf.anchors/agent.workvm" may_fail=no' in lines
    )
    assert f"runner.workvm.plan.firewall action=reload path={firewall.DAEMON_PATH}" in lines
    assert lines[-1] == f"runner.workvm.plan main_ruleset=untouched pf_conf=untouched anchor={firewall.ANCHOR} hook=ok"
    assert fake.files == {}
    reads = (workvm_cli.ID, accounts.DSCL)
    assert [call for call in fake.calls if call[0] not in reads] == [
        (firewall.PFCTL, "-sr"),
        (accounts.DISKUTIL, "list", "-plist"),
    ]
    assert all(call[2] in ("-list", "-read") for call in fake.calls if call[0] == accounts.DSCL)


def test_install_plan_with_present_parts_and_without_hook(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    fake.mounted = True
    fake.gid = 650
    fake.main = ""
    code, out, _ = cli(*INSTALL, "--plan")
    assert code == 1
    lines = out.splitlines()
    assert lines[0] == "runner.workvm.plan step=volume action=present path=/var/agent-workvm quota=none"
    assert lines[2] == "runner.workvm.plan step=group action=present name=workvm"
    assert lines[-2:] == [
        f"runner.workvm.plan main_ruleset=untouched pf_conf=untouched anchor={firewall.ANCHOR} hook=missing",
        "runner.workvm.plan.problem code=not_hooked",
    ]
    assert fake.files == {}


# -- uninstall ---------------------------------------------------------------------------------------------------


def installed(fake: FakeMachine) -> None:
    fake.mounted = True
    fake.dirs.add(accounts.HOME_ROOT)
    fake.gid = 650
    fake.uids.update({"wvm00": 700, "wvm01": 701})
    for path in (
        firewall.DAEMON_PATH,
        firewall.WATCH_PATH,
        firewall.ANCHOR_PATH,
        accounts.WRAPPER_PATH,
        accounts.SUDOERS_PATH,
    ):
        fake.files[path] = ("x", 0o644)


def test_uninstall_removes_everything_and_checks(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    installed(fake)
    fake.files[firewall.PF_CONF] = ('anchor "agent.workvm"\n' + fake.pf_conf, 0o644)
    code, out, err = cli("uninstall")
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        f"runner.workvm.uninstall step=firewall steps=10 anchor={firewall.ANCHOR}",
        "runner.workvm.uninstall step=accounts count=2 removed=2",
        "runner.workvm.uninstall step=group action=removed name=workvm",
        f"runner.workvm.uninstall step=files wrapper={accounts.WRAPPER_PATH} sudoers={accounts.SUDOERS_PATH}",
        "runner.workvm.uninstall step=volume action=removed path=/var/agent-workvm",
        "runner.workvm.uninstall result=ok",
    ]
    assert fake.files == {firewall.PF_CONF: (fake.pf_conf, 0o644)}
    kills = [i for i, call in enumerate(fake.calls) if call == (firewall.PKILL, "-KILL", "-u", "wvm00")]
    flush = fake.calls.index((firewall.PFCTL, "-a", firewall.ANCHOR, "-F", "all"))
    bootout = fake.calls.index((firewall.LAUNCHCTL, "bootout", "system/swiss.dfx.agent-runner.pf"))
    deletes = fake.calls.index((accounts.DSCL, ".", "-delete", f"{DS_USERS}/wvm00"))
    # the slots stop while the filter still holds, and again after it is gone, before their accounts go
    assert len(kills) == 2
    assert kills[0] < bootout < flush < kills[1] < deletes
    assert (firewall.PKILL, "-KILL", "-u", "wvm01") in fake.calls
    assert (accounts.DISKUTIL, "apfs", "deleteVolume", accounts.HOME_ROOT) in fake.calls
    assert (firewall.PFCTL, "-f", firewall.PF_CONF) not in fake.calls


def test_uninstall_keeps_the_volume_and_twice_is_harmless(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    installed(fake)
    assert cli("uninstall", "--keep-volume")[0] == 0
    assert fake.mounted
    code, out, _ = cli("uninstall")
    assert code == 0
    assert "runner.workvm.uninstall step=accounts count=2 removed=0" in out.splitlines()
    assert "runner.workvm.uninstall step=group action=absent name=workvm" in out.splitlines()
    assert "runner.workvm.uninstall step=volume action=removed path=/var/agent-workvm" in out.splitlines()
    code, out, _ = cli("uninstall")
    assert "runner.workvm.uninstall step=volume action=absent path=/var/agent-workvm" in out.splitlines()


def test_uninstall_reports_what_is_left(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    installed(fake)
    fake.answers[(firewall.PFCTL, "-a", firewall.ANCHOR, "-sr")] = (0, "block return out quick all user = 700\n")
    fake.answers[(accounts.DSCL, ".", "-delete", f"{DS_USERS}/wvm01")] = (0, "")
    real_effect = fake.effect

    def stubborn(key: tuple[str, ...]) -> None:
        if key[:3] != (accounts.DSCL, ".", "-delete"):
            real_effect(key)

    fake.effect = stubborn  # type: ignore[method-assign]
    fake.pf_conf = 'anchor "agent.workvm"\n'
    original_remove = fake.remove_file

    kept = (accounts.SUDOERS_PATH, firewall.ANCHOR_UP_PATH, firewall.ANCHOR_SAMPLE_PATH, firewall.STATE_PATH)
    for path in kept[1:]:
        fake.files[path] = ("x", 0o644)

    def keep_sudoers(path: str) -> None:
        if path not in kept:
            original_remove(path)

    fake.remove_file = keep_sudoers  # type: ignore[method-assign]
    original_write = fake.write_file

    def keep_pf_conf(path: str, content: str, mode: int) -> None:
        if path != firewall.PF_CONF:
            original_write(path, content, mode)

    fake.write_file = keep_pf_conf  # type: ignore[method-assign]
    code, out, _ = cli("uninstall", "--keep-volume")
    assert code == 1
    assert [line for line in out.splitlines() if ".problem" in line] == [
        "runner.workvm.uninstall.problem code=anchor_rules",
        f"runner.workvm.uninstall.problem code=file:{firewall.ANCHOR_UP_PATH}",
        f"runner.workvm.uninstall.problem code=file:{firewall.ANCHOR_SAMPLE_PATH}",
        f"runner.workvm.uninstall.problem code=file:{firewall.STATE_PATH}",
        f"runner.workvm.uninstall.problem code=file:{accounts.SUDOERS_PATH}",
        "runner.workvm.uninstall.problem code=account:wvm00",
        "runner.workvm.uninstall.problem code=account:wvm01",
        "runner.workvm.uninstall.problem code=group:workvm",
        "runner.workvm.uninstall.problem code=pf_conf",
    ]
    assert out.splitlines()[-1] == "runner.workvm.uninstall result=incomplete"


def test_uninstall_reports_a_volume_still_mounted(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    installed(fake)
    fake.answers[(accounts.DISKUTIL, "apfs", "deleteVolume", accounts.HOME_ROOT)] = (0, "")  # answers, never unmounts
    code, out, _ = cli("uninstall")
    assert code == 1
    assert out.splitlines()[-2:] == [
        "runner.workvm.uninstall.problem code=volume",
        "runner.workvm.uninstall result=incomplete",
    ]


def test_plan_facts_of_every_step_kind() -> None:
    assert workvm_cli._step_fact(firewall.InstallStep("remove", "/x")) == {"action": "remove", "path": "/x"}
    assert workvm_cli._step_fact(firewall.InstallStep("run", argv=("/a", "b"), may_fail=True)) == {
        "action": "run",
        "argv": "/a b",
        "may_fail": True,
    }


@pytest.mark.parametrize(
    ("env", "euid", "error"),
    [
        ({}, 501, "runner.error code=workvm_root_required"),
        (
            {"AGENT_RUNNER_WORKVM_SLOTS_SELF": "1", "AGENT_RUNNER_TEST_MODE": "1"},
            0,
            "runner.error code=workvm_slots_self name=WORKVM_SLOTS_SELF",
        ),
    ],
)
def test_uninstall_refusals(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]], env: dict[str, str], euid: int, error: str
) -> None:
    assert cli("uninstall", euid=euid, **env) == (1, "", error + "\n")
    assert fake.calls == []


def test_uninstall_failing_delete(fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]) -> None:
    installed(fake)
    fake.answers[(accounts.DSCL, ".", "-delete", f"{DS_USERS}/wvm00")] = (1, "")
    code, _, err = cli("uninstall")
    assert (code, err) == (1, "runner.error code=workvm_install_failed name=dscl\n")


# -- workvm image build|list (spec 11 section 4) ---------------------------------------------------------------


@pytest.fixture
def image_cli(
    make_host: Callable[..., Any],
    runner_dsn: str,
    runner_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., tuple[int, str, str]]:
    """`workvm image ...` with a fake `limactl`, the images directory below `tmp_path` and a real store."""
    from agent_runner.store.cluster import ClusterTools  # noqa: PLC0415
    from agent_runner.workvm import service  # noqa: PLC0415

    from .test_image import FakeLimactl, make_images  # noqa: PLC0415

    (tmp_path / "lima").mkdir()
    (tmp_path / "exports").mkdir()
    fake = FakeLimactl(tmp_path / "lima")
    template = make_images(tmp_path / "tree")
    monkeypatch.setattr(workvm_cli, "image_lima", lambda config, env: Lima(fake.run, prefix=config.vm_prefix))
    monkeypatch.setattr(service, "IMAGES_DIR", tmp_path / "exports")
    exists = {"value": True}

    def call(*argv: str, **env: str) -> tuple[int, str, str]:
        tools = ClusterTools(
            ensure=lambda path: "postgresql://unused",
            stop=lambda path: None,
            create_database=lambda admin, name: runner_dsn,
            exists=lambda path: exists["value"],
        )
        values = {
            "AGENT_RUNNER_HOME": str(runner_home),
            "AGENT_RUNNER_VM_PREFIX": "wp-c-",
            "AGENT_RUNNER_WORKVM_TEMPLATE": str(template),
            **env,
        }
        captured = make_host(values, cluster=tools)
        code = run_cli(["workvm", "image", *argv], captured.host)
        return code, captured.stdout.getvalue(), captured.stderr.getvalue()

    call.fake = fake  # type: ignore[attr-defined]
    call.exists = exists  # type: ignore[attr-defined]
    call.exports = tmp_path / "exports"  # type: ignore[attr-defined]
    return call


def test_image_build_then_list(image_cli: Any) -> None:
    code, out, err = image_cli("build", "--name", "v1")
    assert (code, err) == (0, "")
    lines = out.splitlines()
    assert lines[0].startswith("runner.workvm.image step=create name=wp-c-wimg-build-")
    assert [line.split()[1] for line in lines[:-1]] == [
        f"step={step}"
        for step in (
            "create", "start", "bundle", "provision", "reboot", "smoke", "seal", "stop", "rename", "export", "register"
        )
    ]  # fmt: skip
    assert re.fullmatch(r"runner\.workvm\.image name=wp-c-wimg-v1 state=ready seconds=\d+\.\d{3}", lines[-1])
    exported = image_cli.exports / "wp-c-wimg-v1.img"
    assert exported.stat().st_mode & 0o777 == 0o644
    code, out, err = image_cli("list")
    assert (code, err) == (0, "")
    source, first, count = out.splitlines()
    # HOT-60: a `--name` build carries no source tag, so it is not the image of the runner's sources
    assert re.fullmatch(
        r"runner\.workvm\.image\.source tag=[0-9a-f]{12} ready=wp-c-wimg-v1 state=outdated enabled=(yes|no)", source
    )
    assert re.fullmatch(
        r"runner\.workvm\.image name=wp-c-wimg-v1 state=ready built_at=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", first
    )
    assert count == "runner.workvm.images count=1"


def test_a_work_image_build_holds_a_planned_restart_back(image_cli: Any, runner_home: Path) -> None:
    """2026-12-31: a planned restart of the daemon stopped the store under a build, which failed in its last step."""
    from agent_runner.vm import building  # noqa: PLC0415

    limactl = image_cli.fake.run
    seen: set[bool] = set()

    def run(*args: Any, **kwargs: Any) -> Any:
        seen.add(building.running(runner_home))
        return limactl(*args, **kwargs)

    image_cli.fake.run = run
    assert image_cli("build", "--name", "v1")[0] == 0
    assert seen == {True}
    assert building.running(runner_home) is False


def test_image_build_in_self_mode_exports_nothing(image_cli: Any) -> None:
    code, out, _ = image_cli("build", AGENT_RUNNER_WORKVM_SLOTS_SELF="1", AGENT_RUNNER_TEST_MODE="1")
    assert code == 0
    assert "step=export" not in out
    found = re.search(r"name=(wp-c-wimg-\d{8}-[0-9a-f]{12}) state=ready", out)  # HOT-60: the source tag
    assert found is not None
    assert list(image_cli.exports.iterdir()) == []
    listed = image_cli("list", AGENT_RUNNER_WORKVM_SLOTS_SELF="1", AGENT_RUNNER_TEST_MODE="1")[1].splitlines()[0]
    name = found.group(1)
    assert listed.startswith(f"runner.workvm.image.source tag={name[-12:]} ready={name} state=current")


def test_image_build_failure_is_logged(image_cli: Any, runner_home: Path) -> None:
    image_cli.fake.fail["provision"] = (1, "apt-get failed\n")
    code, out, err = image_cli("build")
    assert (code, err) == (1, "runner.error code=lima_failed name=shell\n")
    assert out.splitlines()[-1].startswith("runner.workvm.image.failed step=provision name=wp-c-wimg-build-")
    log = runner_home / "log" / "image.log"
    assert "apt-get failed" in log.read_text(encoding="utf-8")
    assert log.stat().st_mode & 0o777 == 0o600
    assert image_cli.fake.instances == {}
    assert image_cli("list")[1].splitlines()[-1] == "runner.workvm.images count=0"


def test_image_list_without_store(image_cli: Any) -> None:
    image_cli.exists["value"] = False
    code, out, err = image_cli("list")
    assert (code, err) == (0, "")
    source, count = out.splitlines()
    pattern = r"runner\.workvm\.image\.source tag=[0-9a-f]{12} ready=- state=missing enabled=(yes|no)"
    assert re.fullmatch(pattern, source)
    assert count == "runner.workvm.images count=0"


def test_image_lima_is_the_runner_lima() -> None:
    from agent_runner.vm import cli as vm_cli  # noqa: PLC0415

    config: Any = SimpleNamespace(vm_prefix="t")
    made, own = workvm_cli.image_lima(config, {}), vm_cli.make_lima(config, {})
    assert (type(made), made.prefix) == (type(own), "t")


def test_uninstall_removes_the_empty_mount_point_and_reports_one_that_stays(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    installed(fake)
    assert cli("uninstall")[0] == 0
    assert accounts.HOME_ROOT not in fake.dirs
    installed(fake)
    fake.full_dirs.add(accounts.HOME_ROOT)  # something was left inside: it stays and is reported
    code, out, _ = cli("uninstall")
    assert code == 1
    assert f"runner.workvm.uninstall.problem code=dir:{accounts.HOME_ROOT}" in out.splitlines()
    assert out.splitlines()[-1] == "runner.workvm.uninstall result=incomplete"
    fake.full_dirs.clear()
    fake.dirs.add(accounts.HOME_ROOT)
    assert cli("uninstall", "--keep-volume")[0] == 0  # a kept volume keeps its mount point
    assert accounts.HOME_ROOT in fake.dirs


def test_remove_empty_dir_removes_only_an_empty_directory(tmp_path: Path) -> None:
    empty, full = tmp_path / "empty", tmp_path / "full"
    empty.mkdir()
    full.mkdir()
    (full / "x").write_text("x")
    workvm_cli.remove_empty_dir(str(empty))
    workvm_cli.remove_empty_dir(str(full))
    workvm_cli.remove_empty_dir(str(tmp_path / "missing"))
    assert (empty.exists(), full.exists()) == (False, True)


# --- the volume after a restart (HOT-25) ---------------------------------------------------------------------------


def test_install_on_a_device_whose_volume_hangs_elsewhere_remounts_it(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    """After a restart without the fstab entry: the existing volume is mounted back (never a second one added), the
    entry replaces an outdated line for the mount point, other lines stay."""
    fake.volume_at = "/Volumes/AgentWorkVM"
    fake.fstab = "# keep\nUUID=OLD /var/agent-workvm apfs rw\nLABEL=Other /other apfs rw"
    plan_code, plan, _ = cli(*INSTALL, "--plan")
    assert plan.splitlines()[0] == "runner.workvm.plan step=volume action=remount path=/var/agent-workvm quota=none"
    code, out, err = cli(*INSTALL)
    assert (plan_code, code, err) == (0, 0, "")
    assert out.splitlines()[0] == (
        "runner.workvm.install step=volume action=present path=/var/agent-workvm fstab=added mount=remounted"
    )
    assert not any(call[:3] == (accounts.DISKUTIL, "apfs", "addVolume") for call in fake.calls)
    moves = [call for call in fake.calls if call[:2] in ((accounts.DISKUTIL, "unmount"), (accounts.DISKUTIL, "mount"))]
    assert moves == [
        (accounts.DISKUTIL, "unmount", "disk3s7"),
        (accounts.DISKUTIL, "mount", "-mountPoint", "/var/agent-workvm", "disk3s7"),
    ]
    assert ("/bin/mkdir", "-p", "/var/agent-workvm") in fake.calls
    assert fake.files[volume.FSTAB] == ("# keep\nLABEL=Other /other apfs rw\n" + FSTAB_ENTRY, 0o644)
    # the second run changes nothing
    fake.calls.clear()
    code, out, _ = cli(*INSTALL)
    assert out.splitlines()[0].endswith("action=present path=/var/agent-workvm fstab=present mount=ok")
    assert not any(call[:2] == (accounts.DISKUTIL, "mount") for call in fake.calls)


def test_install_mounts_an_unmounted_volume_and_stops_when_it_cannot(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    fake.volume_at = ""
    mount = (accounts.DISKUTIL, "mount", "-mountPoint", "/var/agent-workvm", "disk3s7")
    fake.answers[mount] = (1, "")
    code, _, err = cli(*INSTALL)
    assert (code, err) == (1, "runner.error code=workvm_volume name=mount\n")
    assert not any(call[:2] == (accounts.DISKUTIL, "unmount") for call in fake.calls)  # it hung nowhere


def test_an_older_call_with_a_quota_still_installs_without_one(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    """`--quota-gib` of a release before #1855 is accepted so its call still runs, and ignored: no volume gets a
    quota any more, and the installation says so."""
    code, out, err = cli(*INSTALL, "--quota-gib", "200")
    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "runner.workvm.install step=quota action=ignored quota_gib=200"
    assert not any("-quota" in call for call in fake.calls)


def test_install_stops_when_the_volume_does_not_appear(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    fake.answers[(accounts.DISKUTIL, "apfs", "addVolume", "disk3", "APFS", "AgentWorkVM",
                  "-mountpoint", "/var/agent-workvm")] = (0, "")  # fmt: skip
    code, _, err = cli(*INSTALL)
    assert (code, err) == (1, "runner.error code=workvm_volume name=missing\n")


def test_uninstall_removes_the_fstab_entry_and_reports_one_that_stays(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]]
) -> None:
    installed(fake)
    fake.fstab = "LABEL=Other /other apfs rw\n" + FSTAB_ENTRY
    code, out, _ = cli("uninstall")
    assert code == 0, out
    assert fake.files[volume.FSTAB] == ("LABEL=Other /other apfs rw\n", 0o644)
    # kept volume: the entry stays with it
    installed(fake)
    fake.files.pop(volume.FSTAB)
    fake.fstab = FSTAB_ENTRY
    assert cli("uninstall", "--keep-volume")[0] == 0
    assert volume.FSTAB not in fake.files
    # a write that does not take: reported
    installed(fake)

    def lost(path: str, content: str, mode: int) -> None:
        if path != volume.FSTAB:
            fake.files[path] = (content, mode)

    fake.write_file = lost  # type: ignore[method-assign]
    code, out, _ = cli("uninstall")
    assert code == 1
    assert "runner.workvm.uninstall.problem code=fstab" in out.splitlines()


def test_unquota_plans_runs_and_rolls_back_as_root(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`workvm unquota` (#1855): the plan by default (exit 1 when blocked), `--run` and `--rollback`, one fact each;
    the host it hands over reads a missing file as None and repairs the `fstab` entry of the serving volume only."""
    from agent_runner.workvm import unquota  # noqa: PLC0415 - only this test

    seen: list[Any] = []
    serving = unquota.Volume(accounts.VOLUME_NAME, "OLD", 100, 5)

    def plan(host: Any, names: Sequence[str]) -> Any:
        seen.append((host.read_file("/var/db/none"), list(names)))
        with pytest.raises(RunnerError) as caught:
            host.repair()
        seen.append(caught.value.name)
        return unquota.Plan("blocked", ("busy:agent-wvm00",), serving, 7, 9)

    monkeypatch.setattr(unquota, "plan", plan)
    moved = unquota.Plan("ready", (), serving, 7, 9, (".fseventsd", ".Spotlight-V100"))
    monkeypatch.setattr(unquota, "migrate", lambda host, names: (moved, "NEW"))
    monkeypatch.setattr(unquota, "rollback", lambda host, names: "OLD")
    code, out, _ = cli("unquota")
    assert code == 1
    assert "action=blocked" in out
    assert "allocated_bytes=7" in out
    assert "reasons=busy:agent-wvm00" in out
    assert "skipped=none" in out
    assert seen[1] == "fstab"
    code, out, _ = cli("unquota", "--run")
    assert code == 0
    assert "action=moved" in out
    assert "serving=NEW" in out
    assert "copied_bytes=7" in out
    assert "skipped=.fseventsd,.Spotlight-V100" in out
    code, out, _ = cli("unquota", "--rollback")
    assert code == 0
    assert "action=rolled_back" in out
    code, _, _ = cli("unquota", euid=501)
    assert code != 0


def test_unquota_reads_a_missing_file_as_none(fake: FakeMachine) -> None:
    machine = fake.machine()
    assert workvm_cli._read_or_none(machine, volume.FSTAB) is None
    fake.fstab = FSTAB_ENTRY
    assert workvm_cli._read_or_none(machine, volume.FSTAB) == FSTAB_ENTRY


def test_unquota_ready_plan_exits_0_and_a_volume_is_repaired(
    fake: FakeMachine, cli: Callable[..., tuple[int, str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_runner.workvm import unquota  # noqa: PLC0415 - only this test

    serving = unquota.Volume(accounts.VOLUME_NAME, "OLD", 0, 5)
    monkeypatch.setattr(unquota, "plan", lambda host, names: unquota.Plan("none", (), serving, 0, 9))
    code, out, _ = cli("unquota")
    assert code == 0
    assert "action=none" in out
    assert "reasons=" not in out
    installed(fake)
    found = workvm_cli._repaired(fake.machine())
    assert found.uuid == VOLUME_UUID
