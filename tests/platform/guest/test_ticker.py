"""The shared job thread of the control process (``agent_guest/ticker.py``, HOT-55)."""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from agent_guest import ticker
from agent_guest.ticker import Inotify, Ticker

LINUX = pytest.mark.skipif(sys.platform != "linux", reason="inotify is Linux only")


def wait_for(condition: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.005)


@pytest.fixture
def made() -> Iterator[Callable[..., Ticker]]:
    created: list[Ticker] = []

    def make(**kwargs: object) -> Ticker:
        instance = Ticker("agent-guest-test", **kwargs)  # type: ignore[arg-type]
        created.append(instance)
        return instance

    yield make
    for instance in created:
        instance.close()


class Counter:
    def __init__(self, delays: list[float | None] | None = None) -> None:
        self.runs: list[float] = []
        self.delays = list(delays or [])

    def __call__(self) -> float | None:
        self.runs.append(time.monotonic())
        return self.delays.pop(0) if self.delays else 60.0


def test_a_job_runs_until_it_is_done_and_starts_the_thread_once(made: Callable[..., Ticker]) -> None:
    jobs = made(inotify=False)
    job = Counter([0.01, 0.01, None])
    jobs.schedule("a", job)
    wait_for(lambda: len(job.runs) == 3)
    time.sleep(0.05)
    assert len(job.runs) == 3  # None: done
    other = Counter()
    jobs.schedule("b", other, delay=0.0)
    wait_for(lambda: len(other.runs) == 1)
    assert [thread.name for thread in threading.enumerate()].count("agent-guest-test") == 1


def test_a_thread_that_cannot_start_keeps_no_job_and_the_next_job_starts_one(
    made: Callable[..., Ticker], monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = made(inotify=False)
    lost, job = Counter(), Counter()

    def refused(_thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", refused)
        with pytest.raises(RuntimeError, match="new thread"):
            jobs.schedule("a", lost)
    jobs.schedule("b", job)
    wait_for(lambda: len(job.runs) == 1)
    assert lost.runs == []


def test_wake_runs_a_waiting_job_at_once_but_not_before_its_gap(made: Callable[..., Ticker]) -> None:
    jobs = made(inotify=False)
    job = Counter()
    jobs.schedule("a", job, gap=0.3)
    wait_for(lambda: len(job.runs) == 1)
    jobs.wake("a")
    jobs.wake("a")  # already due as early as a wake can make it
    time.sleep(0.1)
    assert len(job.runs) == 1  # within the gap after its last start
    wait_for(lambda: len(job.runs) == 2)
    assert job.runs[1] - job.runs[0] >= 0.29
    jobs.wake("unknown")  # nothing to wake
    time.sleep(0.3)
    began = time.monotonic()
    jobs.wake("a")  # a job past its gap runs at once, not after its delay of a minute
    wait_for(lambda: len(job.runs) == 3)
    assert time.monotonic() - began < 5


def test_a_wake_while_the_job_runs_runs_it_again_after_it(made: Callable[..., Ticker]) -> None:
    jobs = made(inotify=False)
    inside, release = threading.Event(), threading.Event()
    runs: list[int] = []

    def job() -> float:
        runs.append(1)
        if len(runs) == 1:
            inside.set()
            release.wait(5)
        return 60.0

    jobs.schedule("a", job)
    inside.wait(5)
    jobs.wake("a")
    release.set()
    wait_for(lambda: len(runs) == 2)


def test_a_failing_job_is_logged_and_runs_again(
    made: Callable[..., Ticker], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ticker, "RETRY_SECONDS", 0.01)
    jobs = made(inotify=False)
    runs: list[int] = []

    def job() -> float | None:
        runs.append(1)
        if len(runs) == 1:
            raise RuntimeError("boom")
        return None

    jobs.schedule("a", job)
    wait_for(lambda: len(runs) == 2)
    assert "agent-guest-control: agent-guest-test job failed" in capsys.readouterr().err


def test_schedule_replaces_a_job_and_cancel_waits_for_a_running_pass(made: Callable[..., Ticker]) -> None:
    jobs = made(inotify=False)
    first, second = Counter(), Counter()
    jobs.schedule("a", first, delay=30.0)
    jobs.schedule("a", second)
    wait_for(lambda: len(second.runs) == 1)
    assert first.runs == []
    inside, release = threading.Event(), threading.Event()

    def slow() -> float:
        inside.set()
        release.wait(5)
        return 0.0

    jobs.schedule("b", slow)
    inside.wait(5)
    assert not jobs.cancel("b", timeout=0.05)  # still running
    release.set()
    assert jobs.cancel("b", timeout=5)  # already gone
    assert jobs.cancel("never")


def test_a_job_replaced_or_cancelled_while_it_runs_is_not_scheduled_again(made: Callable[..., Ticker]) -> None:
    jobs = made(inotify=False)
    inside, release = threading.Event(), threading.Event()
    runs: list[str] = []

    def old() -> float:
        runs.append("old")
        inside.set()
        release.wait(5)
        return 0.0

    def new() -> float:
        runs.append("new")
        return 60.0

    jobs.schedule("a", old)
    inside.wait(5)
    jobs.schedule("a", new, delay=0.2)
    release.set()
    wait_for(lambda: "new" in runs)
    assert runs == ["old", "new"]


def test_cancel_waits_for_the_pass_of_a_job_it_replaced(made: Callable[..., Ticker]) -> None:
    jobs = made(inotify=False)
    inside, release = threading.Event(), threading.Event()

    def old() -> float:
        inside.set()
        release.wait(5)
        return 0.0

    jobs.schedule("a", old)
    inside.wait(5)
    jobs.schedule("a", Counter(), delay=30.0)  # replaced while its pass runs
    jobs.schedule("a", Counter(), delay=30.0)  # and replaced again during the same pass
    assert not jobs.cancel("a", timeout=0.05)  # the old pass still runs
    release.set()
    jobs.schedule("b", Counter(), delay=30.0)
    jobs.schedule("b", Counter(), delay=30.0)  # replaced while waiting: nothing to wait for
    assert jobs.cancel("b", timeout=0.05)


def test_cancel_from_the_job_itself_does_not_wait(made: Callable[..., Ticker]) -> None:
    jobs = made(inotify=False)
    answers: list[bool] = []

    def job() -> float:
        answers.append(jobs.cancel("a"))
        return 0.0

    jobs.schedule("a", job)
    wait_for(lambda: answers == [True])
    time.sleep(0.05)
    assert answers == [True]


def test_close_ends_the_thread_and_refuses_new_work(made: Callable[..., Ticker]) -> None:
    jobs = made(inotify=False)
    job = Counter()
    jobs.schedule("a", job)
    wait_for(lambda: len(job.runs) == 1)
    thread = jobs._thread
    jobs.close()
    jobs.close()  # twice is fine
    assert thread is not None
    assert not thread.is_alive()
    jobs.schedule("b", job)
    assert not jobs.watch("b", "/")
    idle = made(inotify=False)
    idle.close()  # never started


def test_a_full_wake_pipe_loses_nothing(made: Callable[..., Ticker]) -> None:
    jobs = made(inotify=False)
    for _ in range(70000):
        jobs._poke()  # fills the pipe: the next write would block and is dropped
    job = Counter()
    jobs.schedule("a", job)
    wait_for(lambda: len(job.runs) == 1)


def test_without_inotify_nothing_is_watched(made: Callable[..., Ticker], tmp_path: Path) -> None:
    jobs = made(inotify=None)
    jobs.schedule("a", Counter(), delay=30.0)
    assert not jobs.watch("a", str(tmp_path))
    assert not jobs.watching("a")
    assert Inotify.open("no-such-library-xyz") is None


def test_the_thread_carries_its_name_in_proc(made: Callable[..., Ticker], monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = made(inotify=False)
    native: list[int] = []

    def job() -> None:
        native.append(threading.get_native_id())

    jobs.schedule("a", job)
    wait_for(lambda: bool(native))
    comm = Path(f"/proc/self/task/{native[0]}/comm")
    if comm.exists():  # Linux
        assert comm.read_text().strip() == "guest-test"

    class NoPrctl:
        def __init__(self, name: object, use_errno: bool = False) -> None:
            pass

    monkeypatch.setattr(ctypes, "CDLL", NoPrctl)
    ticker.native_name("agent-guest-test")  # another C library: nothing happens


def test_inotify_open_without_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    class NoInotify:
        def __init__(self, name: str, use_errno: bool = False) -> None:
            pass

    monkeypatch.setattr(ctypes, "CDLL", NoInotify)
    assert Inotify.open() is None  # another C library (macOS): no watches

    class Failing:
        def __init__(self, name: str, use_errno: bool = False) -> None:
            self.inotify_init1 = lambda flags: -1

    monkeypatch.setattr(ctypes, "CDLL", Failing)
    assert Inotify.open() is None  # the kernel refused (the instance limit)


@LINUX
def test_a_change_in_a_watched_directory_wakes_the_job(made: Callable[..., Ticker], tmp_path: Path) -> None:
    jobs = made()
    assert jobs.inotify is not None
    job = Counter()
    jobs.schedule("a", job, delay=30.0)
    assert not jobs.watching("a")
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert jobs.watch("a", f"/proc/self/fd/{fd}")
    finally:
        os.close(fd)
    assert jobs.watching("a")
    assert not jobs.watch("a", str(tmp_path / "missing"))
    assert not jobs.watch("unknown", str(tmp_path))
    (tmp_path / "t.jsonl").write_text("line\n")
    wait_for(lambda: len(job.runs) >= 1)
    time.sleep(0.1)
    before = len(job.runs)
    with open(tmp_path / "t.jsonl", "a") as handle:
        handle.write("more\n")
    wait_for(lambda: len(job.runs) > before)


@LINUX
def test_two_jobs_share_a_watch_until_the_last_one_ends(made: Callable[..., Ticker], tmp_path: Path) -> None:
    jobs = made()
    first, second = Counter(), Counter()
    jobs.schedule("a", first, delay=30.0)
    jobs.schedule("b", second, delay=30.0)
    assert jobs.watch("a", str(tmp_path))
    assert jobs.watch("b", str(tmp_path))
    (tmp_path / "x").write_text("x")  # create, modify, close: one to three wakes each
    wait_for(lambda: len(first.runs) >= 1 and len(second.runs) >= 1)
    jobs.cancel("a")
    assert jobs.watching("b")
    time.sleep(0.1)
    before = len(second.runs)
    (tmp_path / "y").write_text("y")
    wait_for(lambda: len(second.runs) > before)
    jobs.schedule("b", Counter(), delay=30.0)  # a replaced job keeps the watch
    assert jobs.watching("b")
    jobs.cancel("b")
    assert jobs._watches == {}


@LINUX
def test_a_deleted_directory_ends_the_watch_and_wakes_the_job(made: Callable[..., Ticker], tmp_path: Path) -> None:
    jobs = made()
    watched = tmp_path / "project"
    watched.mkdir()
    job = Counter()
    jobs.schedule("a", job, delay=30.0)
    assert jobs.watch("a", str(watched))
    watched.rmdir()
    wait_for(lambda: not jobs.watching("a"))
    assert len(job.runs) >= 1
    assert jobs._watches == {}


@LINUX
def test_a_job_done_ends_its_watch_and_an_overflow_wakes_every_watcher(
    made: Callable[..., Ticker], tmp_path: Path
) -> None:
    jobs = made()
    job = Counter([None])
    jobs.schedule("a", job, delay=30.0)
    assert jobs.watch("a", str(tmp_path))
    (tmp_path / "x").write_text("x")
    wait_for(lambda: jobs._watches == {})
    first, second = Counter(), Counter()
    other = tmp_path / "other"
    other.mkdir()
    jobs.schedule("b", first, delay=30.0)
    jobs.schedule("c", second, delay=30.0)
    assert jobs.watch("b", str(tmp_path))
    assert jobs.watch("c", str(other))
    assert jobs.inotify is not None
    # only the overflow (no event of a watch) and the end of a watch nobody knows: both watchers run
    jobs.inotify.read = lambda: [(-1, ticker.IN_Q_OVERFLOW), (12345, ticker.IN_IGNORED)]  # type: ignore[method-assign]
    jobs._events()
    with jobs._lock:  # the ticker's thread reads its events itself; called from here, it must be woken to see them
        jobs._poke()
    wait_for(lambda: len(first.runs) >= 1 and len(second.runs) >= 1)


@LINUX
def test_a_moved_directory_ends_the_watch(made: Callable[..., Ticker], tmp_path: Path) -> None:
    """The watch would follow a moved directory to its new place: it ends, the job watches its path again."""
    jobs = made()
    watched = tmp_path / "project"
    watched.mkdir()
    job = Counter()
    jobs.schedule("a", job, delay=30.0)
    assert jobs.watch("a", str(watched))
    watched.rename(tmp_path / "moved")
    wait_for(lambda: not jobs.watching("a"))
    assert jobs._watches == {}
    watched.mkdir()
    assert jobs.watch("a", str(watched))  # the path again
