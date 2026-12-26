"""The state of a runner device before and after a VM, compared (rule E-96, amendment of 2026-12-26: a runner device
looks the same after every VM; docs/platform/runbooks/device-state.md).

`record` reads the device and prints one JSON object; it writes nothing, starts only read-only system programs and is
fed to the device's Python through standard input, so it is never installed there. `compare BEFORE AFTER` runs anywhere:
it prints every difference and ends with 1 when there is one, 0 when there is none and 2 when a record is unusable (a
part that could not be read is an error, never "no difference").

What is recorded:

- `volumes`: the bytes in use of every APFS volume and the free bytes of every container;
- `entries`: every directory entry down to `DEPTH` levels below each root (`default_roots`; `DEPTHS` where the instances
  lie deeper) with its kind, its allocated bytes (a directory with everything below it, a hard link once) and the number
  of entries below it, so an empty directory or file left further down counts as well;
- `processes`: how many processes run per account and program (no arguments: they may hold content), without the reading
  itself: this process, the ones it descends from and the ones it starts;
- `accounts` and `mounts`;
- `hub`: what the hub holds for the device, read at the hub at the same moment and passed in (`name=number,...`).

`--drift-mib` lets the bytes of a volume differ by that much, for what macOS itself writes meanwhile; the default is 0,
the figure used is printed, and it never applies to a directory entry, a process, an account, a mount or a figure of
the hub. Standard library only, for the Python 3.9 of the Command Line Tools.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import pwd
import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

MIB = 1024 * 1024
DEPTH = 2
RUNNER_ACCOUNT = "agentrunner"
HOME_ROOTS = (".lima", ".local/share/agent-runner")
"""Below the home of the runner's account, which the device's account database names (`default_roots`)."""
ROOTS = ("/private/var/agent-workvm", "/private/var/agent-workvm.quota")
DEPTHS = {"/private/var/agent-workvm": 3}
"""The slots' instances lie at `<root>/<account>/lima/<instance>`: each one is listed by its name."""
PARTS = ("volumes", "entries", "processes", "accounts", "mounts", "hub")
VOLUMES = ("/usr/sbin/diskutil", "apfs", "list", "-plist")
PROCESSES = ("/bin/ps", "-axo", "pid=,ppid=,user=,comm=")
ACCOUNTS = ("/usr/bin/dscl", ".", "-list", "/Users")
MOUNTS = ("/sbin/mount",)
Run = Callable[[Sequence[str]], bytes]


def system(argv: Sequence[str]) -> bytes:
    """The output of one read-only system program; a failure ends the record."""
    return subprocess.run(list(argv), check=True, capture_output=True, timeout=60).stdout


def default_roots() -> list[str]:
    """The runner's own directories; a device without the runner's account ends the record with an error."""
    home = pwd.getpwnam(RUNNER_ACCOUNT).pw_dir
    return [*(os.path.join(home, below) for below in HOME_ROOTS), *ROOTS]


def allocated(path: str, seen: set[tuple[int, int]]) -> tuple[int, int]:
    """The allocated bytes of `path` and everything below it, no symbolic link followed, and how many entries lie below
    it; `seen` counts the bytes of a hard link once, its names each."""
    found = os.lstat(path)
    key = (found.st_dev, found.st_ino)
    total = 0 if key in seen else found.st_blocks * 512
    seen.add(key)
    count = 0
    if stat.S_ISDIR(found.st_mode):
        for name in sorted(os.listdir(path)):
            size, below = allocated(os.path.join(path, name), seen)
            total += size
            count += 1 + below
    return total, count


def kind(mode: int) -> str:
    if stat.S_ISDIR(mode):
        return "directory"
    if stat.S_ISLNK(mode):
        return "link"
    return "file" if stat.S_ISREG(mode) else "other"


def entries(root: str, depth: int = DEPTH) -> dict[str, dict[str, Any]]:
    """Every entry down to `depth` levels below `root` and `root` itself; empty when `root` does not exist."""
    if not os.path.lexists(root):
        return {}
    mode = os.lstat(root).st_mode
    size, below = allocated(root, set())
    found = {root: {"kind": kind(mode), "bytes": size, "below": below}}
    if depth > 0 and stat.S_ISDIR(mode):
        for name in sorted(os.listdir(root)):
            found.update(entries(os.path.join(root, name), depth - 1))
    return found


def volumes(plist: bytes) -> dict[str, int]:
    """The bytes in use per volume and the free bytes per container of `diskutil apfs list -plist`."""
    found: dict[str, int] = {}
    for container in plistlib.loads(plist)["Containers"]:
        reference = container["ContainerReference"]
        found[f"{reference} free"] = int(container["CapacityFree"])
        for volume in container["Volumes"]:
            found[f"{reference} {volume['Name']}"] = int(volume["CapacityInUse"])
    return found


def processes(text: str, own: int) -> dict[str, int]:
    """How many processes run per `account program`, without those of the reading itself: the process `own`, the ones it
    descends from (the sign-in) below the first process, and the ones it started."""
    rows = [(*line.split(None, 3), "")[:4] for line in text.splitlines() if line.strip()]
    parents = {int(row[0]): int(row[1]) for row in rows}
    reading, pid = set(), own
    while pid > 1 and pid not in reading:
        reading.add(pid)
        pid = parents.get(pid, 0)
    found: dict[str, int] = {}
    for row in rows:
        if int(row[0]) in reading or int(row[1]) == own:
            continue
        name = f"{row[2]} {os.path.basename(row[3].strip()).lstrip('-')}"
        found[name] = found.get(name, 0) + 1
    return found


def hub_figures(text: str) -> dict[str, int]:
    """The figures of the hub from `name=number,...`; an empty text or a figure without a number is refused."""
    found: dict[str, int] = {}
    for item in text.strip().split(","):
        name, _, value = item.partition("=")
        if not name or name in found:
            raise ValueError(text)
        found[name] = int(value)
    return found


def record(roots: Sequence[str], hub: dict[str, int], run: Run = system, own: int | None = None) -> dict[str, Any]:
    """The state of this device (module docstring); `own` is the process that reads, this one by default."""
    listed: dict[str, dict[str, Any]] = {}
    for root in roots:
        listed.update(entries(root, DEPTHS.get(root, DEPTH)))
    return {
        "roots": list(roots),
        "volumes": volumes(run(VOLUMES)),
        "entries": listed,
        "processes": processes(run(PROCESSES).decode("utf-8", "replace"), os.getpid() if own is None else own),
        "accounts": sorted(run(ACCOUNTS).decode("utf-8", "replace").split()),
        "mounts": sorted(run(MOUNTS).decode("utf-8", "replace").splitlines()),
        "hub": hub,
    }


class Unusable(ValueError):
    """A record that lacks a part or was taken of other roots: nothing can be said about the device."""


def _changes(part: str, before: dict[str, Any], after: dict[str, Any], drift: int = 0) -> list[str]:
    lines = []
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        if isinstance(old, int) and isinstance(new, int):
            if abs(new - old) <= drift:
                continue
            lines.append(f"{part} {name}: {old} -> {new} ({new - old:+d})")
        else:
            lines.append(f"{part} {name}: {'absent' if old is None else old} -> {'absent' if new is None else new}")
    return lines


def differences(before: dict[str, Any], after: dict[str, Any], drift_mib: int = 0) -> list[str]:
    """Every difference of two records, one line each; `drift_mib` only for the bytes of the volumes."""
    for part in ("roots", *PARTS):
        if part not in before or part not in after:
            raise Unusable(f"a record has no {part}")
    if before["roots"] != after["roots"]:
        raise Unusable("the records were taken of different roots")
    lines = _changes("volume", before["volumes"], after["volumes"], drift_mib * MIB)
    lines += _changes("entry", before["entries"], after["entries"])
    lines += _changes("process", before["processes"], after["processes"])
    for part in ("accounts", "mounts"):
        old, new = dict.fromkeys(before[part], "present"), dict.fromkeys(after[part], "present")
        lines += _changes(part.rstrip("s"), old, new)
    return lines + _changes("hub", before["hub"], after["hub"])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record the state of a runner device, or compare two records.")
    commands = parser.add_subparsers(dest="command", required=True)
    taking = commands.add_parser("record")
    taking.add_argument("--hub", type=hub_figures, required=True, metavar="NAME=NUMBER,...")
    taking.add_argument("--root", action="append", help="a directory to list (default: the runner's own)")
    comparing = commands.add_parser("compare")
    comparing.add_argument("before", type=Path)
    comparing.add_argument("after", type=Path)
    comparing.add_argument("--drift-mib", type=int, default=0)
    args = parser.parse_args(argv)
    if args.command == "record":
        found = record(args.root or default_roots(), args.hub)
        print(json.dumps(found, indent=1, sort_keys=True))
        return 0
    try:
        lines = differences(json.loads(args.before.read_text()), json.loads(args.after.read_text()), args.drift_mib)
    except ValueError as error:
        print(f"device_state unusable: {error}", file=sys.stderr)
        return 2
    for line in lines:
        print(line)
    print(f"device_state differences={len(lines)} drift_mib={args.drift_mib}")
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main())
