"""U-GST-memory (HOT-55): ``agent_guest/memory.py`` (trimmer, service memory) and the scanners' ``TextBudget``."""

from __future__ import annotations

import ctypes
import ctypes.util
import gc
import json
import os
import sys
import threading
from pathlib import Path

import pytest

from agent_guest import memory, routing, scanner
from agent_guest.control import ControlContext
from agent_guest.scanner import TextBudget, WorkspaceScanner

SID = "01a1ee56-5e00-7003-8f1b-340691d99f03"
OTHER = "01a1ee56-5e00-7003-8f1b-340691d99f04"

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


# -- text budget ----------------------------------------------------------------------------------------------------


def test_the_budget_takes_and_gives() -> None:
    budget = TextBudget(limit=10)
    assert budget.take(6)
    assert not budget.take(5)
    assert budget.take(4)
    assert budget.used == 10
    budget.give(7)
    assert budget.used == 3
    budget.give(-20)  # a restored state takes its bytes back even beyond the limit
    assert budget.used == 23
    budget.give(100)
    assert budget.used == 0


def test_each_member_takes_at_most_an_equal_share() -> None:
    budget = TextBudget(limit=12)
    assert budget.share() == 12  # no member yet: the whole limit
    for _ in range(3):
        budget.join()
    assert budget.share() == 4
    assert budget.take(4, held=0)
    assert not budget.take(1, held=4)  # its share is used up, the budget is not
    assert budget.take(4, held=0)
    budget.leave()
    assert budget.share() == 6
    assert budget.take(2, held=4)
    for _ in range(3):
        budget.leave()
    assert budget.members == 0  # never below zero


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


def make(context: ControlContext, base: Path, session_id: str, budget: TextBudget) -> WorkspaceScanner:
    (base / "work").mkdir(parents=True, exist_ok=True)
    return WorkspaceScanner(context.journal, session_id, str(base), os.getuid(), budget=budget)


def test_scanners_share_the_budget_and_release_gives_it_back(context: ControlContext, tmp_path: Path) -> None:
    budget = TextBudget(limit=10)
    first, second = make(context, tmp_path / "a", SID, budget), make(context, tmp_path / "b", OTHER, budget)
    assert budget.members == 2
    (tmp_path / "a" / "work" / "f.txt").write_text("aaaa")
    (tmp_path / "b" / "work" / "b.txt").write_text("bbb")
    (tmp_path / "b" / "work" / "c.txt").write_text("ccc")
    first.start()
    second.start()
    assert first._texts == {"f.txt": b"aaaa"}
    # the second session keeps no more than its half, although the budget would have room
    assert second._texts == {"b.txt": b"bbb"}
    assert budget.used == 7
    first.release()
    first.release()  # a second release changes nothing
    assert (budget.used, budget.members, budget.share()) == (3, 1, 10)
    assert first._texts == {}
    (tmp_path / "b" / "work" / "c.txt").write_text("cccc")
    second.scan()
    # the edit could not be diffed (nothing was known), its new content is kept now
    assert second._texts == {"b.txt": b"bbb", "c.txt": b"cccc"}
    assert budget.used == 7


def test_a_dropped_scanner_gives_its_share_back(context: ControlContext, tmp_path: Path) -> None:
    budget = TextBudget(limit=100)
    found = make(context, tmp_path / "a", SID, budget)
    (tmp_path / "a" / "work" / "f.txt").write_text("abc")
    found.start()
    assert (budget.used, budget.members) == (3, 1)
    del found
    gc.collect()
    assert (budget.used, budget.members) == (0, 0)


def test_a_failed_journal_write_restores_texts_and_budget(
    context: ControlContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = TextBudget(limit=100)
    found = make(context, tmp_path / "a", SID, budget)
    work = tmp_path / "a" / "work"
    (work / "f.txt").write_text("abc")
    found.start()
    (work / "f.txt").write_text("abcdef")
    (work / "g.txt").write_text("gg")

    def refuse(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(found, "_report", refuse)
    with pytest.raises(OSError, match="disk full"):
        found.scan()
    assert found._texts == {"f.txt": b"abc"}
    assert budget.used == 3
    monkeypatch.undo()
    assert found.scan() == 2
    assert budget.used == 8


def test_the_default_budget_is_the_process_wide_one(context: ControlContext, tmp_path: Path) -> None:
    (tmp_path / "work").mkdir()
    assert WorkspaceScanner(context.journal, SID, str(tmp_path), os.getuid()).budget is scanner.TEXT_BUDGET
    assert scanner.TEXT_BUDGET.limit == scanner.TEXT_CACHE_BUDGET == 32 * 1024 * 1024
    assert scanner.TEXT_CACHE_TOTAL == 4 * 1024 * 1024
