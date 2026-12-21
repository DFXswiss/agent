"""Probe: the copy of `workvm unquota` (#1855) on real APFS, in disposable volumes only (macOS, by hand).

Run on a Mac from the repository root with the runner's Python, as root so owners can differ (not part of any suite):

    sudo .venv/bin/python scripts/probes/probe_unquota_copy.py [--keep]

It never touches a volume it did not make. It creates a sparse disk image of 3 GiB (the host holds only what is
written) in a new temporary directory and attaches it below that directory without Finder and with owners honoured
(`hdiutil attach -nobrowse -owners on -plist`). Before it adds anything it verifies that the volume it mounted is
that image's: its bus is `Disk Image`, and the physical stores of its APFS container are devices the attach itself
reported. Only then it adds two volumes to that container - `dst` without a quota and `quota` with a quota of 256 MiB,
below the copy's margin of 1 GiB - mounts them below the same directory, checks each is that container's, and turns
owners on for each (`mount -u -o owners`). It never names `/var/agent-workvm` or any other path of a device. Whatever
fails, it detaches only the image device it verified (by its device node, `-force` only for that one after a plain
detach failed), removes the image and the temporary directory only when nothing is mounted below it any more, and
leaves everything in place - saying so - when it verified nothing.

In the volume `src` it builds a slot home as a work VM leaves it - a disk of 8 GiB apparent size with 4 MiB written
(larger than the container's free space), a disk of 1 GiB never written (one hole, it must stay without data), a
dense file, an empty file, a hard link, a symbolic link, an extended
attribute, an ACL, a hidden flag, a directory of mode 0500 with a time of its own and, as root, an owner other than
root - and then runs the exact helpers of `agent_runner.workvm.unquota`:

1. `scan` of `src`: nothing it cannot carry (macOS's own root entries, such as `.fseventsd`, may or may not exist);
2. `copy` to `dst` with `Darwin` and `free_bytes`, recording the container's free space before every file: the copy
   never holds more than the source's allocated bytes plus slack, the disk keeps its holes (`st_blocks`), and the
   `manifest` of both trees is equal (content, owner, mode, flags, times, attributes, ACL, links);
3. the root of `dst`: every entry it had before is still there with the same inode, and besides `wvm00` only entries
   of `SYSTEM_ENTRIES` appeared (macOS may create them at any time);
4. `copy` of the same tree to `quota`, whose 256 MiB cannot hold a file and the margin (`MARGIN_BYTES`): it stops
   with `space` before the first file, and the source's manifest is unchanged.

It prints one JSON object with every figure and `"ok"`, and exits 0 only when every check holds (`--keep` leaves the
image attached for a look).
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from agent_runner.errors import RunnerError
from agent_runner.workvm import unquota

MIB = 2**20
HDIUTIL = "/usr/bin/hdiutil"
DISKUTIL = "/usr/sbin/diskutil"
MOUNT = "/sbin/mount"


class Refused(Exception):
    """A fact of the disposable image does not hold: nothing more is done with it."""


def run(*argv: str) -> str:
    return subprocess.run(list(argv), check=True, capture_output=True, text=True).stdout


def plist(*argv: str) -> dict[str, Any]:
    data = plistlib.loads(run(*argv).encode())
    if not isinstance(data, dict):
        raise Refused(f"no plist dictionary from {argv[:2]}")
    return data


def same(left: str | Path, right: str | Path) -> bool:
    return Path(left).resolve() == Path(right).resolve()


class Image:
    """The probe's disk image and its volumes below `base`; `device` is set only once it is verified."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.path = base / "unquota-probe.sparseimage"
        self.src, self.dst, self.quota = base / "src", base / "dst", base / "quota"
        self.entries: set[str] = set()
        """The device nodes the attach reported (`disk7`, `disk7s1`, ...)."""
        self.device: str | None = None
        """The verified whole device of the image (`disk7`): the only one ever detached."""
        self.container = ""

    def attach(self) -> None:
        for path in (self.src, self.dst, self.quota):
            path.mkdir()
        run(HDIUTIL, "create", "-size", "3g", "-fs", "APFS", "-volname", "uqsrc", "-type", "SPARSE", str(self.path))
        attached = plist(
            HDIUTIL, "attach", "-nobrowse", "-owners", "on", "-plist", "-mountpoint", str(self.src), str(self.path)
        )
        for entity in attached.get("system-entities", []):
            entry = entity.get("dev-entry") if isinstance(entity, dict) else None
            if isinstance(entry, str) and entry.startswith("/dev/disk"):
                self.entries.add(entry.removeprefix("/dev/"))
        wholes = sorted(entry for entry in self.entries if re.fullmatch(r"disk\d+", entry))
        if not wholes:
            raise Refused("the attach reported no device")
        self.verify(wholes)

    def verify(self, wholes: list[str]) -> None:
        """The volume at `src` is this image's: bus `Disk Image`, its container's physical stores among the attach's
        devices. Only then `device` names the image's whole device."""
        info = plist(DISKUTIL, "info", "-plist", str(self.src))
        mount, bus, container = info.get("MountPoint"), info.get("BusProtocol"), info.get("APFSContainerReference")
        if not isinstance(mount, str) or not same(mount, self.src):
            raise Refused("src is not mounted where the probe attached it")
        if bus != "Disk Image" or not isinstance(container, str) or not container:
            raise Refused(f"src is no volume of the probe's image (bus {bus!r}, container {container!r})")
        listing = plist(DISKUTIL, "apfs", "list", "-plist")
        found = [c for c in listing.get("Containers", []) if c.get("ContainerReference") == container]
        stores = [s.get("DeviceIdentifier") for c in found for s in c.get("PhysicalStores", [])]
        if len(found) != 1 or not stores or not all(isinstance(s, str) and s in self.entries for s in stores):
            raise Refused(f"the container {container} is not backed by the probe's image ({stores})")
        parents = {re.sub(r"s\d+$", "", str(store)) for store in stores}
        if len(parents) != 1 or not parents <= set(wholes):
            raise Refused(f"the physical stores {stores} are not on one device of the image")
        self.device, self.container = parents.pop(), container

    def add(self) -> None:
        assert self.device is not None
        run(DISKUTIL, "apfs", "addVolume", self.container, "APFS", "uqdst", "-mountpoint", str(self.dst))
        run(
            DISKUTIL,
            "apfs",
            "addVolume",
            self.container,
            "APFS",
            "uqquota",
            "-quota",
            "256m",
            "-mountpoint",
            str(self.quota),
        )
        for path in (self.dst, self.quota):
            info = plist(DISKUTIL, "info", "-plist", str(path))
            mount = info.get("MountPoint")
            if (
                not isinstance(mount, str)
                or not same(mount, path)
                or info.get("APFSContainerReference") != self.container
            ):
                raise Refused(f"{path} is not a volume of the probe's container")
            run(MOUNT, "-u", "-o", "owners", str(path))

    def clean(self, keep: bool) -> str:
        """Detach the verified device, then remove the image and the directory; never anything unverified."""
        if self.device is None:
            return f"nothing verified: left {self.base} as it is"
        if keep:
            return f"kept attached: /dev/{self.device} at {self.base}"
        detach = subprocess.run([HDIUTIL, "detach", f"/dev/{self.device}"], check=False, capture_output=True)
        if detach.returncode != 0:
            subprocess.run([HDIUTIL, "detach", "-force", f"/dev/{self.device}"], check=False, capture_output=True)
        if any(os.path.ismount(path) for path in (self.src, self.dst, self.quota)):
            return f"still mounted: left /dev/{self.device} and {self.base}"
        shutil.rmtree(self.base)
        return "removed"


DISK_MIB = 8192
"""The apparent size of the sparse disk: more than the 3 GiB container holds."""
BLANK_MIB = 1024
"""The apparent size of the disk never written."""


def home(root: Path, as_root: bool, disk_mib: int = DISK_MIB, blank_mib: int = BLANK_MIB) -> Path:
    """A slot home as a work VM leaves it (module docstring); the tests make the two disks smaller."""
    vm = root / "wvm00" / "lima" / "vm"
    vm.mkdir(parents=True)
    disk = vm / "disk"
    with open(disk, "wb") as handle:
        handle.truncate(disk_mib * MIB)
        handle.write(os.urandom(2 * MIB))
        handle.seek((disk_mib - 2) * MIB)
        handle.write(os.urandom(2 * MIB))
    with open(vm / "blank", "wb") as handle:  # a disk never written: one hole, no data
        handle.truncate(blank_mib * MIB)
    (vm / "dense").write_bytes(os.urandom(12 * MIB))
    (vm / "empty").write_bytes(b"")
    (vm / "config.yaml").write_text("cpus: 1\n")
    os.chmod(vm / "config.yaml", 0o640)
    os.link(vm / "config.yaml", vm / "config.hard")
    (vm / "current").symlink_to("disk")
    run("/usr/bin/xattr", "-w", "com.example.probe", "kept", str(vm / "config.yaml"))
    run("/bin/chmod", "+a", "everyone deny delete", str(vm / "config.yaml"))
    run("/usr/bin/chflags", "hidden", str(vm / "config.yaml"))
    if as_root:
        os.chown(root / "wvm00", 602, 601)
        for path in (vm / "disk", vm / "config.yaml", vm / "empty"):
            os.chown(path, 602, 601)
    for path in (disk, vm / "config.yaml", vm):
        os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_000_123_456_789), follow_symlinks=False)
    os.chmod(root / "wvm00" / "lima", 0o500)
    return disk


def inodes(root: Path) -> dict[str, int]:
    return {name: os.lstat(root / name).st_ino for name in os.listdir(root)}


def probe(image: Image, disk_mib: int = DISK_MIB, blank_mib: int = BLANK_MIB) -> dict[str, Any]:
    src, dst, quota = image.src, image.dst, image.quota
    as_root = os.geteuid() == 0
    disk = home(src, as_root, disk_mib, blank_mib)
    result: dict[str, Any] = {"root": as_root, "device": image.device, "container": image.container}
    found = unquota.scan(str(src))
    result["scan"] = {"entries": len(found.entries), "skipped": list(found.skipped), "reasons": list(found.reasons)}
    source_allocated = sum(info.st_blocks * 512 for _, info in found.entries if stat.S_ISREG(info.st_mode))
    free_before = unquota.free_bytes(str(dst))
    result["disk"] = {"apparent": disk.stat().st_size, "allocated": disk.stat().st_blocks * 512}
    result["container_free_before"] = free_before
    lowest = {"free": free_before}

    def free(path: str) -> int:
        now = unquota.free_bytes(path)
        lowest["free"] = min(lowest["free"], now)
        return now

    dst_before = inodes(dst)
    source_manifest = unquota.manifest(str(src), unquota.DARWIN)
    unquota.copy(str(src), str(dst), found.entries, unquota.DARWIN, free)
    lowest["free"] = min(lowest["free"], unquota.free_bytes(str(dst)))
    copied = dst / "wvm00" / "lima" / "vm" / "disk"
    result["copy"] = {
        "peak_bytes": free_before - lowest["free"],
        "source_allocated": source_allocated,
        "disk_allocated": copied.stat().st_blocks * 512,
        "blank_allocated": (copied.parent / "blank").stat().st_blocks * 512,
        "manifest_equal": unquota.manifest(str(dst), unquota.DARWIN) == source_manifest,
        "inflated": unquota.inflated(unquota.allocated(str(src)), unquota.allocated(str(dst))),
    }
    dst_after = inodes(dst)
    result["dst_root"] = {"before": sorted(dst_before), "after": sorted(dst_after)}
    try:
        unquota.copy(str(src), str(quota), found.entries, unquota.DARWIN, unquota.free_bytes)
        result["guard"] = "no stop"
    except RunnerError as error:
        result["guard"] = error.name
    result["guard_files_written"] = sum(len(names) for _, _, names in os.walk(quota / "wvm00"))
    result["source_unchanged"] = unquota.manifest(str(src), unquota.DARWIN) == source_manifest
    checks = {
        "scan_clean": not found.reasons,
        "disk_larger_than_free": result["disk"]["apparent"] > free_before,
        "disk_sparse_kept": result["copy"]["disk_allocated"] <= result["disk"]["allocated"] + unquota.SLACK_BYTES,
        "blank_stays_a_hole": result["copy"]["blank_allocated"] <= unquota.SLACK_BYTES,
        "peak_within_allocated": result["copy"]["peak_bytes"] <= source_allocated + 16 * MIB,
        "manifest_equal": result["copy"]["manifest_equal"],
        "nothing_inflated": result["copy"]["inflated"] == [],
        "system_entries_untouched": all(dst_after.get(name) == ino for name, ino in dst_before.items()),
        "only_system_entries_appeared": all(
            name == "wvm00" or name in unquota.SYSTEM_ENTRIES for name in set(dst_after) - set(dst_before)
        ),
        "space_guard": result["guard"] == "space" and result["guard_files_written"] == 0,
        "source_unchanged": result["source_unchanged"],
    }
    result["checks"] = checks
    result["ok"] = all(checks.values())
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--keep", action="store_true", help="leave the image attached")
    args = parser.parse_args()
    if os.uname().sysname != "Darwin":
        raise SystemExit("refused: macOS only")
    image = Image(Path(tempfile.mkdtemp(prefix="unquota-probe-")).resolve())
    result: dict[str, Any] = {"ok": False}
    try:
        image.attach()
        image.add()
        result = probe(image)
    except (Refused, subprocess.CalledProcessError, OSError, RunnerError) as error:
        result["error"] = f"{type(error).__name__}: {error}"
    finally:
        result["cleanup"] = image.clean(args.keep)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
