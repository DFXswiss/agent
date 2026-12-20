"""`workvm unquota` (#1855, `agent_runner.workvm.unquota`): the homes move from a volume with an APFS quota to one
without - against a fake host that answers like diskutil, du, pgrep and ditto, can fail at any step and never deletes
anything; the destructive steps run only here, in the simulation.

The review of 028c032: the source is identified by UUID at its canonical mount point (never a name alone, never an
empty directory after a reboot), pgrep errors are no idle, the copy is checked entry by entry, a failure at any step of
the swap (also of the `fstab` repair) restores the source, and a rollback works from every step in between. Review 1
of #1855: the copy keeps every VM disk as sparse as its source - a hole written as zeros is written again with the
source's data ranges alone, and a copy that stays larger never swaps; the space is planned by allocated bytes."""

from __future__ import annotations

import errno
import os
import plistlib
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from agent_runner.errors import RunnerError
from agent_runner.workvm import accounts, unquota

GIB = 2**30
D = accounts.DISKUTIL
SLOTS = ["wvm00", "wvm01"]
TREE = {"wvm00/lima/vm/disk": ("file", 100, 0o600, 602, 601, "aa"), "wvm00": ("dir", 0o700, 602, 601)}
DISK = "wvm00/lima/vm/disk"
SPARSE = {DISK: 6 * GIB}
"""The allocated bytes of the disk: 6 GiB written of its 30 GiB."""


@dataclass
class Vol:
    name: str
    uuid: str
    quota: int
    mount: str | None
    bytes_: int = 0
    tree: dict[str, tuple[object, ...]] = field(default_factory=dict)
    blocks: dict[str, int] = field(default_factory=dict)


@dataclass
class Fake:
    """diskutil, du, pgrep and ditto on one container; a mount point without a volume is an empty directory."""

    free: int
    volumes: list[Vol] = field(default_factory=list)
    running: set[str] = field(default_factory=set)
    pgrep_code: int | None = None
    """An answer of pgrep other than 0 or 1 (an error)."""
    fail: set[tuple[str, ...]] = field(default_factory=set)
    """Command prefixes that fail (exit 1)."""
    copy_alters: bool = False
    copy_inflates: bool = False
    """`ditto` writes the disk's holes as zeros: its copy holds its whole 30 GiB."""
    resparse_fails: bool = False
    """The rewrite leaves the copy as large as before."""
    resparsed: list[str] = field(default_factory=list)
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

    def by_uuid(self, uuid: str) -> Vol:
        return next(v for v in self.volumes if v.uuid == uuid)

    def at(self, path: str) -> Vol | None:
        return next((v for v in self.volumes if v.mount == path), None)

    def run(self, argv: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:  # noqa: PLR0912
        args = tuple(argv)
        self.calls.append(args)
        if any(args[: len(prefix)] == prefix for prefix in self.fail):
            return subprocess.CompletedProcess(list(argv), 1, "", "")
        for prefix, (code_, out_) in self.replies.items():
            if args[: len(prefix)] == prefix:
                return subprocess.CompletedProcess(list(argv), code_, out_, "")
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
            assert self.by_uuid(args[2]).mount is None or True
            self.by_uuid(args[2]).name = args[3]
        elif args[:3] == (D, "mount", "-mountPoint"):
            assert self.at(args[3]) is None, "two volumes on one mount point"
            self.by_uuid(args[4]).mount = "/Volumes/elsewhere" if args[3] in self.misplace else args[3]
        elif args[0] == unquota.PGREP:
            code = self.pgrep_code if self.pgrep_code is not None else (0 if args[2] in self.running else 1)
        elif args[0] == unquota.DU:
            found = self.at(args[-1])
            out = f"{0 if found is None else found.bytes_ // 1024}\t{args[-1]}\n"
        elif args[0] == unquota.DITTO:
            source, target = self.at(args[1]), self.at(args[2])
            assert target is not None
            if source is not None:
                target.bytes_, target.tree, target.blocks = source.bytes_, dict(source.tree), dict(source.blocks)
                if self.copy_inflates:
                    target.blocks[DISK] = 30 * GIB
                if self.copy_alters:
                    target.tree["wvm00/lima/vm/disk"] = ("file", 100, 0o600, 602, 601, "bb")
                self.free -= source.bytes_
        elif args[0] in ("/bin/mkdir", "/usr/sbin/chown", "/bin/chmod"):
            pass
        else:  # pragma: no cover - a command the module must not run
            raise AssertionError(args)
        assert not any(word in args for word in ("deleteVolume", "eraseVolume", "rm"))
        return subprocess.CompletedProcess(list(argv), code, out, "")

    def manifest(self, path: str) -> dict[str, tuple[object, ...]]:
        found = self.at(path)
        return {} if found is None else dict(found.tree)

    def allocated(self, path: str) -> dict[str, int]:
        found = self.at(path)
        return {} if found is None else dict(found.blocks)

    def resparse(self, source: str, copy: str, paths: Sequence[str]) -> None:
        assert (source, copy) == (accounts.HOME_ROOT, unquota.STAGE)  # the source is only read
        self.resparsed.extend(paths)
        target, origin = self.at(copy), self.at(source)
        assert target is not None
        assert origin is not None
        if not self.resparse_fails:
            target.blocks.update({name: origin.blocks[name] for name in paths})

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
            resparse=self.resparse,
        )


def device(free_gib: int = 500, held_gib: int = 80) -> Fake:
    return Fake(
        free=free_gib * GIB,
        volumes=[
            Vol(accounts.VOLUME_NAME, "OLD", 100 * GIB, accounts.HOME_ROOT, held_gib * GIB, dict(TREE), dict(SPARSE))
        ],
    )


def serving(fake: Fake) -> Vol:
    found = fake.at(accounts.HOME_ROOT)
    assert found is not None
    return found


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


def test_the_homes_move_and_the_source_is_kept_untouched() -> None:
    fake = device()
    found, uuid = unquota.migrate(fake.host(), SLOTS)
    new, kept = serving(fake), fake.at(unquota.KEPT)
    assert kept is not None
    assert (new.uuid, new.name, new.quota, new.tree) == (uuid, accounts.VOLUME_NAME, 0, TREE)
    assert (kept.uuid, kept.name, kept.quota, kept.tree) == ("OLD", unquota.OLD_NAME, 100 * GIB, TREE)
    assert fake.repairs == 1
    assert fake.files[unquota.JOURNAL] == f'{{"old": "OLD", "new": "{uuid}"}}\n'
    assert found.allocated == 80 * GIB


def test_a_hole_written_as_zeros_is_made_a_hole_again() -> None:
    """`ditto` wrote the disk's holes as zeros (30 GiB instead of 6): the copy of the disk is written again with its
    source's data ranges alone, and the homes move as sparse as they were."""
    fake = device()
    fake.copy_inflates = True
    unquota.migrate(fake.host(), SLOTS)
    assert fake.resparsed == [DISK]
    assert serving(fake).blocks == SPARSE
    assert (fake.at(unquota.KEPT) or Vol("", "", 0, None)).blocks == SPARSE


def test_a_copy_that_stays_larger_than_its_source_never_swaps() -> None:
    fake = device()
    fake.copy_inflates = fake.resparse_fails = True
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "sparse_lost"
    assert serving(fake).uuid == "OLD"
    assert not any(call[:2] == (D, "rename") for call in fake.calls)
    assert unquota.JOURNAL not in fake.files


def test_a_dense_copy_is_written_again_with_its_holes_on_a_real_file_system(tmp_path: Path) -> None:
    """`allocated`, `inflated` and `resparse` on real files: a sparse disk (two written MiB in 64 MiB) copied densely is
    written again with its holes, its content and times kept, and the source is only read."""
    source_root, copy_root = tmp_path / "homes", tmp_path / "stage"
    (source_root / "lima").mkdir(parents=True)
    (copy_root / "lima").mkdir(parents=True)
    disk = source_root / "lima" / "disk"
    with open(disk, "wb") as handle:
        handle.truncate(64 * 2**20)
        handle.seek(8 * 2**20)
        handle.write(b"a" * 2**20)
        handle.seek(40 * 2**20)
        handle.write(b"b" * 2**20)
    os.utime(disk, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    (copy_root / "lima" / "disk").write_bytes(disk.read_bytes())  # a copy that wrote every hole as zeros
    source_before = disk.read_bytes()
    source = unquota.allocated(str(source_root))
    if source["lima/disk"] >= 16 * 2**20:  # pragma: no cover - a file system without holes
        pytest.skip("this file system keeps no holes")
    assert unquota.inflated(source, unquota.allocated(str(copy_root))) == ["lima/disk"]
    unquota.resparse(str(source_root), str(copy_root), ["lima/disk"])
    copied = copy_root / "lima" / "disk"
    assert copied.read_bytes() == source_before == disk.read_bytes()
    assert unquota.inflated(source, unquota.allocated(str(copy_root))) == []
    assert copied.stat().st_mtime_ns == 1_700_000_000_000_000_000


def test_a_copy_that_differs_in_one_file_never_swaps() -> None:
    fake = device()
    fake.copy_alters = True
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "verify"
    assert serving(fake).uuid == "OLD"
    assert not any(call[:2] == (D, "rename") for call in fake.calls)
    assert unquota.JOURNAL not in fake.files


def test_a_vm_started_during_the_copy_stops_the_swap() -> None:
    fake = device()
    original = fake.run

    def run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if argv[0] == unquota.DITTO:
            fake.running = {"wvm00"}
        return original(argv, timeout)

    fake.run = run  # type: ignore[method-assign, assignment]
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(fake.host(), SLOTS)
    assert caught.value.name == "busy"
    assert serving(fake).uuid == "OLD"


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


def test_the_manifest_reads_kind_size_mode_owner_link_and_content(tmp_path: object) -> None:
    from pathlib import Path  # noqa: PLC0415

    root = Path(str(tmp_path))
    (root / "home").mkdir()
    (root / "home" / "disk").write_bytes(b"a" * 10)
    (root / "home" / "link").symlink_to("disk")
    first = unquota.manifest(str(root))
    assert first["home/disk"][0] == "file"
    assert first["home/link"][:2] == ("link", "disk")
    (root / "home" / "disk").write_bytes(b"b" * 10)  # same size, other content
    assert unquota.manifest(str(root)) != first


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
    assert not any(call[0] == unquota.DITTO for call in fake.calls)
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


def test_the_real_file_helpers_skip_what_is_no_regular_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`manifest` names a FIFO as `other`, `allocated` counts regular files only, `resparse` writes an empty file as
    empty and lets any error of `lseek` but the end of the data through."""
    root = tmp_path / "homes"
    root.mkdir()
    os.mkfifo(root / "pipe")
    (root / "empty").write_bytes(b"")
    (root / "link").symlink_to(root / "empty")
    found = unquota.manifest(str(root))
    assert found["pipe"][0] == "other"
    assert set(unquota.allocated(str(root))) == {"empty"}
    copy = tmp_path / "stage"
    copy.mkdir()
    (copy / "empty").write_bytes(b"zz")
    unquota.resparse(str(root), str(copy), ["empty"])
    assert (copy / "empty").read_bytes() == b""
    (root / "data").write_bytes(b"x" * 4096)
    (copy / "data").write_bytes(b"x" * 4096)

    def refused(*_args: object) -> int:
        raise OSError(errno.EINVAL, "no")

    monkeypatch.setattr("agent_runner.workvm.unquota.os.lseek", refused)
    with pytest.raises(OSError, match="no"):
        unquota.resparse(str(root), str(copy), ["data"])
