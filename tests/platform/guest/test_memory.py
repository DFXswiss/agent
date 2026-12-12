"""U-GST-memory (HOT-55): ``agent_guest/memory.py`` (trimmer, service memory); the scanner keeps no file contents."""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import sys
import threading
from pathlib import Path

import pytest

from agent_guest import memory, routing
from agent_guest.control import ControlContext
from agent_guest.scanner import WorkspaceScanner

SID = "01a1ee56-5e00-7003-8f1b-340691d99f03"

# -- trimmer ------------------------------------------------------------------------------------------------------


def test_the_trimmer_calls_trim_until_it_is_stopped() -> None:
    called = threading.Event()
    calls: list[int] = []

    def trim() -> None:
        calls.append(1)
        called.set()

    trimmer = memory.Trimmer(trim, seconds=0.01).start()
    assert trimmer.start() is trimmer  # a second start keeps the one thread
    assert called.wait(5)
    trimmer.stop()
    assert trimmer.thread is not None
    assert not trimmer.thread.is_alive()
    count = len(calls)
    trimmer.stopped.wait(0.05)
    assert len(calls) == count


def test_a_trimmer_without_trim_starts_no_thread() -> None:
    trimmer = memory.Trimmer(None).start()
    assert trimmer.thread is None
    trimmer.stop()


def test_a_failing_trim_ends_the_loop_with_a_line(capsys: pytest.CaptureFixture[str]) -> None:
    def broken() -> None:
        raise RuntimeError("no")

    trimmer = memory.Trimmer(broken, seconds=0.01).start()
    assert trimmer.thread is not None
    trimmer.thread.join(5)
    assert not trimmer.thread.is_alive()
    assert "agent-guest: malloc_trim failed" in capsys.readouterr().err
    trimmer.stop()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="glibc's malloc_trim")
def test_the_libc_trim_runs_on_linux() -> None:
    trim = memory._libc_trim()
    assert trim is not None
    trim()
    started = memory.start_trimmer(seconds=3600)
    assert started.thread is not None
    assert started.thread.is_alive()
    started.stop()


def test_no_trim_without_a_c_library(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ctypes.util, "find_library", lambda name: None)
    assert memory._libc_trim() is None


def test_no_trim_when_the_library_cannot_be_loaded_or_has_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ctypes.util, "find_library", lambda name: "libc-of-the-test")

    def refuse(name: str) -> object:
        raise OSError(name)

    monkeypatch.setattr(ctypes, "CDLL", refuse)
    assert memory._libc_trim() is None

    class Other:
        """A C library without ``malloc_trim`` (musl, macOS)."""

    monkeypatch.setattr(ctypes, "CDLL", lambda name: Other())
    assert memory._libc_trim() is None


# -- service memory -----------------------------------------------------------------------------------------------


def status(proc: Path, pid: int, text: str) -> None:
    (proc / str(pid)).mkdir(parents=True)
    (proc / str(pid) / "status").write_text(text, encoding="ascii")


def test_process_memory_reads_rss_and_threads(tmp_path: Path) -> None:
    status(tmp_path, 10, "Name:\tpython3\nVmRSS:\t   25600 kB\nThreads:\t7\n")
    status(tmp_path, 11, "Name:\tzombie\nThreads:\t1\n")
    status(tmp_path, 12, "Name:\tbroken\nVmRSS:\t1 kB\nThreads:\tmany\n")
    status(tmp_path, 13, "VmRSS:\t1 MB\nThreads:\t2\n")
    assert memory.process_memory(str(tmp_path), 10) == (25600 * 1024, 7)
    assert memory.process_memory(str(tmp_path), 11) == (0, 1)
    assert memory.process_memory(str(tmp_path), 12) is None
    assert memory.process_memory(str(tmp_path), 13) == (0, 2)
    assert memory.process_memory(str(tmp_path), 99) is None


def test_service_memory_sums_the_processes_of_each_unit(tmp_path: Path) -> None:
    proc, cgroup = tmp_path / "proc", tmp_path / "cgroup"
    status(proc, 100, "VmRSS:\t1000 kB\nThreads:\t3\n")
    status(proc, 101, "VmRSS:\t24 kB\nThreads:\t1\n")
    unit = cgroup / memory.UNIT_SLICE / "agent-guest-control.service"
    unit.mkdir(parents=True)
    # a process that ended meanwhile (no status) and a malformed line count nothing
    (unit / "cgroup.procs").write_text("100\n101\n102\nx\n", encoding="ascii")
    assert memory.service_memory(str(cgroup), str(proc)) == {"control": {"rss_bytes": 1024 * 1024, "threads": 4}}
    api = cgroup / memory.UNIT_SLICE / "agent-guest-api.service"
    api.mkdir(parents=True)
    (api / "cgroup.procs").write_text("", encoding="ascii")
    assert memory.service_memory(str(cgroup), str(proc))["api"] == {"rss_bytes": 0, "threads": 0}
    assert memory.service_memory(str(tmp_path / "none"), str(proc)) == {}


@pytest.mark.skipif(not os.path.exists("/proc/self/status"), reason="procfs")
def test_process_memory_of_this_process() -> None:
    found = memory.process_memory("/proc", os.getpid())
    assert found is not None
    assert found[0] > 0
    assert found[1] >= 1


def test_large_bodies_wait_for_the_parse_gate_but_hook_bodies_never_do() -> None:
    """Model bodies above ``LARGE_JSON`` take one of ``LARGE_PARSES`` slots; a hook body (``gated=False``) is parsed
    at once even while every slot is taken, so its decision never waits behind model requests."""
    big = json.dumps({"text": "x" * (routing.LARGE_JSON + 1)}).encode()
    held = [routing._large_parses.acquire(blocking=False) for _ in range(routing.LARGE_PARSES)]
    assert all(held)
    try:
        assert routing.parse_json(big, gated=False)["text"].startswith("x")
        assert routing.parse_json(b'{"small": 1}') == {"small": 1}  # small bodies never take a slot
        done = threading.Event()

        def gated() -> None:
            routing.parse_json(big)
            done.set()

        waiting = threading.Thread(target=gated, daemon=True)
        waiting.start()
        assert not done.wait(0.2)  # a gated large body waits for a free slot
    finally:
        for _ in held:
            routing._large_parses.release()
    assert done.wait(5)
    waiting.join(5)


def test_a_scanner_keeps_no_file_contents_and_a_failed_write_restores_its_known_state(
    context: ControlContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOT-55 measured 235 MB of workspace file contents in the control process, kept for patches; since the owner's
    decision of 2026-12-12 a record carries no patch, so the scanner keeps no content at all: its state is the known
    mtime, size and digest of each file, restored as a whole when the journal write fails."""
    work = tmp_path / "a" / "work"
    work.mkdir(parents=True)
    found = WorkspaceScanner(context.journal, SID, str(tmp_path / "a"), os.getuid())
    (work / "f.txt").write_text("abc")
    found.start()
    before = dict(found.known)
    (work / "f.txt").write_text("abcdef")
    (work / "g.txt").write_text("gg")

    def refuse(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(found, "_report", refuse)
    with pytest.raises(OSError, match="disk full"):
        found.scan()
    assert found.known == before
    monkeypatch.undo()
    assert found.scan() == 2
    assert not any(isinstance(value, (bytes, bytearray)) for value in vars(found).values())
