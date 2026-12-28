"""HOT-42: every line of the daemon log carries its time (`logstamp.Stamped`)."""

from __future__ import annotations

import io
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from agent_runner.logstamp import Background, Stamped, stamp

WALL = datetime(2026, 12, 1, 11, 25, 3, 127_000, tzinfo=UTC).timestamp()


def test_every_line_starts_with_its_time() -> None:
    target = io.StringIO()
    log = Stamped(target, wall=lambda: WALL)
    log.write("runner.subagents query_failed tool=get_operation error=PoolTimeout\nrunner.session resumed\n")
    log.flush()
    assert target.getvalue() == (
        "ts=2026-12-01T11:25:03.127Z runner.subagents query_failed tool=get_operation error=PoolTimeout\n"
        "ts=2026-12-01T11:25:03.127Z runner.session resumed\n"
    )


def test_a_line_written_in_parts_gets_one_stamp() -> None:
    target = io.StringIO()
    times = iter([WALL, WALL + 1.5])
    log = Stamped(target, wall=lambda: next(times))
    assert log.write("runner.vm ") == len("runner.vm ")
    log.write("placement reason=room\nrunner.vm")
    log.write(" deleted\n")
    assert target.getvalue().splitlines() == [
        "ts=2026-12-01T11:25:03.127Z runner.vm placement reason=room",
        "ts=2026-12-01T11:25:04.627Z runner.vm deleted",
    ]
    log.write("")
    assert target.getvalue().endswith("deleted\n")


class Slow(io.StringIO):
    """A stream whose writes wait for `gate` (a slow disk or reader of the daemon log); `entered` is set once a write
    waits."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Event()
        self.entered = threading.Event()
        self.writes = 0

    def write(self, text: str) -> int:
        self.writes += 1
        self.entered.set()
        assert self.gate.wait(10)
        return super().write(text)


def until(condition: Callable[[], bool]) -> None:
    """Wait for `condition`, at most 5 s (a regression fails instead of hanging)."""
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.001)


def held(target: Slow, out: Background) -> None:
    """The thread took a first text and waits in the stream's write."""
    out.write("first\n")
    assert target.entered.wait(5)


def test_a_slow_log_never_holds_the_writer() -> None:
    """2026-12-03 (`runner.loop stalled at=logstamp.py:48`): a write and a flush return while the stream waits. The
    stream still stands in its first write when all of them have returned, and every line waits in the queue: none was
    written by its caller, and no flush waited for the thread."""
    target = Slow()
    out = Background(target)
    held(target, out)
    for n in range(50):
        out.write(f"line {n}\n")
        out.flush()
    assert (target.writes, target.getvalue(), out.pending.qsize()) == (1, "", 50)  # nothing waited for the stream
    target.gate.set()
    out.close()


def test_the_end_behind_waiting_lines_writes_them_in_one_batch() -> None:
    """The end taken while lines wait (`_batch`): they are written in order, in one write, then the thread ends; a
    later text is written directly."""
    target = Slow()
    out = Background(target)
    log = Stamped(out, wall=lambda: WALL)  # type: ignore[arg-type]
    held(target, out)
    for n in range(3):
        log.write(f"runner.test line={n}\n")
    closing = threading.Thread(target=out.close)
    closing.start()
    until(lambda: out.pending.qsize() == 4)  # the three lines and the end
    target.gate.set()
    closing.join(5)
    assert out.thread is not None
    assert not out.thread.is_alive()
    stamped = [f"ts=2026-12-01T11:25:03.127Z runner.test line={n}" for n in range(3)]
    assert target.getvalue().splitlines() == ["first", *stamped]
    assert target.writes == 2
    out.write("after\n")
    assert target.getvalue().endswith("after\n")
    out.close()  # again: the thread has ended, nothing waits


def test_the_end_of_an_idle_writer() -> None:
    """The end taken by a thread that waits for the next text (`_run`)."""
    target = io.StringIO()
    out = Background(target)
    out.write("one\n")
    until(out.pending.empty)
    out.close()
    assert out.thread is not None
    assert not out.thread.is_alive()
    assert target.getvalue() == "one\n"


def test_a_full_queue_drops_and_counts() -> None:
    target = Slow()
    out = Background(target, max_pending=2, wall=lambda: WALL)
    held(target, out)
    for n in range(5):
        out.write(f"line {n}\n")  # two wait, three are dropped
    target.gate.set()
    out.close()
    dropped = "ts=2026-12-01T11:25:03.127Z runner.log dropped count=3\n"
    assert target.getvalue() == f"first\nline 0\nline 1\n{dropped}"


def test_the_count_of_dropped_lines_waits_for_the_end_of_a_line() -> None:
    """A line written in parts is never cut by the count."""
    target = Slow()
    out = Background(target, max_pending=1, wall=lambda: WALL)
    held(target, out)
    out.write("runner.vm ")  # waits
    out.write("lost\n")  # dropped
    target.gate.set()
    until(lambda: target.getvalue() == "first\nrunner.vm ")
    out.write("placement\n")
    out.close()
    dropped = "ts=2026-12-01T11:25:03.127Z runner.log dropped count=1\n"
    assert target.getvalue() == f"first\nrunner.vm placement\n{dropped}"


def test_without_a_thread_the_log_is_written_directly(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refused)
    target = io.StringIO()
    out = Background(target)
    assert out.thread is None
    out.write("runner.test direct\n")
    assert target.getvalue() == "runner.test direct\n"
    out.close()


class Failing(io.StringIO):
    def __init__(self) -> None:
        super().__init__()
        self.failed = 0

    def write(self, text: str) -> int:
        if not self.failed:
            self.failed += 1
            raise RuntimeError("stream broke")
        return super().write(text)


def test_a_failing_stream_never_ends_the_writer() -> None:
    target = Failing()
    out = Background(target)
    out.write("lost\n")
    until(lambda: out.pending.empty() and target.failed > 0)
    out.write("kept\n")
    out.close()
    assert target.getvalue() == "kept\n"


def test_close_gives_up_on_a_full_queue() -> None:
    """`close` waits at most its time for room for the end; from then on a text is written directly."""
    target = Slow()
    out = Background(target, max_pending=1)
    held(target, out)
    out.write("b\n")  # waits in the queue: it is full
    out.close(timeout=0.05)  # no room for the end within the time: it returns
    target.gate.set()
    out.write("c\n")  # closing: written directly
    until(lambda: "b\n" in target.getvalue())
    assert sorted(target.getvalue().splitlines()) == ["b", "c", "first"]
    out.close()  # now there is room for the end: the thread ends
    assert out.thread is not None
    assert not out.thread.is_alive()


def test_the_stamp_is_rfc3339_utc_with_milliseconds() -> None:
    assert re.fullmatch(r"ts=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z ", stamp(0.0005))
    assert stamp(0.0) == "ts=1970-01-01T00:00:00.000Z "
