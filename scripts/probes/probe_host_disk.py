#!/usr/bin/env python3
"""Which way of writing to a file stands still on a runner device (macOS) while `launchd` calls `sync()`.

The counterpart of `scripts/measure_vm_disk.py` on the device below the VMs. An operator runs it by hand as root; it is
part of no release and starts nothing that stays:

    sudo python3 probe_host_disk.py --directory /private/var/agent-workvm --seconds 600 --out /tmp/host-disk.json

A work VM's disk is a sparse file of 15 GiB per core that Virtualization writes through the page cache of macOS (Lima's
`DiskImageCachingModeCached`). Each way below has a file of its own and writes 16 KiB over blocks written before, every
5 ms, without a flush, as the VM's write-through disk does:

- `cached_small`: 64 MiB through the page cache.
- `cached_large`: a sparse file of `--gib`, `--resident` MiB of it in the page cache, through the page cache - the
  VM's disk as it is.
- `direct_large`: the same with `F_NOCACHE`, as `DiskImageCachingModeUncached` would write.
- `direct_small`: 64 MiB with `F_NOCACHE`.

`fs_usage` names every `sync` of the device with its duration and the process that called it. What decides:

- only the cached ways stand still: the page cache is the cause, and a disk attached without it repairs it;
- all ways stand still together: the whole APFS container does, and only another disk or fewer dirty pages help;
- `cached_large` stands still and `cached_small` does not: the size of the disk file is the cause.

It writes at most `4 * --resident` MiB and removes its files at its end, also when it is interrupted. It calls no
`sync` itself.
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import json
import mmap
import multiprocessing
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

BLOCK = 16384
MIB = 1024**2
NOCACHE = 48
"""`F_NOCACHE` of macOS (fcntl(2)); absent from Python's `fcntl` elsewhere."""
WAYS = ("cached_small", "cached_large", "direct_large", "direct_small")
SYNC = re.compile(r"^(\d\d:\d\d:\d\d\.\d+)\s+(sync)\s+.*?(\d+\.\d+)\s+W?\s*(\S+)\s*$")


def way(name: str, directory: Path, seconds: float, *, size: int, resident: int, out: Path) -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    large = name.endswith("large")
    written = resident if large else 64 * MIB
    path = directory / name
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    block = mmap.mmap(-1, BLOCK)  # page aligned, as direct writes need
    block.write(os.urandom(BLOCK))
    if large:
        os.ftruncate(fd, size)
        os.pwrite(fd, block, size - BLOCK)
    for offset in range(0, written, BLOCK):
        os.pwrite(fd, block, offset)
    if name.startswith("direct"):
        os.fsync(fd)
        fcntl.fcntl(fd, NOCACHE, 1)
    values = []
    until = time.time() + seconds
    offset = 0
    while time.time() < until:
        began, clock = time.time(), time.perf_counter()
        os.pwrite(fd, block, offset)
        values.append((began, (time.perf_counter() - clock) * 1000))
        offset = (offset + BLOCK) % written
        time.sleep(0.005)
    os.close(fd)
    out.write_text(json.dumps(values), encoding="utf-8")


def day(moment: float) -> str:
    return datetime.datetime.fromtimestamp(moment, datetime.UTC).strftime("%H:%M:%S.%f")[:-3]


def figures(values: list[list[float]]) -> dict[str, Any]:
    times = sorted(value for _, value in values)
    return {
        "count": len(times),
        "p50_ms": round(times[len(times) // 2], 3),
        "p99_ms": round(times[int(len(times) * 0.99)], 3),
        "max_ms": round(times[-1], 1),
        "over_50": sum(1 for value in times if value > 50),
        "over_100": sum(1 for value in times if value > 100),
        "slow": [[day(began), round(value, 1)] for began, value in values if value > 20],
    }


def syncs(path: Path) -> list[dict[str, Any]]:
    """The `sync` calls `fs_usage -w` saw: local time of their end, seconds, process."""
    found = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = SYNC.match(line)
        if match:
            found.append({"ended_local": match[1], "seconds": float(match[3]), "by": match[4]})
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--directory", type=Path, required=True, help="a directory on the volume of the VM disks")
    parser.add_argument("--seconds", type=float, default=600)
    parser.add_argument("--gib", type=int, default=30, help="the size of the large files (sparse)")
    parser.add_argument("--resident", type=int, default=768, help="MiB written into each large file")
    parser.add_argument("--out", type=Path, required=True)
    options = parser.parse_args()
    if platform.system() != "Darwin" or os.geteuid() != 0:
        parser.error("run it as root on macOS")
    if shutil.disk_usage(options.directory).free < 20 * 1024**3:
        parser.error("less than 20 GiB free")
    directory = Path(tempfile.mkdtemp(prefix="disk-probe-", dir=options.directory))
    usage = None
    try:
        workers = [
            multiprocessing.Process(
                target=way,
                args=(name, directory, options.seconds),
                kwargs={
                    "size": options.gib * 1024**3,
                    "resident": options.resident * MIB,
                    "out": directory / f"{name}.json",
                },
            )
            for name in WAYS
        ]
        with (directory / "usage").open("wb") as file:
            usage = subprocess.Popen(["/usr/bin/fs_usage", "-w", "-f", "filesys"], stdout=subprocess.PIPE)
            keep = subprocess.Popen(
                ["/usr/bin/grep", "--line-buffered", "-E", " sync  "], stdin=usage.stdout, stdout=file
            )
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join()
            usage.send_signal(signal.SIGINT)
            usage.wait(timeout=30)
            keep.wait(timeout=30)
        report: dict[str, Any] = {
            "machine": subprocess.run(
                ["/usr/sbin/sysctl", "-n", "hw.model", "hw.ncpu", "hw.memsize", "kern.osproductversion"],
                capture_output=True, text=True, check=False,
            ).stdout.split(),
            "utc_offset_s": time.localtime().tm_gmtoff,
            "vms": subprocess.run(
                ["/usr/bin/pgrep", "-f", "com.apple.Virtualization.VirtualMachine"],
                capture_output=True, text=True, check=False,
            ).stdout.count("\n"),
            "syncs": syncs(directory / "usage"),
        }  # fmt: skip
        for name in WAYS:
            report[name] = figures(json.loads((directory / f"{name}.json").read_text(encoding="utf-8")))
        options.out.write_text(json.dumps(report, indent=1), encoding="utf-8")
        print(json.dumps(report, indent=1))
    finally:
        for child in multiprocessing.active_children():
            child.terminate()
            child.join()
        if usage is not None and usage.poll() is None:
            usage.kill()
        shutil.rmtree(directory, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
