"""U-RUN resident memory (2026-12-04): the daemon reads what it holds now, without a fork, for its metric, its alert
and its check of itself."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from agent_runner import resident, threads


class Library:
    """The C library of macOS as far as `threads.task_info` uses it: `proc_pidinfo` fills `struct proc_taskinfo`."""

    def __init__(self, resident_size: int, answer: int | None = None) -> None:
        def proc_pidinfo(pid: int, flavor: int, arg: int, buffer: Any, size: int) -> int:
            assert (pid, flavor, arg) == (os.getpid(), threads.PROC_PIDTASKINFO, 0)
            buffer._obj.pti_resident_size = resident_size
            return size if answer is None else answer

        self.proc_pidinfo = proc_pidinfo

    def __call__(self) -> Library:
        return self


def test_the_resident_memory_of_this_process_is_read_in_bytes() -> None:
    """Linux: `/proc/self/statm`; macOS: libproc. Both are this process, which holds more than 1 MiB and less than its
    peak plus a margin."""
    found = resident.resident_bytes()
    assert found is not None
    assert found > 1024 * 1024
    assert (resident.statm_bytes() is not None) == sys.platform.startswith("linux")
    a_block = bytearray(64 * 1024 * 1024)  # touched pages count at once
    for at in range(0, len(a_block), 4096):
        a_block[at] = 1
    grown = resident.resident_bytes()
    assert grown is not None
    assert grown >= found + 32 * 1024 * 1024
    del a_block


def test_statm_counts_resident_pages_times_the_page_size(tmp_path: Path) -> None:
    statm = tmp_path / "statm"
    statm.write_text("250000 12345 800 1 0 9000 0\n", encoding="ascii")
    assert resident.statm_bytes(str(statm), lambda: 16384) == 12345 * 16384
    assert resident.resident_bytes(str(statm), Library(1), lambda: 4096) == 12345 * 4096  # statm first


def test_unreadable_statm_is_no_value(tmp_path: Path) -> None:
    assert resident.statm_bytes(str(tmp_path / "missing")) is None
    short = tmp_path / "short"
    short.write_text("250000\n", encoding="ascii")
    assert resident.statm_bytes(str(short)) is None
    garbled = tmp_path / "garbled"
    garbled.write_text("a b c\n", encoding="ascii")
    assert resident.statm_bytes(str(garbled)) is None


def test_without_proc_the_value_comes_from_libproc(tmp_path: Path) -> None:
    """macOS has no `/proc`: `pti_resident_size` of `proc_pidinfo(getpid(), PROC_PIDTASKINFO)`."""
    missing = str(tmp_path / "missing")
    assert resident.resident_bytes(missing, Library(6227702579)) == 6227702579


def test_without_proc_and_libproc_there_is_no_value(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing")
    assert resident.resident_bytes(missing, Library(5, answer=0)) is None  # a refused or short answer

    def absent() -> Any:
        raise OSError("no such library")

    assert resident.resident_bytes(missing, absent) is None
    assert threads.task_info(absent) is None
