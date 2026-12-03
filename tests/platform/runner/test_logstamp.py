"""HOT-42: every line of the daemon log carries its time (`logstamp.Stamped`)."""

from __future__ import annotations

import io
import re
import threading
import time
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
    """A stream whose writes wait for `gate` (a slow disk or reader of the daemon log)."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Event()
        self.writes = 0

    def write(self, text: str) -> int:
        self.writes += 1
        self.gate.wait(10)
        return super().write(text)


def test_a_slow_log_never_holds_the_writer() -> None:
    """2026-12-03 (`runner.loop stalled at=logstamp.py:48`): the event loop's writes return at once; the thread writes
    them in order and flushes, `close` writes what waits."""
    target = Slow()
    out = Background(target)
    log = Stamped(out, wall=lambda: WALL)  # type: ignore[arg-type]
    started = time.monotonic()
    for n in range(50):
        log.write(f"runner.test line={n}\n")
        log.flush()
    assert time.monotonic() - started < 1  # nothing waited for the stream
    target.gate.set()
    out.close()
    lines = target.getvalue().splitlines()
    assert lines == [f"ts=2026-12-01T11:25:03.127Z runner.test line={n}" for n in range(50)]
    assert target.writes < 50  # written in batches
    assert out.thread is not None
    assert not out.thread.is_alive()
    out.close()  # again: nothing to do


def test_a_full_queue_drops_and_counts() -> None:
    target = Slow()
    out = Background(target, max_pending=2)
    for n in range(6):
        out.write(f"line {n}\n")
    target.gate.set()
    out.close()
    text = target.getvalue()
    assert text.startswith("line 0\n")
    assert "runner.log dropped count=" in text
    assert text.count("line ") + int(text.split("dropped count=")[1].split()[0]) == 6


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


def test_a_closed_stream_ends_nothing() -> None:
    target = io.StringIO()
    target.close()
    out = Background(target)
    out.write("runner.test lost\n")
    out.close()
    assert out.thread is not None
    assert not out.thread.is_alive()


def test_close_gives_up_on_a_full_queue() -> None:
    target = Slow()
    out = Background(target, max_pending=1)
    out.write("a\n")  # taken by the thread, which waits in the write
    deadline = time.monotonic() + 5
    while out.pending.qsize() and time.monotonic() < deadline:
        time.sleep(0.01)
    out.write("b\n")  # waits in the queue: it is full
    out.close(timeout=0.05)  # no room for the end within the time
    target.gate.set()
    out.close()


def test_the_stamp_is_rfc3339_utc_with_milliseconds() -> None:
    assert re.fullmatch(r"ts=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z ", stamp(0.0005))
    assert stamp(0.0) == "ts=1970-01-01T00:00:00.000Z "
