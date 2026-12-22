"""`workvm unquota` (#1855, `agent_runner.workvm.unquota`): the homes move from a volume with an APFS quota to one
without - against a fake host that answers like diskutil, du and pgrep, copies like `copy`, can fail at any step and
never deletes anything; the destructive steps run only here, in the simulation. `scan`, `copy` and `manifest` run on a
real file system below `tmp_path`, with a double of copyfile(3) (`Posix`); the calls of libSystem (`Darwin`) run
against a fake library. The real copy path on APFS is `scripts/probes/probe_unquota_copy.py`.

The review of 028c032: the source is identified by UUID at its canonical mount point (never a name alone, never an
empty directory after a reboot), pgrep errors are no idle, the copy is checked entry by entry, a failure at any step of
the swap (also of the `fstab` repair) restores the source, and a rollback works from every step in between. The first
plan on a device (dfx256, 2026-12-21): macOS's per-user services stay on every idle slot account, so `pgrep -u` made
every slot `busy`; the busy test now counts a VM, Lima or any unknown process of a slot and any process with a file
open below the homes, and a probe that failed - also one the runner could not start - is never idle. Review 1
of #1855: the space is planned by allocated bytes. The production rollout of #1855: `ditto` wrote every hole of a
sparse VM disk as zeros before anything could make it sparse again, so a disk larger than the container's free space
took the container down; the copy now writes only data ranges from the start, checks the space before each file and
stops at the first file that holds more blocks than its source - always before the swap."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import os
import plistlib
import shutil
import stat
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.workvm import accounts, unquota

GIB = 2**30
MIB = 2**20
D = accounts.DISKUTIL
DITTO = "/usr/bin/ditto"
"""The copy before this change: it must never run again."""
SLOTS = ["wvm00", "wvm01"]
SERVICES = [
    "301 distnoted",
    "302 cfprefsd",
    "303 lsd",
    "304 secd",
    *(f"{310 + i} mdworker_shared" for i in range(8)),
]
"""What `pgrep -l -u` found on every slot account of dfx256 after its VM stopped (2026-12-21)."""
TREE = {"wvm00/lima/vm/disk": ("file", 100, 0o600, 602, 601, "aa"), "wvm00": ("dir", 0o700, 602, 601)}
DISK = "wvm00/lima/vm/disk"
SPARSE = {DISK: 6 * GIB}
"""The allocated bytes of the disk: 6 GiB written of its 30 GiB."""
APPARENT = {DISK: 30 * GIB}
CONTROLLED = {accounts.HOME_ROOT, unquota.KEPT, unquota.STAGE}
"""The only mount points the migration names."""
STAT = os.lstat("/")
"""A stand-in `lstat` for the entries of the fake's scan."""


@dataclass
class Vol:
    name: str
    uuid: str
    quota: int
    mount: str | None
    bytes_: int = 0
    tree: dict[str, tuple[object, ...]] = field(default_factory=dict)
    blocks: dict[str, int] = field(default_factory=dict)
    apparent: dict[str, int] = field(default_factory=dict)


@dataclass
class Fake:
    """diskutil, du and pgrep on one container and the copy of `copy`; a mount point without a volume is an empty
    directory. `ditto` writes every hole as zeros, as it did on macOS 27.3, and fails once the container is full."""

    free: int
    volumes: list[Vol] = field(default_factory=list)
    running: set[str] = field(default_factory=set)
    """Slot accounts that run a VM (Lima beside the per-user services)."""
    services: set[str] = field(default_factory=lambda: set(SLOTS))
    """Slot accounts whose user domain still holds macOS's per-user services (dfx256, 2026-12-21: every slot)."""
    processes: dict[str, str] = field(default_factory=dict)
    """The output of `pgrep -l -u <slot>` for a slot, instead of the simulation."""
    pgrep_code: int | None = None
    """An answer of pgrep other than 0 or 1 (an error)."""
    lsof: tuple[int, str, str] = (1, "", "")
    """Exit code, stdout and stderr of lsof: by default no open file below the homes."""
    lsof_at: dict[str, tuple[int, str, str]] = field(default_factory=dict)
    """The answer of lsof for one mount point, instead of `lsof`."""
    lsof_mounts: list[str] = field(default_factory=list)
    """The mount points lsof was asked about, in order."""
    unrunnable: set[str] = field(default_factory=set)
    """Programs the runner could not start or that ran out of time (`run_command`: exit 1, no output)."""
    fail: set[tuple[str, ...]] = field(default_factory=set)
    """Command prefixes that fail (exit 1)."""
    copy_alters: bool = False
    copy_inflates: bool = False
    """The copy writes the disk's holes as zeros: it holds its whole 30 GiB."""
    copy_error: BaseException | None = None
    """What the copy raises after its first file (an `OSError` of the file system, a `RunnerError` of its checks)."""
    during_copy: list[Any] = field(default_factory=list)
    """Callables run while the copy runs (a VM that starts)."""
    reasons: tuple[str, ...] = ()
    """What `scan` of the homes finds that the copy cannot carry."""
    stage_entries: tuple[tuple[str, os.stat_result], ...] = ()
    """What `scan` of the new volume finds besides `SYSTEM_ENTRIES`."""
    stage_reasons: tuple[str, ...] = ()
    """What `scan` of the new volume finds that is no directory of root named in `SYSTEM_ENTRIES`."""
    used: int = 0
    peak: int = 0
    """The bytes the copy holds now and at most."""
    files: dict[str, str] = field(default_factory=dict)
    calls: list[tuple[str, ...]] = field(default_factory=list)
    repairs: int = 0
    repair_fails: bool = False
    replies: dict[tuple[str, ...], tuple[int, str]] = field(default_factory=dict)
    """Command prefixes answered with (exit code, stdout) instead of the simulation."""
    new_quota: int = 0
    """The quota a new volume gets (a diskutil that ignored the missing `-quota`)."""
    misplace: set[str] = field(default_factory=set)
    """Mount points a `mount -mountPoint` puts the volume elsewhere for."""
    rename_moves: bool = False
    """A rename moves the volume's mount to `/Volumes/<name>`."""

    def by_uuid(self, uuid: str) -> Vol:
        return next(v for v in self.volumes if v.uuid == uuid)

    def at(self, path: str) -> Vol | None:
        return next((v for v in self.volumes if v.mount == path), None)

    def probe(self, args: tuple[str, ...]) -> tuple[int, str, str]:
        """pgrep and lsof as `unquota._probe` runs them, before the shell appends the exit code."""
        if args[0] == unquota.PGREP:
            assert args[1:3] == ("-l", "-u")
            slot = args[3]
            if self.pgrep_code is not None:
                return self.pgrep_code, "", "pgrep: error"
            if slot in self.processes:
                out = self.processes[slot]
            else:
                lines = ["4242 limactl", "4243 com.apple.Virtualization.VirtualMachine"] if slot in self.running else []
                if slot in self.services or slot in self.running:
                    lines += SERVICES
                out = "".join(line + "\n" for line in lines)
            return (0 if out.strip() else 1), out, ""
        if args[0] == unquota.LSOF:
            assert args[-2] == "--"
            assert args[-1] in {v.mount for v in self.volumes}  # a mount point diskutil names
            self.lsof_mounts.append(args[-1])
            return self.lsof_at.get(args[-1], self.lsof)
        raise AssertionError(args)

    def run(self, argv: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:  # noqa: PLR0911, PLR0912
        args = tuple(argv)
        self.calls.append(args)
        if any(args[: len(prefix)] == prefix for prefix in self.fail):
            return subprocess.CompletedProcess(list(argv), 1, "", "")
        for prefix, (code_, out_) in self.replies.items():
            if args[: len(prefix)] == prefix:
                return subprocess.CompletedProcess(list(argv), code_, out_, "")
        if args[:4] == (unquota.SH, "-c", unquota.PROBE_SCRIPT, "sh"):
            inner = args[4:]
            self.calls.append(inner)
            if inner[0] in self.unrunnable:
                return subprocess.CompletedProcess(list(argv), 1, "", "")
            code_, out_, err_ = self.probe(inner)
            return subprocess.CompletedProcess(list(argv), 0, f"{out_}\n{unquota.EXIT_MARK}{code_}\n", err_)
        out, code = "", 0
        if args[:3] == (D, "apfs", "list"):
            vols = [
                {"Name": v.name, "APFSVolumeUUID": v.uuid, "CapacityQuota": v.quota, "CapacityInUse": v.bytes_}
                for v in self.volumes
            ]
            out = plistlib.dumps(
                {"Containers": [{"ContainerReference": "disk3", "CapacityFree": self.free, "Volumes": vols}]}
            ).decode()
        elif args[:3] == (D, "info", "-plist"):
            v = self.by_uuid(args[3])
            data: dict[str, object] = {"VolumeName": v.name}
            if v.mount is not None:
                data["MountPoint"] = v.mount
            out = plistlib.dumps(data).decode()
        elif args[:3] == (D, "apfs", "addVolume"):
            assert "-quota" not in args
            self.volumes.append(Vol(args[5], f"NEW-{len(self.volumes)}", self.new_quota, args[-1]))
        elif args[:2] == (D, "unmount"):
            self.by_uuid(args[2]).mount = None
        elif args[:2] == (D, "rename"):
            renamed = self.by_uuid(args[2])
            if renamed.mount is None:  # macOS 27.3: diskutil renames only a mounted volume
                return subprocess.CompletedProcess(list(argv), 1, "", "Volume must be mounted")
            renamed.name = args[3]
            if self.rename_moves:  # a rename that moved the mount
                renamed.mount = f"/Volumes/{args[3]}"
        elif args[:3] == (D, "mount", "-mountPoint"):
            assert args[3] in CONTROLLED, args  # never where macOS would choose
            assert self.at(args[3]) is None, "two volumes on one mount point"
            self.by_uuid(args[4]).mount = "/Volumes/elsewhere" if args[3] in self.misplace else args[3]
        elif args[0] == unquota.DU:
            found = self.at(args[-1])
            out = f"{0 if found is None else found.bytes_ // 1024}\t{args[-1]}\n"
        elif args[0] == DITTO:  # the dense copy of before: every hole as zeros
            source, target = self.at(args[1]), self.at(args[2])
            assert source is not None
            assert target is not None
            for name, size in source.apparent.items():
                if self.free < size:
                    return subprocess.CompletedProcess(list(argv), 1, "", "No space left on device")
                self.free -= size
                target.blocks[name] = size
            target.tree = dict(source.tree)
        elif args[0] in ("/bin/mkdir", "/usr/sbin/chown", "/bin/chmod"):
            pass
        else:  # a command the module must not run
            raise AssertionError(args)
        assert not any(word in args for word in ("deleteVolume", "eraseVolume", "rm"))
        return subprocess.CompletedProcess(list(argv), code, out, "")

    def scan(self, path: str) -> unquota.Scan:
        if path == unquota.STAGE:
            return unquota.Scan(self.stage_entries, (".fseventsd",), self.stage_reasons)
        found = self.at(path)
        assert found is not None
        return unquota.Scan(tuple((name, STAT) for name in found.tree), (".fseventsd",), self.reasons)

    def copy(self, source_path: str, target_path: str, entries: unquota.Entries) -> None:
        """`unquota.copy` as the migration sees it: file by file, each only while the container keeps its allocated
        bytes and the margin free, each holding its source's blocks."""
        assert (source_path, target_path) == (accounts.HOME_ROOT, unquota.STAGE)  # the source is only read
        assert {name for name, _ in entries} == set(TREE)
        source, target = self.at(source_path), self.at(target_path)
        assert source is not None
        assert target is not None
        for hook in self.during_copy:
            hook()
        for name, size in source.blocks.items():
            if self.free < size + unquota.MARGIN_BYTES:
                raise RunnerError("workvm_unquota", "space")
            written = source.apparent[name] if self.copy_inflates else size
            self.free -= written
            self.used += written
            self.peak = max(self.peak, self.used)
            target.blocks[name] = written
            if self.copy_error is not None:
                raise self.copy_error
        target.bytes_, target.tree = source.bytes_, dict(source.tree)
        if self.copy_alters:
            target.tree[DISK] = ("file", 100, 0o600, 602, 601, "bb")

    def manifest(self, path: str) -> dict[str, tuple[object, ...]]:
        found = self.at(path)
        return {} if found is None else dict(found.tree)

    def allocated(self, path: str) -> dict[str, int]:
        found = self.at(path)
        return {} if found is None else dict(found.blocks)

    def repair(self) -> None:
        self.repairs += 1
        if self.repair_fails:
            raise RunnerError("workvm_unquota", "fstab")

    def host(self) -> unquota.Host:
        def write(path: str, text: str, _mode: int) -> None:
            self.files[path] = text

        return unquota.Host(
            run=self.run,
            read_file=self.files.get,
            write_file=write,
            manifest=self.manifest,
            repair=self.repair,
            allocated=self.allocated,
            scan=self.scan,
            copy=self.copy,
        )


def device(free_gib: int = 500, held_gib: int = 80) -> Fake:
    return Fake(
        free=free_gib * GIB,
        volumes=[
            Vol(
                accounts.VOLUME_NAME,
                "OLD",
                100 * GIB,
                accounts.HOME_ROOT,
                held_gib * GIB,
                dict(TREE),
                dict(SPARSE),
                dict(APPARENT),
            )
        ],
    )


def serving(fake: Fake) -> Vol:
    found = fake.at(accounts.HOME_ROOT)
    assert found is not None
    return found


def untouched(fake: Fake) -> None:
    """Nothing was swapped: the source serves, unchanged, and no journal names a swap."""
    source = serving(fake)
    assert (source.uuid, source.name, source.tree, source.blocks) == ("OLD", accounts.VOLUME_NAME, TREE, SPARSE)
    assert not any(call[:2] == (D, "rename") for call in fake.calls)
    assert unquota.JOURNAL not in fake.files


def test_a_volume_without_a_quota_needs_nothing() -> None:
    fake = device()
    fake.volumes[0].quota = 0
    assert unquota.plan(fake.host(), SLOTS).action == "none"
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "none"


@pytest.mark.parametrize(
    ("setup", "name"),
    [
        (lambda f: setattr(f.volumes[0], "mount", None), "not_mounted"),  # after a reboot: an empty directory
        (lambda f: setattr(f.volumes[0], "mount", "/Volumes/AgentWorkVM"), "not_mounted"),
        (lambda f: f.volumes.append(Vol(accounts.VOLUME_NAME, "TWIN", 0, None)), "ambiguous"),
        (lambda f: setattr(f, "volumes", []), "missing"),
    ],
)
def test_the_source_is_one_volume_mounted_at_its_place_by_its_uuid(setup: object, name: str) -> None:
    fake = device()
    setup(fake)  # type: ignore[operator]
    with pytest.raises(RunnerError) as caught:
        unquota.plan(fake.host(), SLOTS)
    assert caught.value.name == name
    assert not any(call[:3] == (D, "apfs", "addVolume") for call in fake.calls)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"running": {"wvm01"}}, "busy:wvm01"),
        ({"free": 80 * GIB}, "space"),
        ({"files": {unquota.JOURNAL: "{}"}}, "leftover"),
        ({"reasons": ("special",)}, "special"),
        ({"reasons": ("mount",)}, "mount"),
        ({"reasons": ("system_entry",)}, "system_entry"),
    ],
)
def test_a_plan_names_every_reason_it_is_blocked(change: dict[str, object], reason: str) -> None:
    fake = device()
    for key, value in change.items():
        setattr(fake, key, value)
    found = unquota.plan(fake.host(), SLOTS)
    assert (found.action, found.reasons) == ("blocked", (reason,))
    with pytest.raises(RunnerError):
        unquota.migrate(fake.host(), SLOTS)
    assert not any(call[:3] == (D, "apfs", "addVolume") for call in fake.calls)


def test_a_pgrep_error_is_never_taken_for_idle() -> None:
    fake = device()
    fake.pgrep_code = 2
    with pytest.raises(RunnerError) as caught:
        unquota.plan(fake.host(), SLOTS)
    assert (caught.value.code, caught.value.name) == ("workvm_unquota", "pgrep")


def test_an_idle_slot_with_only_its_per_user_services_is_not_busy() -> None:
    """dfx256, 2026-12-21: distnoted, cfprefsd, lsd, secd and eight mdworker_shared stayed on all 56 slot accounts
    for days after their VMs stopped, so every plan said `busy` for every slot. They are no use of the homes: the plan
    is `ready`, and the run moves the homes."""
    fake = device()
    assert fake.services == set(SLOTS)
    assert unquota.plan(fake.host(), SLOTS).action == "ready"
    assert (unquota.PGREP, "-l", "-u", "wvm00") in fake.calls  # the kernel's names, never the argument list (`-f`)
    assert fake.lsof_mounts == [accounts.HOME_ROOT]  # the mount point `source` checked
    _, uuid = unquota.migrate(fake.host(), SLOTS)
    assert serving(fake).uuid == uuid


@pytest.mark.parametrize(
    "setup",
    [
        lambda f: f.services.discard("wvm01"),  # no process at all: pgrep answers 1 without a line
        lambda f: f.processes.update({"wvm00": "\n301 distnoted\n\n302 cfprefsd\n"}),  # blank lines between
    ],
)
def test_a_slot_without_any_process_or_with_blank_lines_is_idle(setup: object) -> None:
    fake = device()
    setup(fake)  # type: ignore[operator]
    assert unquota.plan(fake.host(), SLOTS).action == "ready"
    _, uuid = unquota.migrate(fake.host(), SLOTS)
    assert serving(fake).uuid == uuid


@pytest.mark.parametrize(
    "out",
    [
        "4242 limactl\n301 distnoted\n",  # Lima beside the services
        "4243 com.apple.Virtualization.VirtualMachine\n",  # the VM itself
        "4244 qemu-system-aarch64\n",
        "4245 ssh\n302 cfprefsd\n",  # anything the list does not name
        "4246 Some Tool\n",  # a name with a space
    ],
)
def test_a_slot_with_a_vm_lima_or_any_unknown_process_is_busy(out: str) -> None:
    fake = device()
    fake.processes["wvm01"] = out
    found = unquota.plan(fake.host(), SLOTS)
    assert (found.action, found.reasons) == ("blocked", ("busy:wvm01",))
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "busy"
    assert not any(call[:3] == (D, "apfs", "addVolume") for call in fake.calls)


@pytest.mark.parametrize(
    "setup",
    [
        lambda f: f.unrunnable.add(unquota.PGREP),  # timed out or could not start: exit 1 without output, like "none"
        lambda f: f.processes.update({"wvm00": "not a process\n"}),
        lambda f: f.processes.update({"wvm00": "4242\n"}),  # a pid without a name
        lambda f: setattr(f, "pgrep_code", 3),
        lambda f: f.replies.update({(unquota.SH,): (0, "4242 limactl\n")}),  # no exit code: the shell was cut off
        lambda f: f.replies.update({(unquota.SH,): (1, "")}),
        lambda f: f.replies.update({(unquota.SH,): (0, f"\n\n{unquota.EXIT_MARK}0\n")}),  # exit 0 without a process
    ],
)
def test_a_pgrep_that_failed_in_any_way_is_never_taken_for_idle(setup: object) -> None:
    fake = device()
    setup(fake)  # type: ignore[operator]
    with pytest.raises(RunnerError) as caught:
        unquota.plan(fake.host(), SLOTS)
    assert (caught.value.code, caught.value.name) == ("workvm_unquota", "pgrep")


def _lsof(*processes: tuple[str, Sequence[str]]) -> tuple[int, str, str]:
    """lsof's `-F pcn` output for processes, each with the names of its open files."""
    out = ""
    for index, (command, names) in enumerate(processes):
        out += f"p{900 + index}\nc{command}\n"
        out += "".join(f"f{fd}\nn{name}\n" for fd, name in enumerate(names, start=3))
    return 0, out, ""


HOMES = "/private" + accounts.HOME_ROOT


@pytest.mark.parametrize(
    ("lsof", "reason"),
    [
        (_lsof(("python3.12", [f"{accounts.HOME_ROOT}/wvm00/lima/vm/serial.log"])), "open:python3.12"),
        (_lsof(("rsync", [f"{HOMES}/wvm01/lima/vm/disk"])), "open:rsync"),  # by root, under the /private name
        (_lsof(("zsh", [f"{HOMES}/wvm00"])), "open:zsh"),  # a working directory in a home
        (_lsof(("Some Tool", [f"{HOMES}/x"])), "open:Some_Tool"),
        (_lsof(("", [f"{HOMES}/x"])), "open:_"),
        (_lsof(("tool", ["/dev/disk3s7"])), "open:tool"),  # a name outside the homes' paths: counted, not guessed
    ],
)
def test_any_process_with_a_file_open_below_the_homes_blocks_the_plan(lsof: tuple[int, str, str], reason: str) -> None:
    """Whatever account it runs as: a process that holds a file of a home open may write into what is copied."""
    fake = device()
    fake.lsof = lsof
    found = unquota.plan(fake.host(), SLOTS)
    assert (found.action, found.reasons) == ("blocked", (reason,))
    with pytest.raises(RunnerError):
        unquota.migrate(fake.host(), SLOTS)
    assert not any(call[:3] == (D, "apfs", "addVolume") for call in fake.calls)


def test_only_the_volume_daemons_hold_their_own_root_entries_without_blocking() -> None:
    """mds and fseventsd keep the volume root and their own entries at it, which the copy skips and which they give up
    on an unmount: no block."""
    fake = device()
    fake.lsof = _lsof(
        ("mds", [HOMES, f"{HOMES}/.Spotlight-V100/Store-V2/x"]),
        ("mds_stores", [f"{HOMES}/.Spotlight-V100/Store-V2/y"]),
        ("fseventsd", [f"{accounts.HOME_ROOT}/.fseventsd/0000"]),
    )
    assert unquota.plan(fake.host(), SLOTS).action == "ready"


@pytest.mark.parametrize(
    ("lsof", "reason"),
    [
        # Review 2 of 5c293b7: a per-user service that holds a home's file open would refuse the swap's unmount after
        # the whole copy, so it blocks the plan like any other holder
        (
            _lsof(
                ("secd", [f"{HOMES}/wvm00/Library/Keychains/k/keychain-2.db"]),
                ("mdworker_shared", [f"{HOMES}/wvm01/lima/vm/config.yaml"]),
            ),
            "open:mdworker_shared,secd",
        ),
        (_lsof(("zsh", [HOMES])), "open:zsh"),  # a working directory at the volume root
        (_lsof(("cat", [f"{HOMES}/.Spotlight-V100/x"])), "open:cat"),  # macOS's entry, but no volume daemon
        (_lsof(("mds", [f"{HOMES}/wvm00/x"])), "open:mds"),  # a volume daemon outside its own entries
        (_lsof(("fseventsd", ["/dev/disk3s7"])), "open:fseventsd"),  # a name outside the homes' paths
    ],
)
def test_a_service_a_shell_at_the_root_or_a_daemon_outside_its_entries_blocks(
    lsof: tuple[int, str, str], reason: str
) -> None:
    fake = device()
    fake.lsof = lsof
    found = unquota.plan(fake.host(), SLOTS)
    assert (found.action, found.reasons) == ("blocked", (reason,))


@pytest.mark.parametrize(
    "setup",
    [
        lambda f: setattr(f, "lsof", (1, "", "lsof: status error on /var/agent-workvm: No such file or directory")),
        lambda f: setattr(f, "lsof", (2, "", "")),
        lambda f: f.unrunnable.add(unquota.LSOF),
    ],
)
def test_an_lsof_that_failed_is_never_taken_for_no_open_file(setup: object) -> None:
    fake = device()
    setup(fake)  # type: ignore[operator]
    with pytest.raises(RunnerError) as caught:
        unquota.plan(fake.host(), SLOTS)
    assert (caught.value.code, caught.value.name) == ("workvm_unquota", "lsof")


def test_a_file_opened_below_the_homes_during_the_copy_stops_the_swap() -> None:
    fake = device()
    fake.during_copy.append(lambda: setattr(fake, "lsof", _lsof(("rsync", [f"{HOMES}/wvm00/x"]))))
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "busy"
    assert serving(fake).uuid == "OLD"
    assert unquota.JOURNAL not in fake.files


def test_the_probe_runs_its_program_through_the_shell_that_appends_the_exit_code() -> None:
    """`PROBE_SCRIPT` with a real shell: the program's output, then its exit code as the last line."""
    sh = shutil.which("sh")
    assert sh is not None
    script = [sh, "-c", unquota.PROBE_SCRIPT, "sh"]
    found = subprocess.run([*script, "sh", "-c", "echo 1 a; exit 1"], capture_output=True, text=True, check=True)
    assert found.stdout == f"1 a\n\n{unquota.EXIT_MARK}1\n"
    found = subprocess.run([*script, "true"], capture_output=True, text=True, check=True)
    assert found.stdout == f"\n{unquota.EXIT_MARK}0\n"


def test_the_homes_move_and_the_source_is_kept_untouched() -> None:
    fake = device()
    found, uuid = unquota.migrate(fake.host(), SLOTS)
    new, kept = serving(fake), fake.at(unquota.KEPT)
    assert kept is not None
    assert (new.uuid, new.name, new.quota, new.tree, new.blocks) == (uuid, accounts.VOLUME_NAME, 0, TREE, SPARSE)
    assert (kept.uuid, kept.name, kept.quota, kept.tree) == ("OLD", unquota.OLD_NAME, 100 * GIB, TREE)
    assert fake.repairs == 1
    assert fake.files[unquota.JOURNAL] == f'{{"old": "OLD", "new": "{uuid}"}}\n'
    assert (found.allocated, found.skipped) == (80 * GIB, (".fseventsd",))


def test_a_disk_larger_than_the_free_space_moves_within_its_allocated_bytes() -> None:
    """The production rollout of #1855: a device with 61 GiB allocated in disks of 270 GiB apparent and 125 GiB free.
    `ditto` wrote every hole as zeros and filled the container before anything could make the disk sparse again (this
    fake's `ditto` does the same, and the base code stopped with `ditto` here after its plan said `ready`). What this
    test shows is what `migrate` decides: the plan is `ready`, `ditto` never runs, the copy is handed the homes and the
    stage, and the homes move. That the copy itself never holds more than the source's allocated bytes is shown on a
    real file system by `test_the_copy_writes_only_data_ranges_and_never_more_than_the_source_holds`, and on APFS by
    `scripts/probes/probe_unquota_copy.py`; the fake's copy only stands in for it here."""
    fake = device(free_gib=125, held_gib=61)
    fake.volumes[0].blocks = {DISK: 61 * GIB}
    fake.volumes[0].apparent = {DISK: 270 * GIB}
    assert unquota.plan(fake.host(), SLOTS).action == "ready"
    _, uuid = unquota.migrate(fake.host(), SLOTS)
    assert not any(call[0] == DITTO for call in fake.calls)
    assert (serving(fake).uuid, serving(fake).tree) == (uuid, TREE)


@pytest.mark.parametrize(
    ("setup", "name"),
    [
        (lambda f: setattr(f, "copy_inflates", True), "sparse_lost"),  # a copy that kept no hole never swaps
        (lambda f: setattr(f, "copy_error", OSError(errno.ENOSPC, "full")), "copy"),
        (lambda f: setattr(f, "copy_error", OSError(errno.EEXIST, "exists")), "copy"),
        (lambda f: setattr(f, "copy_error", RunnerError("workvm_unquota", "metadata")), "metadata"),
        (lambda f: setattr(f, "copy_error", RunnerError("workvm_unquota", "sparse_lost")), "sparse_lost"),
        (lambda f: setattr(f, "free", 6 * GIB), "space"),  # the space went away between the plan and the copy
    ],
)
def test_any_failure_of_the_copy_stops_before_the_swap(setup: object, name: str) -> None:
    """Whatever the copy meets - a full container, an entry that exists, a file that lost its holes or its metadata -
    it stops before the swap: the source serves, untouched, and the copy stays at the stage for a person to look at."""
    fake = device()
    original = fake.copy

    def copy(source: str, target: str, entries: unquota.Entries) -> None:
        setup(fake)  # type: ignore[operator]
        original(source, target, entries)

    fake.copy = copy  # type: ignore[method-assign, assignment]
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == name
    untouched(fake)
    stage = fake.at(unquota.STAGE)
    assert stage is not None
    assert stage.name == unquota.NEW_NAME


def test_a_stage_that_holds_more_than_its_system_entries_is_never_written() -> None:
    fake = device()
    fake.stage_entries = (("wvm00", STAT),)
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "stage"
    assert fake.peak == 0
    untouched(fake)


@pytest.mark.parametrize("reason", ["system_entry", "special", "mount"])
def test_a_stage_whose_scan_finds_anything_is_never_written(reason: str) -> None:
    """A new volume whose root holds a macOS name that is no directory of root (or anything else the scan names) is
    no fresh volume: nothing is copied onto it."""
    fake = device()
    fake.stage_reasons = (reason,)
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "stage"
    assert fake.peak == 0
    untouched(fake)


def test_every_rename_of_the_swap_happens_while_the_volume_is_mounted() -> None:
    """The isolated run of `migrate` with the real diskutil on macOS 27.3: the swap unmounted the source and then asked
    diskutil to rename it, which refuses ("Volume must be mounted") - the restore served the source again, but the swap
    could never succeed. The fake refuses the same way; the swap renames each volume where it hangs, then moves it, and
    every mount names one of the three mount points of the migration."""
    fake = device()
    _, uuid = unquota.migrate(fake.host(), SLOTS)
    assert (serving(fake).uuid, serving(fake).name) == (uuid, accounts.VOLUME_NAME)
    kept = fake.at(unquota.KEPT)
    assert kept is not None
    assert (kept.uuid, kept.name) == ("OLD", unquota.OLD_NAME)
    swap = fake.calls[fake.calls.index((D, "rename", "OLD", unquota.OLD_NAME)) :]
    assert [call[:3] for call in swap if call[0] == D and call[1] in ("rename", "unmount", "mount")] == [
        (D, "rename", "OLD"),
        (D, "unmount", "OLD"),
        (D, "mount", "-mountPoint"),
        (D, "rename", uuid),
        (D, "unmount", uuid),
        (D, "mount", "-mountPoint"),
    ]


def test_a_rename_that_moves_the_mount_is_followed_to_the_right_place() -> None:
    fake = device()
    fake.rename_moves = True
    _, uuid = unquota.migrate(fake.host(), SLOTS)
    assert (serving(fake).uuid, (fake.at(unquota.KEPT) or Vol("", "", 0, None)).uuid) == (uuid, "OLD")
    fake.rename_moves = False
    assert unquota.rollback(fake.host(), SLOTS) == "OLD"


def test_a_volume_whose_rename_does_not_hold_stops_the_swap_and_restores() -> None:
    fake = device()
    fake.replies[(D, "rename", "OLD", unquota.OLD_NAME)] = (0, "")  # diskutil says yes but renames nothing
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "restored"
    assert (serving(fake).uuid, serving(fake).name) == ("OLD", accounts.VOLUME_NAME)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ((unquota.OLD_NAME, None), (unquota.NEW_NAME, unquota.STAGE)),  # the source unmounted after its rename
        ((accounts.VOLUME_NAME, None), (unquota.NEW_NAME, unquota.STAGE)),  # unmounted before its rename
        ((unquota.OLD_NAME, unquota.KEPT), (unquota.NEW_NAME, None)),  # the copy unmounted before its rename
        ((unquota.OLD_NAME, unquota.KEPT), (accounts.VOLUME_NAME, None)),  # the copy unmounted after its rename
        ((unquota.OLD_NAME, None), (accounts.VOLUME_NAME, None)),  # both nowhere
        ((unquota.OLD_NAME, None), (accounts.VOLUME_NAME, accounts.HOME_ROOT)),
        ((unquota.OLD_NAME, unquota.KEPT), (accounts.VOLUME_NAME, accounts.HOME_ROOT)),  # the swap completed
        ((unquota.OLD_NAME, accounts.HOME_ROOT), (unquota.NEW_NAME, unquota.STAGE)),  # renamed where it serves
    ],
)
def test_a_rollback_recovers_from_every_state_also_unmounted_ones(
    old: tuple[str, str | None], new: tuple[str, str | None]
) -> None:
    """Any state a swap cut off can leave: each volume renamed or not, hanging at its place or nowhere. The rollback
    renames only mounted volumes (a volume that hangs nowhere is first mounted where it belongs), never mounts outside
    the migration's mount points, and ends with the source serving and the copy at the stage, by UUID."""
    fake = device()
    fake.volumes[0].name, fake.volumes[0].mount = old
    fake.volumes.append(Vol(new[0], "NEW", 0, new[1], tree=dict(TREE)))
    fake.files[unquota.JOURNAL] = '{"old": "OLD", "new": "NEW"}'
    assert unquota.rollback(fake.host(), SLOTS) == "OLD"
    source, copy = serving(fake), fake.at(unquota.STAGE)
    assert copy is not None
    assert (source.uuid, source.name, copy.uuid, copy.name) == ("OLD", accounts.VOLUME_NAME, "NEW", unquota.NEW_NAME)
    assert fake.repairs == 1


def test_what_the_copy_cannot_carry_found_only_at_the_copy_stops_it() -> None:
    """A socket that appeared after the plan: the copy refuses before it writes anything."""
    fake = device()
    original = fake.scan
    count = {"homes": 0}

    def scan(path: str) -> unquota.Scan:
        found = original(path)
        if path == accounts.HOME_ROOT:
            count["homes"] += 1
            if count["homes"] > 1:
                return unquota.Scan(found.entries, found.skipped, ("special",))
        return found

    fake.scan = scan  # type: ignore[method-assign]
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "special"
    assert fake.peak == 0
    untouched(fake)


def test_a_copy_that_differs_in_one_file_never_swaps() -> None:
    fake = device()
    fake.copy_alters = True
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "verify"
    untouched(fake)


def test_a_vm_started_during_the_copy_stops_the_swap() -> None:
    fake = device()
    fake.during_copy.append(lambda: setattr(fake, "running", {"wvm00"}))
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "busy"
    assert serving(fake).uuid == "OLD"
    assert unquota.JOURNAL not in fake.files


@pytest.mark.parametrize(
    "fails",
    [
        (D, "rename", "OLD"),
        (D, "mount", "-mountPoint", unquota.KEPT),
        (D, "rename"),
        (D, "mount", "-mountPoint", accounts.HOME_ROOT),
        "fstab",
    ],
)
def test_a_failure_at_any_step_of_the_swap_restores_the_source(fails: object) -> None:
    fake = device()
    if fails == "fstab":
        fake.repair_fails = True
    else:
        fake.fail.add(fails)  # type: ignore[arg-type]
    host = fake.host()
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(host, SLOTS)
    if fails == "fstab":
        assert caught.value.name == "restore_failed"  # the restore repairs the fstab as well: a person must look
        fake.repair_fails = False
        assert unquota.rollback(host, SLOTS) == "OLD"
    elif caught.value.name == "restore_failed":
        fake.fail.clear()  # a command failing every time: the rollback after the cause is gone
        assert unquota.rollback(host, SLOTS) == "OLD"
    else:
        assert caught.value.name == "restored"
    source = serving(fake)
    assert (source.uuid, source.name, source.tree) == ("OLD", accounts.VOLUME_NAME, TREE)
    copy = next(v for v in fake.volumes if v.uuid != "OLD")
    assert (copy.name, copy.mount) == (unquota.NEW_NAME, unquota.STAGE)


@pytest.mark.parametrize("cut", range(1, 6))  # the swap has 6 such commands: cut after each but the last
def test_a_rollback_restores_from_every_step_of_an_interrupted_swap(cut: int) -> None:
    """A swap cut off after `cut` of its diskutil commands (a crash, a lost power): the journal names both volumes and
    the rollback brings the source back by UUID, whatever names and mount points they have by then."""
    fake = device()
    original = fake.run
    count = {"n": 0}

    def run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if argv[0] == D and argv[1] in ("rename", "unmount", "mount") and unquota.JOURNAL in fake.files:
            count["n"] += 1
            if count["n"] > cut:
                raise KeyboardInterrupt  # the process ends here
        return original(argv, timeout)

    fake.run = run  # type: ignore[method-assign, assignment]
    with pytest.raises(KeyboardInterrupt):
        unquota.migrate(fake.host(), SLOTS)
    fake.run = original  # type: ignore[method-assign]
    assert unquota.rollback(fake.host(), SLOTS) == "OLD"
    source = serving(fake)
    assert (source.uuid, source.name, source.tree) == ("OLD", accounts.VOLUME_NAME, TREE)


def test_a_rollback_needs_the_journal_and_idle_slots() -> None:
    fake = device()
    with pytest.raises(RunnerError) as caught:
        unquota.rollback(fake.host(), SLOTS)
    assert caught.value.name == "nothing_to_roll_back"
    unquota.migrate(fake.host(), SLOTS)
    fake.running = {"wvm00"}
    with pytest.raises(RunnerError) as caught:
        unquota.rollback(fake.host(), SLOTS)
    assert caught.value.name == "busy"
    fake.running = set()
    assert unquota.rollback(fake.host(), SLOTS) == "OLD"
    assert unquota.plan(fake.host(), SLOTS).reasons == ("leftover",)  # a person decides about the copy


@pytest.mark.parametrize("mount", [accounts.HOME_ROOT, unquota.KEPT])
def test_a_rollback_refuses_before_any_rename_while_a_file_is_open_on_either_volume(mount: str) -> None:
    """Review 2 of 06644ff: an idle slot's secd that holds its keychain on the serving copy (or anything on the kept
    source) would refuse the unmount of `restore` after its first rename, leaving no volume `AgentWorkVM` at the
    home root. The rollback refuses before it renames anything."""
    fake = device()
    unquota.migrate(fake.host(), SLOTS)
    fake.lsof_at[mount] = _lsof(("secd", [f"{mount}/wvm00/Library/Keychains/k/keychain-2.db"]))
    fake.calls.clear()
    with pytest.raises(RunnerError) as caught:
        unquota.rollback(fake.host(), SLOTS)
    assert caught.value.name == "busy"
    assert not any(call[:2] in ((D, "rename"), (D, "unmount"), (D, "mount")) for call in fake.calls)
    del fake.lsof_at[mount]
    assert unquota.rollback(fake.host(), SLOTS) == "OLD"


def test_a_rollback_asks_lsof_only_about_a_volume_that_hangs_somewhere() -> None:
    fake = device()
    fake.volumes[0].name, fake.volumes[0].mount = unquota.OLD_NAME, None  # the source unmounted after its rename
    fake.volumes.append(Vol(unquota.NEW_NAME, "NEW", 0, unquota.STAGE, tree=dict(TREE)))
    fake.files[unquota.JOURNAL] = '{"old": "OLD", "new": "NEW"}'
    assert unquota.rollback(fake.host(), SLOTS) == "OLD"
    assert fake.lsof_mounts == [unquota.STAGE]


def _listing(*containers: list[dict[str, object]], reference: object = "disk3", free: object = 500) -> str:
    return plistlib.dumps(
        {"Containers": [{"ContainerReference": reference, "CapacityFree": free, "Volumes": v} for v in containers]}
    ).decode()


OWN = {"Name": accounts.VOLUME_NAME, "APFSVolumeUUID": "OLD", "CapacityQuota": 1, "CapacityInUse": 1}


@pytest.mark.parametrize(
    ("prefix", "reply", "name"),
    [
        ((D, "apfs", "list"), (1, ""), "diskutil"),
        ((D, "apfs", "list"), (0, "not a plist"), "unreadable"),
        ((D, "apfs", "list"), (0, plistlib.dumps([1]).decode()), "unreadable"),
        ((D, "apfs", "list"), (0, plistlib.dumps({"Containers": 1}).decode()), "unreadable"),
        ((D, "apfs", "list"), (0, plistlib.dumps({"Containers": [1]}).decode()), "unreadable"),
        ((D, "apfs", "list"), (0, _listing([1])), "unreadable"),  # type: ignore[list-item]
        ((D, "apfs", "list"), (0, _listing([{"Name": accounts.VOLUME_NAME}])), "unreadable"),
        ((D, "apfs", "list"), (0, _listing([{**OWN, "CapacityInUse": -1}])), "unreadable"),
        ((D, "apfs", "list"), (0, _listing([OWN], [OWN])), "ambiguous"),
        ((D, "apfs", "list"), (0, _listing([OWN], reference="")), "unreadable"),
        ((D, "apfs", "list"), (0, _listing([{"Name": "Data"}])), "missing"),
        ((D, "info", "-plist"), (0, plistlib.dumps({"MountPoint": "/x"}).decode()), "unreadable"),
        ((unquota.DU,), (1, ""), "du"),
        ((unquota.DU,), (0, "x\t/var/agent-workvm\n"), "du"),
    ],
)
def test_an_unreadable_or_failing_answer_refuses_before_anything_changes(
    prefix: tuple[str, ...], reply: tuple[int, str], name: str
) -> None:
    """Review 1 of #1855: a diskutil, du or plist answer that is missing, malformed or failed refuses with its name -
    never a guess, never a step that changes a volume."""
    fake = device()
    fake.replies[prefix] = reply
    with pytest.raises(RunnerError) as caught:
        unquota.plan(fake.host(), SLOTS)
    assert caught.value.name == name
    assert not any(call[:3] == (D, "apfs", "addVolume") for call in fake.calls)


def test_a_foreign_volume_beside_the_source_is_left_alone() -> None:
    fake = device()
    fake.volumes.append(Vol("Data", "DATA", 0, "/"))
    assert unquota.plan(fake.host(), SLOTS).action == "ready"


def test_a_new_volume_that_is_not_what_was_asked_for_stops_before_the_copy() -> None:
    """The new volume must hang at the stage without a quota; otherwise nothing is copied and the source serves."""
    fake = device()
    fake.new_quota = 5 * GIB
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "stage"
    assert fake.peak == 0
    assert serving(fake).uuid == "OLD"


def test_a_step_whose_check_fails_restores_the_source() -> None:
    """A mount that does not land where it was asked to (the check after each step) is a failure of the swap: the
    source is restored and serves again."""
    fake = device()
    fake.misplace = {unquota.KEPT}
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "restored"
    assert (serving(fake).uuid, serving(fake).name) == ("OLD", accounts.VOLUME_NAME)


@pytest.mark.parametrize("text", ["not json", '{"old": 1, "new": "NEW"}', "[1]"])
def test_an_unreadable_journal_refuses_the_rollback(text: str) -> None:
    fake = device()
    fake.files[unquota.JOURNAL] = text
    with pytest.raises(RunnerError) as caught:
        unquota.rollback(fake.host(), SLOTS)
    assert caught.value.name == "unreadable"


def test_only_a_leftover_volume_is_no_source() -> None:
    fake = device()
    fake.volumes[0].name = unquota.OLD_NAME
    with pytest.raises(RunnerError) as caught:
        unquota.plan(fake.host(), SLOTS)
    assert (caught.value.code, caught.value.name) == ("workvm_volume", "missing")


def test_a_rollback_mounts_a_rightly_named_source_back_where_it_belongs() -> None:
    """The source carries its name again but hangs elsewhere (a step of an interrupted restore): it is unmounted and
    mounted at the home root, and the copy goes back to the stage."""
    fake = device()
    fake.volumes[0].mount = "/Volumes/AgentWorkVM"
    fake.volumes.append(Vol(unquota.NEW_NAME, "NEW", 0, unquota.STAGE))
    fake.files[unquota.JOURNAL] = '{"old": "OLD", "new": "NEW"}'
    assert unquota.rollback(fake.host(), SLOTS) == "OLD"
    assert (serving(fake).uuid, (fake.at(unquota.STAGE) or Vol("", "", 0, None)).uuid) == ("OLD", "NEW")
    assert (D, "unmount", "OLD") in fake.calls


# --- `scan`, `copy` and `manifest` on a real file system ------------------------------------------------------------


class Posix:
    """copyfile(3) and the metadata reads of `unquota.Native` with the calls Linux has: `COPYFILE_DATA_SPARSE` writes
    only the data ranges (`SEEK_DATA`, `SEEK_HOLE`), `COPYFILE_DATA` every byte - and so does `dense` for both, a
    copyfile that wrote holes as zeros. `COPYFILE_EXCL` never opens an existing file; `stale` leaves the times."""

    def __init__(self, *, dense: bool = False, stale: bool = False) -> None:
        self.dense, self.stale = dense, stale
        self.calls: list[tuple[str, int]] = []

    def copyfile(self, source: str, target: str, flags: int) -> None:
        self.calls.append((os.path.basename(target), flags))
        info = os.lstat(source)
        data = flags & (unquota.COPYFILE_DATA | unquota.COPYFILE_DATA_SPARSE)
        if data:
            assert data != unquota.COPYFILE_DATA | unquota.COPYFILE_DATA_SPARSE  # never a dense fallback
            assert flags & unquota.COPYFILE_EXCL
            with open(source, "rb") as reader, open(target, "xb") as writer:
                if self.dense or data == unquota.COPYFILE_DATA:
                    shutil.copyfileobj(reader, writer)
                else:
                    offset = 0
                    while offset < info.st_size:
                        try:
                            start = os.lseek(reader.fileno(), offset, os.SEEK_DATA)
                        except OSError:  # ENXIO: the rest is a hole
                            break
                        end = os.lseek(reader.fileno(), start, os.SEEK_HOLE)
                        reader.seek(start)
                        writer.seek(start)
                        writer.write(reader.read(end - start))
                        offset = end
                    writer.truncate(info.st_size)
        assert flags & unquota.COPYFILE_METADATA == unquota.COPYFILE_METADATA
        assert flags & unquota.COPYFILE_NOFOLLOW == unquota.COPYFILE_NOFOLLOW
        for name in os.listxattr(source, follow_symlinks=False):
            os.setxattr(target, name, os.getxattr(source, name, follow_symlinks=False), follow_symlinks=False)
        os.chown(target, info.st_uid, info.st_gid, follow_symlinks=False)
        if not stat.S_ISLNK(info.st_mode):
            os.chmod(target, stat.S_IMODE(info.st_mode))
        if not self.stale:
            os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns), follow_symlinks=False)

    def xattrs(self, path: str) -> tuple[tuple[str, str], ...]:
        return tuple(
            sorted(
                (name, hashlib.sha256(os.getxattr(path, name, follow_symlinks=False)).hexdigest())
                for name in os.listxattr(path, follow_symlinks=False)
            )
        )

    def acl(self, path: str) -> str | None:
        return None


def _homes(root: Path) -> Path:
    """A slot home as a work VM leaves it: a sparse disk (2 MiB written of 64 MiB), a small dense file, a hard link,
    a symbolic link, a directory of mode 0500 with a time of its own, and macOS's own directory at the volume root."""
    vm = root / "wvm00" / "lima" / "vm"
    vm.mkdir(parents=True)
    with open(vm / "disk", "wb") as handle:
        handle.truncate(64 * MIB)
        handle.seek(8 * MIB)
        handle.write(os.urandom(MIB))
        handle.seek(40 * MIB)
        handle.write(os.urandom(MIB))
    (vm / "config.yaml").write_text("cpus: 1\n")
    os.chmod(vm / "config.yaml", 0o640)
    (vm / "empty").write_bytes(b"")  # macOS 27.3: `SEEK_HOLE` of an empty file is ENXIO
    with open(vm / "blank", "wb") as handle:  # a disk never written: one hole, no data
        handle.truncate(4 * MIB)
    os.link(vm / "config.yaml", vm / "config.hard")
    (vm / "current").symlink_to("disk")
    with contextlib.suppress(OSError):  # a file system without user attributes
        os.setxattr(vm / "config.yaml", "user.agent", b"kept")
    (root / ".fseventsd").mkdir()
    for path in (vm / "disk", vm / "config.yaml", vm):
        os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_000_123_456_789))
    os.chmod(root / "wvm00" / "lima", 0o500)
    return root


def _rooted(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """`lstat` answers root as the owner of `names`, as macOS's own directories at a volume root have it."""
    real = os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        found = real(path, *args, **kwargs)
        if os.path.basename(str(path)) in names:
            values = list(found)
            values[stat.ST_UID] = 0
            return os.stat_result(values)
        return found

    monkeypatch.setattr(os, "lstat", lstat)


def _sparse_or_skip(path: Path) -> None:
    if path.stat().st_blocks * 512 >= 16 * MIB:
        pytest.skip("this file system keeps no holes")


def _allocated(root: Path) -> int:
    return sum(os.lstat(os.path.join(top, name)).st_blocks * 512 for top, _, names in os.walk(root) for name in names)


def test_the_copy_writes_only_data_ranges_and_never_more_than_the_source_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The regression of the production rollout: a disk of 64 MiB with 2 MiB written goes to a container of 8 MiB free.
    The copy asks for `COPYFILE_DATA_SPARSE` alone for it, the container never holds more than the source's allocated
    bytes at any moment, and everything arrives with its owner, mode, time, link, hard link and attribute."""
    source, target = _homes(tmp_path / "homes"), tmp_path / "stage"
    target.mkdir()
    (target / ".fseventsd").mkdir()  # the new volume's own: never touched
    _sparse_or_skip(source / "wvm00" / "lima" / "vm" / "disk")
    monkeypatch.setattr(unquota, "MARGIN_BYTES", MIB)
    _rooted(monkeypatch, ".fseventsd")
    budget = 8 * MIB
    peak = {"bytes": 0}

    def free(path: str) -> int:
        assert path == str(target)
        used = _allocated(target)
        peak["bytes"] = max(peak["bytes"], used)
        return budget - used

    native = Posix()
    found = unquota.scan(str(source))
    assert (found.skipped, found.reasons) == ((".fseventsd",), ())
    unquota.copy(str(source), str(target), found.entries, native, free)
    peak["bytes"] = max(peak["bytes"], _allocated(target))
    assert peak["bytes"] <= _allocated(source) + unquota.SLACK_BYTES < 16 * MIB
    flags = dict(native.calls)
    assert flags["disk"] & unquota.COPYFILE_DATA_SPARSE
    assert not flags["disk"] & unquota.COPYFILE_DATA
    assert flags["config.hard"] & unquota.COPYFILE_DATA  # the first of its hard links by name
    assert not flags["config.hard"] & unquota.COPYFILE_DATA_SPARSE
    assert "config.yaml" not in flags  # a hard link of the copy, not a second copy
    assert flags["empty"] & unquota.COPYFILE_DATA  # an empty file has no hole
    assert flags["blank"] & unquota.COPYFILE_DATA_SPARSE
    assert os.lstat(target / "wvm00/lima/vm/blank").st_blocks * 512 <= unquota.SLACK_BYTES
    assert (target / "wvm00/lima/vm/empty").read_bytes() == b""
    assert unquota.manifest(str(target), native) == unquota.manifest(str(source), native)
    assert (
        os.lstat(target / "wvm00/lima/vm/config.hard").st_ino == os.lstat(target / "wvm00/lima/vm/config.yaml").st_ino
    )
    assert os.readlink(target / "wvm00/lima/vm/current") == "disk"
    assert stat.S_IMODE(os.lstat(target / "wvm00/lima").st_mode) == 0o500
    assert os.lstat(target / "wvm00/lima/vm").st_mtime_ns == 1_700_000_000_123_456_789
    assert list((target / ".fseventsd").iterdir()) == []


def test_a_copy_that_writes_a_hole_as_zeros_stops_at_that_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A copyfile that wrote holes as zeros: `sparse_lost` right after the first file with a hole, before any other."""
    source, target = _homes(tmp_path / "homes"), tmp_path / "stage"
    target.mkdir()
    _sparse_or_skip(source / "wvm00" / "lima" / "vm" / "disk")
    monkeypatch.setattr(unquota, "MARGIN_BYTES", 0)
    native = Posix(dense=True)
    entries = [entry for entry in unquota.scan(str(source)).entries if entry[0] != ".fseventsd"]
    with pytest.raises(RunnerError) as caught:
        unquota.copy(str(source), str(target), entries, native, lambda _: 1 << 40)
    assert caught.value.name == "sparse_lost"
    assert [name for name, _ in native.calls] == ["blank"]  # sorted: the first file, and nothing after it


def test_the_copy_stops_before_a_file_the_container_cannot_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The space is checked before each file against its allocated bytes and the margin: a file that does not fit is
    never started, and the container never falls below the margin."""
    source, target = tmp_path / "homes", tmp_path / "stage"
    source.mkdir()
    target.mkdir()
    (source / "big").write_bytes(os.urandom(256 * 1024))
    monkeypatch.setattr(unquota, "MARGIN_BYTES", MIB)
    native = Posix()
    with pytest.raises(RunnerError) as caught:
        unquota.copy(str(source), str(target), unquota.scan(str(source)).entries, native, lambda _: MIB + 4096)
    assert caught.value.name == "space"
    assert native.calls == []
    assert not (target / "big").exists()


def test_the_copy_never_writes_over_an_existing_entry(tmp_path: Path) -> None:
    """An entry of the same name on the destination - a directory or a file - is never opened: `copy` fails."""
    source, target = tmp_path / "homes", tmp_path / "stage"
    (source / "wvm00").mkdir(parents=True)
    (source / "data").write_bytes(b"source")
    target.mkdir()
    (target / "data").write_bytes(b"system")
    entries = unquota.scan(str(source)).entries
    with pytest.raises(FileExistsError):
        unquota.copy(str(source), str(target), [e for e in entries if e[0] == "data"], Posix(), lambda _: 1 << 40)
    assert (target / "data").read_bytes() == b"system"
    (target / "wvm00").mkdir()
    with pytest.raises(FileExistsError):
        unquota.copy(str(source), str(target), [e for e in entries if e[0] == "wvm00"], Posix(), lambda _: 1 << 40)


def test_a_copy_that_loses_a_time_stops_with_metadata(tmp_path: Path) -> None:
    source, target = tmp_path / "homes", tmp_path / "stage"
    source.mkdir()
    target.mkdir()
    (source / "data").write_bytes(b"x")
    os.utime(source / "data", ns=(1, 1_000_000_000))
    with pytest.raises(RunnerError) as caught:
        unquota.copy(str(source), str(target), unquota.scan(str(source)).entries, Posix(stale=True), lambda _: 1 << 40)
    assert caught.value.name == "metadata"
    (source / "link").symlink_to("data")
    (target / "data").unlink()
    os.utime(source / "link", ns=(1, 1_000_000_000), follow_symlinks=False)
    links = [e for e in unquota.scan(str(source)).entries if e[0] == "link"]
    with pytest.raises(RunnerError) as caught:
        unquota.copy(str(source), str(target), links, Posix(stale=True), lambda _: 1 << 40)
    assert caught.value.name == "metadata"


def test_the_scan_names_what_the_copy_cannot_carry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A FIFO is `special`, a directory of another volume `mount`, a name of macOS's own at the volume root that is no
    directory of root `system_entry`; the same names below the root are ordinary data and are copied."""
    root = tmp_path / "homes"
    (root / "wvm00" / ".Trashes").mkdir(parents=True)
    (root / ".Trashes").write_bytes(b"not macOS's")
    (root / ".Spotlight-V100").mkdir()  # owned by an account, not by root (below)
    os.mkfifo(root / "wvm00" / "pipe")
    (root / "wvm00" / "mnt").mkdir()
    real = os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        found = real(path, *args, **kwargs)
        values = list(found)
        if str(path).endswith("/mnt"):
            values[stat.ST_DEV] = found.st_dev + 1
            return os.stat_result(values)
        if str(path).endswith("/.Spotlight-V100"):
            values[stat.ST_UID] = 501
            return os.stat_result(values)
        return found

    monkeypatch.setattr(os, "lstat", lstat)
    found = unquota.scan(str(root))
    assert found.reasons == ("mount", "special", "system_entry")
    assert found.skipped == ()
    assert [name for name, _ in found.entries] == ["wvm00", "wvm00/.Trashes"]


def test_a_directory_the_scan_cannot_read_refuses_instead_of_being_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`os.walk` skips a directory it cannot list unless told otherwise: the scan refuses (`scan`), so neither the plan
    nor the copy nor the manifest ever misses what such a directory holds."""
    root = tmp_path / "homes"
    (root / "wvm00" / "locked").mkdir(parents=True)
    (root / "wvm00" / "locked" / "disk").write_bytes(b"data")
    real = os.scandir

    def scandir(path: Any = ".") -> Any:
        if str(path).endswith("/locked"):
            raise PermissionError(errno.EACCES, "denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(RunnerError) as caught:
        unquota.scan(str(root))
    assert caught.value.name == "scan"
    assert isinstance(caught.value.__cause__, PermissionError)
    with pytest.raises(RunnerError):
        unquota.manifest(str(root), Posix())


def test_the_manifest_reads_kind_owner_time_attributes_links_and_content(tmp_path: Path) -> None:
    root = tmp_path / "homes"
    (root / "home").mkdir(parents=True)
    (root / "home" / "disk").write_bytes(b"a" * 10)
    (root / "home" / "link").symlink_to("disk")
    os.link(root / "home" / "disk", root / "home" / "hard")
    native = Posix()
    first = unquota.manifest(str(root), native)
    assert first["home/disk"][0] == "file"
    assert first["home/disk"][3] == first["home/hard"][3] == "home/disk"  # one hard-link group
    assert first["home/link"][:2] == ("link", "disk")
    assert first["home"][0] == "dir"
    (root / "home" / "disk").write_bytes(b"b" * 10)  # same size, other content
    assert unquota.manifest(str(root), native) != first
    second = unquota.manifest(str(root), native)
    os.utime(root / "home" / "link", ns=(1, 1), follow_symlinks=False)  # only a time
    assert unquota.manifest(str(root), native) != second


def test_holed_tells_a_sparse_file_from_a_dense_one(tmp_path: Path) -> None:
    dense, holes = tmp_path / "dense", tmp_path / "holes"
    dense.write_bytes(b"x" * 8192)
    with open(holes, "wb") as handle:
        handle.truncate(32 * MIB)
        handle.write(b"y" * 4096)
    _sparse_or_skip(holes)
    assert not unquota.holed(str(dense), 8192)
    assert unquota.holed(str(holes), 32 * MIB)
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    with open(empty, "rb") as handle, pytest.raises(OSError, match="No such device") as caught:  # never asked
        os.lseek(handle.fileno(), 0, os.SEEK_HOLE)
    assert caught.value.errno == errno.ENXIO
    assert not unquota.holed(str(empty), 0)
    assert unquota.allocated(str(tmp_path))["holes"] < 16 * MIB
    assert unquota.free_bytes(str(tmp_path)) > 0


# --- libSystem (`Darwin`) against a fake library ----------------------------------------------------------------------


class Library:
    """copyfile, listxattr, getxattr and the ACL calls as libSystem answers them; `fail` names the calls that fail
    (with `errno`), `acl_errno` what `acl_get_link_np` sets when there is no ACL."""

    def __init__(self, xattrs: dict[bytes, bytes] | None = None, acl: bytes | None = None) -> None:
        self.attributes = xattrs or {}
        self.text = acl
        self.fail: dict[str, int] = {}
        """A call -> the round (1: first, 2: second) on which it fails with EIO."""
        self.rounds: dict[str, int] = {}
        self.acl_errno = errno.ENOENT
        self.freed: list[object] = []
        self.copied: list[tuple[bytes, bytes, int]] = []
        self.copyfile = self._fn(self._copyfile)
        self.listxattr = self._fn(self._listxattr)
        self.getxattr = self._fn(self._getxattr)
        self.acl_get_link_np = self._fn(self._acl_get)
        self.acl_to_text = self._fn(self._acl_text)
        self.acl_free = self._fn(self._acl_free)
        self._texts: list[Any] = []

    @staticmethod
    def _fn(call: Any) -> Any:
        def wrapper(*args: Any) -> Any:
            return call(*args)

        return wrapper  # argtypes and restype are set on it like on a ctypes function

    def _failing(self, call: str) -> bool:
        self.rounds[call] = self.rounds.get(call, 0) + 1
        if self.fail.get(call) == self.rounds[call]:
            ctypes.set_errno(errno.EIO)
            return True
        return False

    def _copyfile(self, source: bytes, target: bytes, state: object, flags: int) -> int:
        assert state is None
        if self._failing("copyfile"):
            return -1
        self.copied.append((source, target, flags))
        return 0

    def _listxattr(self, path: bytes, buffer: Any, size: int, options: int) -> int:
        assert options == unquota.XATTR_NOFOLLOW
        if self._failing("listxattr"):
            return -1
        names = b"".join(name + b"\0" for name in self.attributes)
        if buffer is not None:
            ctypes.memmove(buffer, names, len(names))
        return len(names)

    def _getxattr(self, *args: Any) -> int:
        _path, name, buffer, _size, position, options = args
        assert (position, options) == (0, unquota.XATTR_NOFOLLOW)
        if self._failing("getxattr"):
            return -1
        value = self.attributes[name]
        if buffer is not None:
            ctypes.memmove(buffer, value, len(value))
        return len(value)

    def _acl_get(self, path: bytes, kind: int) -> int | None:
        assert kind == unquota.ACL_TYPE_EXTENDED
        if self.text is None:
            ctypes.set_errno(self.acl_errno)
            return None
        return 7

    def _acl_text(self, handle: int, length: object) -> int | None:
        if self._failing("acl_to_text"):
            return None
        text = ctypes.create_string_buffer(self.text or b"")
        self._texts.append(text)
        return ctypes.addressof(text)

    def _acl_free(self, handle: object) -> int:
        self.freed.append(handle)
        return 0


def test_darwin_copies_with_copyfile_and_names_its_errno() -> None:
    library = Library()
    native = unquota.Darwin(lambda: library)
    native.copyfile("/a", "/b", unquota.COPYFILE_METADATA)
    assert library.copied == [(b"/a", b"/b", unquota.COPYFILE_METADATA)]
    assert library.copyfile.argtypes[3] is ctypes.c_uint32
    library.fail["copyfile"] = 2
    with pytest.raises(OSError, match="copyfile") as caught:
        native.copyfile("/a", "/b", unquota.COPYFILE_METADATA)
    assert caught.value.errno == errno.EIO


def test_darwin_reads_every_attribute_and_fails_on_any_error() -> None:
    library = Library({b"com.apple.quarantine": b"q", b"user.a": b"value"})
    native = unquota.Darwin(lambda: library)
    assert native.xattrs("/a") == (
        ("com.apple.quarantine", hashlib.sha256(b"q").hexdigest()),
        ("user.a", hashlib.sha256(b"value").hexdigest()),
    )
    assert unquota.Darwin(Library).xattrs("/a") == ()
    for call, round_ in (("listxattr", 1), ("listxattr", 2), ("getxattr", 1), ("getxattr", 2)):
        failing = Library({b"user.a": b"v"})
        failing.fail[call] = round_
        with pytest.raises(OSError, match=call):
            unquota.Darwin(lambda failing=failing: failing).xattrs("/a")  # type: ignore[misc]


def test_darwin_reads_the_acl_as_text_and_frees_it() -> None:
    library = Library(acl=b"!#acl 1\nuser:ABC:wvm00:602:allow:read\n")
    assert unquota.Darwin(lambda: library).acl("/a") == "!#acl 1\nuser:ABC:wvm00:602:allow:read\n"
    assert len(library.freed) == 2  # the text and the ACL
    none = Library()
    assert unquota.Darwin(lambda: none).acl("/a") is None
    none.acl_errno = 0
    assert unquota.Darwin(lambda: none).acl("/a") is None
    none.acl_errno = errno.EACCES
    with pytest.raises(OSError, match="acl_get_link_np"):
        unquota.Darwin(lambda: none).acl("/a")
    library.fail["acl_to_text"] = 2
    with pytest.raises(OSError, match="acl_to_text"):
        unquota.Darwin(lambda: library).acl("/a")
    assert len(library.freed) == 3  # the ACL is freed also when its text fails


def test_darwin_loads_the_library_once() -> None:
    count = {"n": 0}
    library = Library()

    def load() -> Library:
        count["n"] += 1
        return library

    native = unquota.Darwin(load)
    native.copyfile("/a", "/b", 0)
    native.copyfile("/a", "/b", 0)
    assert count["n"] == 1
    assert unquota._library() is not None  # the C library of this system
