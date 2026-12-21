"""The probe of `workvm unquota` (`scripts/probes/probe_unquota_copy.py`, #1855) without a Mac.

hdiutil, diskutil and mount are doubles that answer as macOS 27.3 does: the probe verifies its own disk image before it
adds a volume, refuses everything else, detaches only the device it verified and removes the directory only when
nothing is mounted below it. `probe` itself runs end to end on a real file system below `tmp_path`, with the copyfile
double of the unquota tests in place of libSystem; its real run is on a Mac, by hand."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import probe_unquota_copy as probe
import pytest

from agent_runner.workvm import unquota
from tests.platform.runner.workvm.test_unquota import Posix

GIB = 2**30
MIB = 2**20


class Mac:
    """hdiutil, diskutil and mount of one attached image: `disk7` with its APFS store `disk7s1` and the container
    `disk8`. Each answer can be replaced to show a refusal."""

    def __init__(self, image: probe.Image) -> None:
        self.image = image
        self.calls: list[tuple[str, ...]] = []
        self.entities = ["/dev/disk7", "/dev/disk7s1", "/dev/disk8", "/dev/disk8s1"]
        self.info: dict[str, dict[str, Any]] = {
            str(image.src): {
                "MountPoint": str(image.src),
                "BusProtocol": "Disk Image",
                "APFSContainerReference": "disk8",
            },
            str(image.dst): {"MountPoint": str(image.dst), "APFSContainerReference": "disk8"},
            str(image.quota): {"MountPoint": str(image.quota), "APFSContainerReference": "disk8"},
        }
        self.containers: list[dict[str, Any]] = [
            {"ContainerReference": "disk8", "PhysicalStores": [{"DeviceIdentifier": "disk7s1"}]},
            {"ContainerReference": "disk3", "PhysicalStores": [{"DeviceIdentifier": "disk0s2"}]},
        ]
        self.detach_codes = [0]
        self.mounted: set[str] = set()

    def run(self, *argv: str) -> str:
        self.calls.append(argv)
        if argv[:2] == (probe.HDIUTIL, "attach"):
            assert argv[argv.index("-owners") : argv.index("-owners") + 2] == ("-owners", "on")
            return plistlib.dumps({"system-entities": [{"dev-entry": e} for e in self.entities] + ["odd"]}).decode()
        if argv[:3] == (probe.DISKUTIL, "info", "-plist"):
            return plistlib.dumps(self.info[argv[3]]).decode()
        if argv[:4] == (probe.DISKUTIL, "apfs", "list", "-plist"):
            return plistlib.dumps({"Containers": self.containers}).decode()
        assert argv[0] in (probe.HDIUTIL, probe.DISKUTIL, probe.MOUNT), argv
        return ""

    def subprocess_run(self, argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(tuple(argv))
        assert argv[0] == probe.HDIUTIL
        assert argv[-1] == "/dev/disk7"  # only the verified device
        return subprocess.CompletedProcess(list(argv), self.detach_codes.pop(0) if self.detach_codes else 0)


@pytest.fixture
def mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Mac:
    double = Mac(probe.Image(tmp_path / "base"))
    double.image.base.mkdir()
    monkeypatch.setattr(probe, "run", double.run)
    monkeypatch.setattr(subprocess, "run", double.subprocess_run)
    monkeypatch.setattr(os.path, "ismount", lambda path: str(path) in double.mounted)
    return double


def test_the_image_is_verified_before_a_volume_is_added(mac: Mac) -> None:
    mac.image.attach()
    assert (mac.image.device, mac.image.container) == ("disk7", "disk8")
    assert not any("addVolume" in call for call in mac.calls)
    mac.image.add()
    added = [call for call in mac.calls if "addVolume" in call]
    assert [call[3] for call in added] == ["disk8", "disk8"]
    assert added[1][6:8] == ("-quota", "256m")
    owners = [call for call in mac.calls if call[0] == probe.MOUNT]
    assert owners == [
        (probe.MOUNT, "-u", "-o", "owners", str(mac.image.dst)),
        (probe.MOUNT, "-u", "-o", "owners", str(mac.image.quota)),
    ]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda m: setattr(m, "entities", ["/dev/disk7s1"]), "no device"),
        (lambda m: m.info[str(m.image.src)].update(BusProtocol="USB"), "no volume of the probe's image"),
        (lambda m: m.info[str(m.image.src)].update(APFSContainerReference=""), "no volume of the probe's image"),
        (lambda m: m.info[str(m.image.src)].update(MountPoint="/Volumes/Data"), "not mounted where"),
        (lambda m: m.containers[0].update(PhysicalStores=[{"DeviceIdentifier": "disk0s2"}]), "not backed"),
        (lambda m: m.containers[0].update(PhysicalStores=[]), "not backed"),
        (lambda m: m.containers.append(dict(m.containers[0])), "not backed"),
        (
            lambda m: (
                m.entities.append("/dev/disk9s1"),
                m.containers[0].update(
                    PhysicalStores=[{"DeviceIdentifier": "disk7s1"}, {"DeviceIdentifier": "disk9s1"}]
                ),
            ),
            "not on one device",
        ),
    ],
)
def test_anything_that_is_not_the_probes_own_image_is_refused(mac: Mac, change: Any, reason: str) -> None:
    change(mac)
    with pytest.raises(probe.Refused, match=reason):
        mac.image.attach()
    assert mac.image.device is None
    assert not any("addVolume" in call for call in mac.calls)
    assert mac.image.clean(keep=False).startswith("nothing verified")
    assert not any("detach" in call for call in mac.calls)  # an unverified device is never detached
    assert mac.image.base.exists()


def test_an_added_volume_elsewhere_is_refused(mac: Mac) -> None:
    mac.image.attach()
    mac.info[str(mac.image.quota)]["APFSContainerReference"] = "disk3"
    with pytest.raises(probe.Refused, match="not a volume of the probe's container"):
        mac.image.add()


def test_a_plist_that_is_no_dictionary_is_refused(mac: Mac, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(probe, "run", lambda *argv: plistlib.dumps([1]).decode())
    with pytest.raises(probe.Refused, match="no plist dictionary"):
        probe.plist(probe.DISKUTIL, "info", "-plist", "/x")


def test_the_cleanup_detaches_only_the_verified_device_and_then_removes_the_directory(mac: Mac) -> None:
    mac.image.attach()
    assert mac.image.clean(keep=True).startswith("kept attached")
    mac.detach_codes = [1, 0]
    mac.mounted = {str(mac.image.src)}
    assert mac.image.clean(keep=False).startswith("still mounted")
    assert [call[:3] for call in mac.calls if "detach" in call] == [
        (probe.HDIUTIL, "detach", "/dev/disk7"),
        (probe.HDIUTIL, "detach", "-force"),
    ]
    assert mac.image.base.exists()
    mac.mounted = set()
    assert mac.image.clean(keep=False) == "removed"
    assert not mac.image.base.exists()


def test_main_refuses_outside_macos_and_reports_a_refusal_with_its_cleanup(
    mac: Mac, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "argv", ["probe_unquota_copy.py"])
    monkeypatch.setattr(os, "uname", lambda: os.uname_result(("Linux", "h", "6", "1", "x86_64")))
    with pytest.raises(SystemExit, match="macOS only"):
        probe.main()
    monkeypatch.setattr(os, "uname", lambda: os.uname_result(("Darwin", "h", "27", "1", "arm64")))
    monkeypatch.setattr(tempfile, "mkdtemp", lambda prefix: str(tmp_path / "fresh"))
    (tmp_path / "fresh").mkdir()
    mac.entities = []
    assert probe.main() == 1
    out = capsys.readouterr().out
    assert '"ok": false' in out
    assert "Refused: the attach reported no device" in out
    assert "nothing verified" in out


def test_main_prints_the_result_and_exits_0_only_when_every_check_holds(
    mac: Mac, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "argv", ["probe_unquota_copy.py", "--keep"])
    monkeypatch.setattr(os, "uname", lambda: os.uname_result(("Darwin", "h", "27", "1", "arm64")))
    monkeypatch.setattr(tempfile, "mkdtemp", lambda prefix: str(mac.image.base))
    monkeypatch.setattr(probe.Image, "attach", lambda self: setattr(self, "device", "disk7"))
    monkeypatch.setattr(probe.Image, "add", lambda self: None)
    monkeypatch.setattr(probe, "probe", lambda image: {"ok": True})
    assert probe.main() == 0
    assert '"cleanup": "kept attached' in capsys.readouterr().out


@pytest.mark.parametrize("as_root", [True, False])
def test_the_home_gets_owners_other_than_root_only_as_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, as_root: bool
) -> None:
    """As root the slot home's directory, disk, config and empty file belong to the slot account (602:601), so the copy
    must carry an owner; as any other account nothing is chowned. Either way the home holds the same entries."""
    chowned: list[tuple[str, int, int]] = []
    monkeypatch.setattr(os, "chown", lambda path, uid, gid: chowned.append((Path(path).name, uid, gid)))
    monkeypatch.setattr(probe, "run", lambda *argv: "")
    disk = probe.home(tmp_path, as_root, disk_mib=8, blank_mib=4)
    assert disk == tmp_path / "wvm00" / "lima" / "vm" / "disk"
    assert sorted(os.listdir(disk.parent)) == [
        "blank",
        "config.hard",
        "config.yaml",
        "current",
        "dense",
        "disk",
        "empty",
    ]
    expected = [("wvm00", 602, 601), ("disk", 602, 601), ("config.yaml", 602, 601), ("empty", 602, 601)]
    assert chowned == (expected if as_root else [])


def test_run_returns_what_the_command_printed_and_fails_on_its_exit_code() -> None:
    assert probe.run("/bin/echo", "attached") == "attached\n"
    with pytest.raises(subprocess.CalledProcessError):
        probe.run("/bin/false")


@pytest.mark.parametrize("quota_bytes", [32 * MIB, GIB])
def test_the_probe_runs_the_exact_helpers_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quota_bytes: int
) -> None:
    """`probe` with its slot home on a real file system, scaled down by 64 so its manifests read little: a disk of
    128 MiB with 4 MiB written, a never-written one of 64 MiB, a margin of 64 MiB, a container of 96 MiB for `dst` and
    one of 32 MiB for `quota`, and the copyfile double in place of libSystem. Every check holds, the disk keeps its
    holes, the never-written disk stays without data, and the quota stops the copy before its first file. A quota
    volume that holds everything (1 GiB) is no stop: that check, and so the probe, fails."""
    monkeypatch.setattr(unquota, "MARGIN_BYTES", 64 * MIB)
    image = probe.Image(tmp_path)
    for path in (image.src, image.dst, image.quota):
        path.mkdir()
    image.device, image.container = "disk7", "disk8"
    commands: list[tuple[str, ...]] = []

    def run(*argv: str) -> str:
        commands.append(argv)
        return ""

    monkeypatch.setattr(probe, "run", run)
    monkeypatch.setattr(unquota, "DARWIN", Posix())

    def used(root: Path) -> int:
        return sum(os.lstat(os.path.join(top, n)).st_blocks * 512 for top, _, names in os.walk(root) for n in names)

    def free(path: str) -> int:
        if Path(path) == image.quota:
            return quota_bytes - used(image.quota)
        return 96 * MIB - used(image.dst)

    monkeypatch.setattr(unquota, "free_bytes", free)
    result = probe.probe(image, disk_mib=128, blank_mib=64)
    if result["disk"]["allocated"] >= 64 * MIB:
        pytest.skip("this file system keeps no holes")
    if quota_bytes >= GIB:
        assert result["guard"] == "no stop"
        assert [name for name, held in result["checks"].items() if not held] == ["space_guard"]
        assert result["ok"] is False
        return
    assert result["checks"] == dict.fromkeys(result["checks"], True)
    assert result["ok"] is True
    assert result["guard"] == "space"
    assert result["copy"]["blank_allocated"] == 0
    assert [call[0] for call in commands] == ["/usr/bin/xattr", "/bin/chmod", "/usr/bin/chflags"]
