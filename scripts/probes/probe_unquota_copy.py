"""Probe: the copy of `workvm unquota` (#1855) on real APFS, in disposable volumes only (macOS, by hand).

Run on a Mac from the repository root with the runner's Python, as root so owners can differ (not part of any suite):

    sudo .venv/bin/python scripts/probes/probe_unquota_copy.py [--keep]

It never touches a volume it did not make: it creates a sparse disk image of 3 GiB (the host holds only what is
written) in a new temporary directory, attaches it without Finder below that directory, adds two more volumes to the
image's own APFS container (`dst` without a quota and `quota` with a quota of 8 MiB) mounted below the same directory,
and refuses to go on when any mount point or the container is not that image's. It never names `/var/agent-workvm` or
any other path of a device.

In the volume `src` it builds a slot home as a work VM leaves it - a disk of 8 GiB apparent size with 4 MiB written
(larger than the container's free space), a dense file, a hard link, a symbolic link, an extended attribute, an ACL, a
hidden flag, a directory of mode 0500 with a time of its own and, as root, an owner other than root - and then runs
the exact helpers of `agent_runner.workvm.unquota`:

1. `scan` of `src`: nothing it cannot carry, the volume's own `.fseventsd` named as skipped;
2. `copy` to `dst` with `Darwin` and `free_bytes`, recording the container's free space before every file: the copy
   never holds more than the source's allocated bytes plus slack, the disk keeps its holes (`st_blocks`), and the
   `manifest` of both trees is equal (content, owner, mode, flags, times, attributes, ACL, links);
3. the root of `dst` keeps exactly the entries macOS made there (`SYSTEM_ENTRIES`), none written into or over;
4. `copy` of the same tree to `quota`, whose 8 MiB cannot hold a file and the margin (`MARGIN_BYTES`): it stops with
   `space` before the first file, and the source's manifest is unchanged.

It prints one JSON object with every figure and `"ok"`, exits 0 only when every check holds, and detaches and
removes the image (`--keep` leaves it attached for a look).
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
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


def run(*argv: str) -> str:
    return subprocess.run(list(argv), check=True, capture_output=True, text=True).stdout


def plist(*argv: str) -> dict[str, Any]:
    data = plistlib.loads(run(*argv).encode())
    assert isinstance(data, dict)
    return data


def container_of(mount: Path) -> str:
    found = plist(DISKUTIL, "info", "-plist", str(mount)).get("APFSContainerReference")
    if not isinstance(found, str) or not found:
        raise SystemExit(f"refused: no APFS container behind {mount}")
    return found


def mounted_at(mount: Path) -> bool:
    found = plist(DISKUTIL, "info", "-plist", str(mount)).get("MountPoint")
    return isinstance(found, str) and Path(found).resolve() == mount.resolve()


def volumes(base: Path) -> tuple[Path, Path, Path, str]:
    """The image and its three volumes below `base`; refuses anything that is not that image's."""
    image = base / "unquota-probe.sparseimage"
    src, dst, quota = base / "src", base / "dst", base / "quota"
    for path in (src, dst, quota):
        path.mkdir()
    run(HDIUTIL, "create", "-size", "3g", "-fs", "APFS", "-volname", "uqsrc", "-type", "SPARSE", str(image))
    run(HDIUTIL, "attach", "-nobrowse", "-mountpoint", str(src), str(image))
    container = container_of(src)
    run(DISKUTIL, "apfs", "addVolume", container, "APFS", "uqdst", "-mountpoint", str(dst))
    run(DISKUTIL, "apfs", "addVolume", container, "APFS", "uqquota", "-quota", "8m", "-mountpoint", str(quota))
    for path in (src, dst, quota):
        if not mounted_at(path) or container_of(path) != container:
            raise SystemExit(f"refused: {path} is not a volume of the probe's own image")
    return src, dst, quota, container


def home(root: Path, as_root: bool) -> Path:
    """A slot home as a work VM leaves it (module docstring)."""
    vm = root / "wvm00" / "lima" / "vm"
    vm.mkdir(parents=True)
    disk = vm / "disk"
    with open(disk, "wb") as handle:
        handle.truncate(8192 * MIB)
        handle.write(os.urandom(2 * MIB))
        handle.seek(8190 * MIB)
        handle.write(os.urandom(2 * MIB))
    (vm / "dense").write_bytes(os.urandom(12 * MIB))
    (vm / "config.yaml").write_text("cpus: 1\n")
    os.chmod(vm / "config.yaml", 0o640)
    os.link(vm / "config.yaml", vm / "config.hard")
    (vm / "current").symlink_to("disk")
    run("/usr/bin/xattr", "-w", "com.example.probe", "kept", str(vm / "config.yaml"))
    run("/bin/chmod", "+a", "everyone deny delete", str(vm / "config.yaml"))
    run("/usr/bin/chflags", "hidden", str(vm / "config.yaml"))
    if as_root:
        os.chown(root / "wvm00", 602, 601)
        for path in (vm / "disk", vm / "config.yaml"):
            os.chown(path, 602, 601)
    for path in (disk, vm / "config.yaml", vm):
        os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_000_123_456_789), follow_symlinks=False)
    os.chmod(root / "wvm00" / "lima", 0o500)
    return disk


def probe(base: Path) -> dict[str, Any]:
    src, dst, quota, _ = volumes(base)
    as_root = os.geteuid() == 0
    disk = home(src, as_root)
    result: dict[str, Any] = {"root": as_root}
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

    dst_root_before = sorted(os.listdir(dst))
    source_manifest = unquota.manifest(str(src), unquota.DARWIN)
    unquota.copy(str(src), str(dst), found.entries, unquota.DARWIN, free)
    lowest["free"] = min(lowest["free"], unquota.free_bytes(str(dst)))
    copied = dst / "wvm00" / "lima" / "vm" / "disk"
    result["copy"] = {
        "peak_bytes": free_before - lowest["free"],
        "source_allocated": source_allocated,
        "disk_allocated": copied.stat().st_blocks * 512,
        "manifest_equal": unquota.manifest(str(dst), unquota.DARWIN) == source_manifest,
        "inflated": unquota.inflated(unquota.allocated(str(src)), unquota.allocated(str(dst))),
    }
    dst_root_after = sorted(os.listdir(dst))
    result["dst_root"] = {"before": dst_root_before, "after": dst_root_after}
    try:
        unquota.copy(str(src), str(quota), found.entries, unquota.DARWIN, unquota.free_bytes)
        result["guard"] = "no stop"
    except RunnerError as error:
        result["guard"] = error.name
    result["guard_files_written"] = sum(len(names) for _, _, names in os.walk(quota / "wvm00"))
    result["source_unchanged"] = unquota.manifest(str(src), unquota.DARWIN) == source_manifest
    checks = {
        "scan_clean": not found.reasons and ".fseventsd" in found.skipped,
        "disk_larger_than_free": result["disk"]["apparent"] > free_before,
        "disk_sparse_kept": result["copy"]["disk_allocated"] <= result["disk"]["allocated"] + unquota.SLACK_BYTES,
        "peak_within_allocated": result["copy"]["peak_bytes"] <= source_allocated + 16 * MIB,
        "manifest_equal": result["copy"]["manifest_equal"],
        "nothing_inflated": result["copy"]["inflated"] == [],
        "system_entries_untouched": [n for n in dst_root_after if n != "wvm00"] == dst_root_before,
        "space_guard": result["guard"] == "space" and result["guard_files_written"] == 0,
        "source_unchanged": result["source_unchanged"],
    }
    result["checks"] = checks
    result["ok"] = all(checks.values())
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--keep", action="store_true", help="leave the image attached")
    args = parser.parse_args()
    if os.uname().sysname != "Darwin":
        raise SystemExit("refused: macOS only")
    base = Path(tempfile.mkdtemp(prefix="unquota-probe-")).resolve()
    try:
        result = probe(base)
    finally:
        if not args.keep:
            subprocess.run([HDIUTIL, "detach", "-force", str(base / "src")], check=False, capture_output=True)
            (base / "unquota-probe.sparseimage").unlink(missing_ok=True)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
