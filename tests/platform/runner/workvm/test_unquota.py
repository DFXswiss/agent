"""`workvm unquota` (#1855, `agent_runner.workvm.unquota`): the homes move from a volume with an APFS quota to one
without, with supported diskutil and ditto commands only, the data checked before the swap, the old volume kept and a
rollback - against a fake host that answers like diskutil, du, find, pgrep and ditto."""

from __future__ import annotations

import plistlib
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field

import pytest

from agent_runner.errors import RunnerError
from agent_runner.workvm import accounts, unquota

GIB = 2**30
D = accounts.DISKUTIL


@dataclass
class Vol:
    name: str
    uuid: str
    quota: int
    mount: str | None
    bytes_: int = 0
    files: int = 0


@dataclass
class Host:
    """diskutil, du, find, pgrep and ditto on one container."""

    free: int
    volumes: list[Vol] = field(default_factory=list)
    running: set[str] = field(default_factory=set)
    calls: list[tuple[str, ...]] = field(default_factory=list)
    copy_loses: int = 0
    """Entries the copy loses (a copy that does not check out)."""

    def by(self, key: str) -> Vol:
        return next(v for v in self.volumes if key in (v.uuid, v.name, v.mount))

    def __call__(self, argv: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        args = tuple(argv)
        self.calls.append(args)
        out, code = "", 0
        if args[:3] == (D, "apfs", "list"):
            vols = [
                {"Name": v.name, "APFSVolumeUUID": v.uuid, "CapacityQuota": v.quota, "CapacityInUse": v.bytes_}
                for v in self.volumes
            ]
            out = plistlib.dumps(
                {"Containers": [{"ContainerReference": "disk3", "CapacityFree": self.free, "Volumes": vols}]}
            ).decode()
        elif args[:3] == (D, "apfs", "addVolume"):
            assert "-quota" not in args
            self.volumes.append(Vol(args[5], f"NEW-{len(self.volumes)}", 0, args[-1]))
        elif args[:2] == (D, "unmount"):
            self.by(args[2]).mount = None
        elif args[:2] == (D, "rename"):
            self.by(args[2]).name = args[3]
        elif args[:3] == (D, "mount", "-mountPoint"):
            self.by(args[4]).mount = args[3]
        elif args[0] == unquota.PGREP:
            code = 0 if args[2] in self.running else 1
        elif args[0] == unquota.DU:
            out = f"{self.by(args[-1]).bytes_ // 1024}\t{args[-1]}\n"
        elif args[0] == unquota.FIND:
            out = "x\n" * (self.by(args[-1]).files + 1)
        elif args[0] == unquota.DITTO:
            source, target = self.by(args[1]), self.by(args[2])
            target.bytes_, target.files = source.bytes_, source.files - self.copy_loses
            self.free -= source.bytes_
        elif args[0] in ("/bin/mkdir", "/usr/sbin/chown", "/bin/chmod"):
            pass
        else:  # pragma: no cover - a command the module must not run
            raise AssertionError(args)
        return subprocess.CompletedProcess(list(argv), code, out, "")


SLOTS = ["wvm00", "wvm01"]


def quota_host(free_gib: int = 500, held_gib: int = 80) -> Host:
    return Host(
        free=free_gib * GIB,
        volumes=[Vol(accounts.VOLUME_NAME, "OLD-UUID", 100 * GIB, accounts.HOME_ROOT, held_gib * GIB, 1200)],
    )


def test_a_volume_without_a_quota_needs_nothing() -> None:
    host = quota_host()
    host.volumes[0].quota = 0
    assert unquota.plan(host, SLOTS).action == "none"
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(host, SLOTS, lambda: None)
    assert (caught.value.code, caught.value.name) == ("workvm_unquota", "none")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"running": {"wvm01"}}, "busy:wvm01"),  # a VM runs: its disk would change during the copy
        ({"free": 80 * GIB}, "space"),  # the copy and its margin do not fit the container
    ],
)
def test_a_plan_names_every_reason_it_is_blocked(change: dict[str, object], reason: str) -> None:
    host = quota_host()
    for key, value in change.items():
        setattr(host, key, value)
    found = unquota.plan(host, SLOTS)
    assert (found.action, found.reasons) == ("blocked", (reason,))
    with pytest.raises(RunnerError):
        unquota.migrate(host, SLOTS, lambda: None)
    assert not any(call[:3] == (D, "apfs", "addVolume") for call in host.calls)  # nothing changed


def test_the_plan_is_read_only() -> None:
    host = quota_host()
    found = unquota.plan(host, SLOTS)
    assert (found.action, found.apparent, found.free) == ("ready", 80 * GIB, 500 * GIB)
    assert {call[0] for call in host.calls} <= {D, unquota.PGREP, unquota.DU}
    assert all(call[:3] == (D, "apfs", "list") for call in host.calls if call[0] == D)


def test_the_homes_move_to_a_volume_without_a_quota_and_the_old_one_is_kept() -> None:
    host = quota_host()
    repaired: list[bool] = []
    found, uuid = unquota.migrate(host, SLOTS, lambda: repaired.append(True))
    serving, kept = host.by(accounts.HOME_ROOT), host.by(unquota.KEPT)
    assert (serving.name, serving.quota, serving.uuid, serving.bytes_, serving.files) == (
        accounts.VOLUME_NAME,
        0,
        uuid,
        80 * GIB,
        1200,
    )
    assert (kept.name, kept.quota, kept.bytes_) == (unquota.OLD_NAME, 100 * GIB, 80 * GIB)  # untouched, not deleted
    assert repaired == [True]  # the fstab entry names the serving volume
    assert found.apparent == 80 * GIB
    assert not any("deleteVolume" in call or "eraseVolume" in call for call in host.calls)  # never deleted


def test_a_copy_that_does_not_check_out_never_swaps() -> None:
    host = quota_host()
    host.copy_loses = 1
    with pytest.raises(RunnerError) as caught:
        unquota.migrate(host, SLOTS, lambda: None)
    assert (caught.value.code, caught.value.name) == ("workvm_unquota", "verify")
    assert host.by(accounts.HOME_ROOT).uuid == "OLD-UUID"  # the old volume still serves
    assert host.by(unquota.STAGE).name == unquota.NEW_NAME  # the copy stays for a look
    assert not any(call[:2] == (D, "rename") for call in host.calls)


def test_a_second_run_finds_the_leftover_and_the_rollback_serves_the_old_volume_again() -> None:
    host = quota_host()
    _found, new_uuid = unquota.migrate(host, SLOTS, lambda: None)
    assert unquota.plan(host, SLOTS).action == "none"  # the serving volume has no quota now
    host.running = {"wvm00"}
    with pytest.raises(RunnerError) as caught:
        unquota.rollback(host, SLOTS, lambda: None)
    assert (caught.value.code, caught.value.name) == ("workvm_unquota", "busy")
    host.running = set()
    assert unquota.rollback(host, SLOTS, lambda: None) == "OLD-UUID"
    assert (host.by(accounts.HOME_ROOT).uuid, host.by(accounts.HOME_ROOT).quota) == ("OLD-UUID", 100 * GIB)
    assert (host.by(unquota.STAGE).uuid, host.by(unquota.STAGE).name) == (new_uuid, unquota.NEW_NAME)
    found = unquota.plan(host, SLOTS)
    assert (found.action, found.reasons) == ("blocked", ("leftover",))  # a person decides about the copy


def test_unreadable_answers_refuse() -> None:
    def broken(argv: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), 0, "not a plist", "")

    with pytest.raises(RunnerError) as caught:
        unquota.plan(broken, SLOTS)
    assert (caught.value.code, caught.value.name) == ("workvm_unquota", "unreadable")
