"""U-RUN-selfcheck (05-runner.md section 1.1): the daemon checks every 15 s that it can still start a thread, open a
file and start a process, and ends itself for a restart after a minute of refusals (incident of 2026-12-02: the thread
limit of the process, 27 minutes of failed work VM steps)."""

from __future__ import annotations

import asyncio
import errno
import io
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest

from agent_runner.selfcheck import check, tasks

SRC = str(Path(check.__file__).parents[2])


def test_refused_names_what_the_system_refused() -> None:
    assert check.refused(RuntimeError("can't start new thread")) == "threads"
    assert check.refused(RuntimeError("can't create new thread at interpreter shutdown")) is None
    assert check.refused(RuntimeError("something else")) is None
    assert check.refused(OSError(errno.EMFILE, "Too many open files")) == "open_files"
    assert check.refused(OSError(errno.ENFILE, "Too many open files in system")) == "open_files"
    assert check.refused(BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")) == "processes"
    assert check.refused(OSError(errno.ENOENT, "missing")) is None
    assert check.refused(ValueError("x")) is None


def test_refused_follows_the_cause_and_the_context_a_bounded_way() -> None:
    wrapped = ValueError("outer")
    wrapped.__cause__ = RuntimeError("can't start new thread")
    assert check.refused(wrapped) == "threads"
    during = ValueError("outer")
    during.__context__ = OSError(errno.EMFILE, "x")
    assert check.refused(during) == "open_files"
    # a refusal deeper than eight links is not looked for (a cycle of causes never loops)
    deepest: BaseException = RuntimeError("can't start new thread")
    for _ in range(8):
        outer = ValueError("link")
        outer.__cause__ = deepest
        deepest = outer
    assert check.refused(deepest) is None
    cycle = ValueError("a")
    other = ValueError("b")
    cycle.__cause__, other.__cause__ = other, cycle
    assert check.refused(cycle) is None


def test_every_probe_passes_on_a_healthy_process() -> None:
    assert check.probe() is None
    assert [name for name, _step in check.PROBES] == list(check.REASONS)


def test_a_probe_names_the_first_refusal_and_lets_other_failures_through() -> None:
    order: list[str] = []

    def passes() -> None:
        order.append("pass")

    def no_thread() -> None:
        order.append("threads")
        raise RuntimeError("can't start new thread")

    def never() -> None:
        order.append("never")

    assert check.probe((("a", passes), ("b", no_thread), ("c", never))) == "threads"
    assert order == ["pass", "threads"]

    def broken() -> None:
        raise FileNotFoundError(errno.ENOENT, "no /usr/bin/true")

    with pytest.raises(FileNotFoundError):  # no verdict on the process: the task fails and is restarted
        check.probe((("x", broken),))


def run_isolated(code: str) -> str:
    """`code` in a fresh interpreter (its limits never reach the test process); its standard output."""
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={"PYTHONPATH": SRC},
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="RLIMIT_AS is enforced on Linux only")
def test_a_process_out_of_threads_is_recognized() -> None:
    """Real refusal: the address space is limited so no thread stack fits any more - `pthread_create` fails, Python
    raises `RuntimeError: can't start new thread`, as on the night of the finding at the per-process limit."""
    out = run_isolated(
        """
        import resource, threading
        from agent_runner.selfcheck import check
        size = int(open("/proc/self/status").read().split("VmSize:")[1].split()[0]) * 1024
        threading.stack_size(512 * 1024 * 1024)
        resource.setrlimit(resource.RLIMIT_AS, (size + 64 * 1024 * 1024, resource.RLIM_INFINITY))
        try:
            threading.Thread(target=lambda: None).start()
        except RuntimeError as error:
            print(check.refused(error), check.probe())
        """
    )
    assert out == "threads threads"


def test_a_process_out_of_descriptors_is_recognized() -> None:
    """Real refusal: every descriptor below the limit is taken; a thread still starts, the pipe is refused."""
    out = run_isolated(
        """
        import os, resource
        from agent_runner.selfcheck import check
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
        held = []
        try:
            while True:
                held.append(os.open(os.devnull, os.O_RDONLY))
        except OSError:
            pass
        print(check.probe())
        """
    )
    assert out == "open_files"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_a_minute_of_refusals_restarts_the_daemon_once() -> None:
    answers: list[str | None] = [None, "threads", "threads", "processes", "threads", "threads", None, "open_files"]
    clock = Clock()
    log = io.StringIO()
    restarts: list[str] = []
    found = check.SelfCheck(log, restarts.append, clock, look_once=lambda: answers.pop(0))
    seen = []
    for at in (0, 15, 30, 45, 75, 90, 105, 120):
        clock.now = float(at)
        seen.append(found.look())
    assert seen == [None, "threads", "threads", "processes", "threads", "threads", None, "open_files"]
    assert restarts == ["threads"]  # 60 s after the first refusal (at 15 s), once
    assert found.failures == {"threads": 4, "open_files": 1, "processes": 1}
    assert log.getvalue().splitlines() == [
        "runner.alert self_check_failed reason=threads",
        "runner.alert self_restart reason=threads failed_s=60",
        "runner.selfcheck recovered failed_s=90",
        "runner.alert self_check_failed reason=open_files",
    ]


def test_a_passing_probe_ends_the_series_before_the_minute() -> None:
    answers: list[str | None] = ["threads", None, "threads", "threads"]
    clock = Clock()
    restarts: list[str] = []
    found = check.SelfCheck(io.StringIO(), restarts.append, clock, look_once=lambda: answers.pop(0))
    for at in (0, 50, 55, 100):
        clock.now = float(at)
        found.look()
    assert restarts == []  # 45 s of the new series only
    assert found.since == 55.0


def test_without_a_supervisor_the_restart_is_only_logged() -> None:
    clock = Clock()
    log = io.StringIO()
    found = check.SelfCheck(log, None, clock, look_once=lambda: "processes", restart_after=0.0)
    assert found.look() == "processes"
    assert "runner.alert self_restart reason=processes failed_s=0" in log.getvalue()


class Context:
    def __init__(self) -> None:
        self.log = io.StringIO()
        self.stopping = asyncio.Event()
        self.restart: Callable[[str], None] | None = None


def stop_after(context: Context, rounds: int, answer: str | None) -> Callable[[], str | None]:
    seen: list[int] = []

    def look() -> str | None:
        seen.append(1)
        if len(seen) >= rounds:
            context.stopping.set()
        return answer

    return look


def test_the_task_looks_until_the_daemon_stops_and_keeps_its_check() -> None:
    context = Context()
    asyncio.run(tasks.watch(context, probe_s=0.0, look_once=stop_after(context, 2, "threads")))
    kept = check.failures(context, "threads")
    assert kept == 2
    # a restart of the task keeps the check of the daemon: its counters go on
    context.stopping.clear()
    asyncio.run(tasks.watch(context, probe_s=0.0, look_once=lambda: None))  # not used: the daemon's check stays
    assert check.failures(context, "threads") > kept
    assert check.failures(Context(), "threads") == 0
    assert ("self-check", tasks.run) in [(spec.name, spec.run) for spec in tasks.TASKS]
    stopped = Context()
    stopped.stopping.set()
    asyncio.run(tasks.run(stopped))  # stops at once
    assert check.failures(stopped, "processes") == 0


def test_the_task_asks_the_context_for_the_restart() -> None:
    context = Context()
    restarts: list[str] = []

    def restart(reason: str) -> None:  # the supervisor's stop sets the daemon's stop flag
        restarts.append(reason)
        context.stopping.set()

    context.restart = restart
    ticks = iter(range(0, 1000, 30))
    asyncio.run(tasks.watch(context, probe_s=0.0, clock=lambda: float(next(ticks)), look_once=lambda: "threads"))
    assert restarts == ["threads"]
