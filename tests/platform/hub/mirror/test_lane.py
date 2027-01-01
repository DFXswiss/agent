"""One job on one thread of its own (ADR-4716 section 2, `agent_hub.mirror.lane`)."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from agent_hub.jobs import Job
from agent_hub.mirror.lane import THREAD_PREFIX, Lane
from tests.platform.hub.mirror.support import until


class Pass:
    """A job whose passes wait until the test lets them end."""

    def __init__(self) -> None:
        self.began = 0
        self.ended = 0
        self.beside = 0
        self.most = 0
        self.free = threading.Event()
        self._lock = threading.Lock()

    def run(self, _context: Any) -> None:
        with self._lock:
            self.began += 1
            self.beside += 1
            self.most = max(self.most, self.beside)
        assert self.free.wait(30)
        with self._lock:
            self.beside -= 1
            self.ended += 1


def test_a_lane_runs_its_job_again_and_again_with_the_context_until_it_is_halted() -> None:
    contexts: list[Any] = []
    lane = Lane(Job("test.lane", 0.01, contexts.append), "context")
    assert (lane.on, lane.busy, lane.running_for()) == (False, False, 0.0)
    lane.begin()
    until(lambda: len(contexts) >= 3)
    lane.halt()
    assert not lane.on
    until(lambda: not lane.busy)
    seen = len(contexts)
    lane.begin()
    until(lambda: len(contexts) > seen)
    assert lane.stop(10)
    assert set(contexts) == {"context"}


def test_the_job_hears_of_each_time_its_lane_takes_it_before_the_next_pass() -> None:
    """Another process may have run the job since the last pass here (`Job.on_duty`)."""
    events: list[str] = []
    job = Job("test.lane", 0.01, lambda _context: events.append("pass"), on_duty=lambda: events.append("taken"))
    lane = Lane(job, None)

    def goes_on(seen: int) -> None:
        until(lambda: len(events) > seen + 2)

    for taken in (1, 2):
        lane.begin()
        lane.begin()  # it has the job already
        goes_on(len(events))
        lane.halt()
        until(lambda: not lane.busy)
        assert events.count("taken") == taken
    assert events[:2] == ["taken", "pass"]
    assert lane.stop(10)
    lane.begin()
    assert events.count("taken") == 2


def test_a_failed_pass_is_logged_and_the_next_one_runs(caplog: pytest.LogCaptureFixture) -> None:
    runs: list[int] = []

    def flaky(_context: Any) -> None:
        runs.append(len(runs))
        if len(runs) == 1:
            raise RuntimeError("the first pass fails")

    lane = Lane(Job("test.lane", 0.01, flaky), None)
    lane.begin()
    until(lambda: len(runs) >= 2)
    assert lane.stop(10)
    assert "job test.lane failed" in caplog.text


def test_a_lane_never_runs_two_passes_at_once_and_a_halt_waits_for_no_pass() -> None:
    work = Pass()
    now = [100.0]
    lane = Lane(Job("test.lane", 0.01, work.run), None, timer=lambda: now[0])
    lane.begin()
    until(lambda: work.began == 1)
    now[0] = 107.5
    assert lane.running_for() == 7.5
    lane.halt()
    lane.begin()  # taken back before the running pass ended
    assert lane.busy
    assert work.began == 1
    assert not lane.stop(0.05)  # the pass still runs
    work.free.set()
    assert lane.stop(10)
    assert (work.began, work.ended, work.most) == (1, 1, 1)


def test_a_halted_lane_lets_its_job_give_back_what_it_keeps(caplog: pytest.LogCaptureFixture) -> None:
    """After the last pass and on its thread, at a halt and at the stop; its failure ends no lane."""
    work = Pass()
    halts: list[tuple[int, str]] = []

    def halted() -> None:
        halts.append((work.ended, threading.current_thread().name))
        raise RuntimeError("the job cannot give it back")

    lane = Lane(Job("test.lane", 3600, work.run, on_halt=halted), None)
    lane.begin()
    until(lambda: work.began == 1)
    lane.halt()
    assert halts == []  # the pass still runs
    work.free.set()
    until(lambda: len(halts) == 1)
    lane.begin()
    until(lambda: work.ended == 2)
    assert lane.stop(10)
    assert halts == [(1, THREAD_PREFIX + "test.lane"), (2, THREAD_PREFIX + "test.lane")]
    assert "job test.lane failed at its halt" in caplog.text


def test_a_stopped_lane_begins_no_pass_and_one_that_never_began_stops_at_once() -> None:
    runs: list[Any] = []
    lane = Lane(Job("test.lane", 0.01, runs.append), None)
    assert lane.stop(0)
    lane.begin()
    assert not lane.on
    assert runs == []
    assert THREAD_PREFIX + "test.lane" not in {thread.name for thread in threading.enumerate()}
