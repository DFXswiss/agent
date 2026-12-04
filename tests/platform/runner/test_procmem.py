"""U-RUN process memory (2026-12-04): the daemon reads what it costs its device now, without a fork, for its metric,
its alert and its check of itself - the physical footprint on macOS, the resident size on Linux."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from typing import Any

from agent_runner import procmem


class Library:
    """The C library of macOS as far as `procmem.footprint_bytes` uses it: `proc_pid_rusage` fills
    `struct rusage_info_v0`."""

    def __init__(self, footprint: int, answer: int = 0) -> None:
        self.calls: list[tuple[int, int]] = []

        def proc_pid_rusage(pid: int, flavor: int, buffer: Any) -> int:
            self.calls.append((pid, flavor))
            buffer._obj.ri_phys_footprint = footprint
            buffer._obj.ri_resident_size = footprint // 2  # what the footprint is not
            return answer

        self.proc_pid_rusage = proc_pid_rusage

    def __call__(self) -> Library:
        return self


def test_the_memory_of_this_process_is_read_in_bytes() -> None:
    """macOS (the runner's CI runs there too): the footprint of the real libproc; Linux: `/proc/self/statm`. This test
    process holds more than 1 MiB, and memory it touches counts at once."""
    found = procmem.memory_bytes()
    assert found is not None
    assert found > 1024 * 1024
    assert (procmem.footprint_bytes() is not None) == (sys.platform == "darwin")
    assert (procmem.statm_bytes() is not None) == sys.platform.startswith("linux")
    a_block = bytearray(64 * 1024 * 1024)
    for at in range(0, len(a_block), 4096):
        a_block[at] = 1
    grown = procmem.memory_bytes()
    assert grown is not None
    assert grown >= found + 32 * 1024 * 1024
    del a_block


def test_macos_reports_the_physical_footprint_not_the_resident_size(tmp_path: Path) -> None:
    library = Library(footprint=6227702579)
    assert procmem.memory_bytes(library, str(tmp_path / "missing")) == 6227702579
    assert library.calls == [(os.getpid(), procmem.RUSAGE_INFO_V0)]
    assert ctypes.sizeof(procmem.RusageInfo) == 96  # struct rusage_info_v0 of <sys/resource.h>
    statm = tmp_path / "statm"
    statm.write_text("250000 12345 800 1 0 9000 0\n", encoding="ascii")
    assert procmem.memory_bytes(library, str(statm)) == 6227702579  # the footprint wins where it is known


def test_without_libproc_the_resident_pages_of_statm_count(tmp_path: Path) -> None:
    def absent() -> Any:
        raise OSError("no such library")

    statm = tmp_path / "statm"
    statm.write_text("250000 12345 800 1 0 9000 0\n", encoding="ascii")
    assert procmem.statm_bytes(str(statm), lambda: 16384) == 12345 * 16384
    assert procmem.memory_bytes(absent, str(statm), lambda: 4096) == 12345 * 4096
    refused = Library(footprint=5, answer=-1)  # the call answered an error
    assert procmem.footprint_bytes(refused) is None
    assert procmem.memory_bytes(refused, str(statm), lambda: 4096) == 12345 * 4096


def test_neither_answer_is_no_value(tmp_path: Path) -> None:
    def absent() -> Any:
        raise OSError("no such library")

    assert procmem.memory_bytes(absent, str(tmp_path / "missing")) is None
    short = tmp_path / "short"
    short.write_text("250000\n", encoding="ascii")
    assert procmem.statm_bytes(str(short)) is None
    garbled = tmp_path / "garbled"
    garbled.write_text("a b c\n", encoding="ascii")
    assert procmem.statm_bytes(str(garbled)) is None
