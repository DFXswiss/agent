"""U-HUB-notifications (plumbing): the subscribers, the job that binds their context, the device-state section, and
the worker's rules - nothing before a context is bound, nothing on a closed pool, failures logged."""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.device.state import sections
from agent_hub.jobs import check_jobs
from agent_hub.notifications import device_state, jobs, signals
from agent_hub.registry import JOBS, SIGNAL_SUBSCRIBERS, concat_sequences, discover
from tests.platform.hub.conftest import HubHarness


def test_the_extensions_are_registered() -> None:
    found = dict(discover(SIGNAL_SUBSCRIBERS))["notifications"]
    assert set(found) == {
        "event.appended",
        "task.state",
        "task.attention",
        "attention.rested",
        "invite.accepted",
        "device.presence",
        "notification.written",
    }
    assert "notifications.bind_context" in [job.name for job in check_jobs(concat_sequences(JOBS))]
    assert device_state.SECTION in sections()


def test_the_job_binds_the_context(hub: HubHarness) -> None:
    try:
        jobs.bind_context(hub.app.state.hub)
        assert signals._context["hub"] is hub.app.state.hub
    finally:
        signals.bind(None)


def test_nothing_is_queued_without_a_context() -> None:
    signals.bind(None)
    signals.on_task_state("task.state", {"task_id": "x", "state": "failed"})
    signals.on_event(
        "event.appended", {"kind": "whiteboard.entry", "notify": 1, "ref": str(uuid.uuid4()), "event_id": uuid.uuid4()}
    )
    assert signals._pending == []


def test_other_events_are_ignored(hub: HubHarness) -> None:
    signals.bind(hub.app.state.hub)
    try:
        signals.on_event("event.appended", {"kind": "whiteboard.entry", "notify": 0})
        signals.on_event("event.appended", {"kind": "prompt", "notify": 0})
        assert signals._pending == []
    finally:
        signals.bind(None)


def test_work_is_skipped_on_a_closed_pool_and_failures_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    ran: list[Any] = []
    signals.bind(SimpleNamespace(pool=SimpleNamespace(closed=True)))
    signals.run(ran.append)
    assert ran == []

    def broken(_context: Any) -> None:
        raise RuntimeError("database gone")

    signals.bind(SimpleNamespace(pool=SimpleNamespace(closed=False)))
    try:
        with caplog.at_level(logging.ERROR, logger="agent_hub.notifications"):
            signals._queue(broken)
            signals.wait()
        assert "notification work failed" in caplog.text
    finally:
        signals.bind(None)


@pytest.fixture
def lane() -> Iterator[threading.Event]:
    """The lane of the decisions with a bound context, held until the test sets the event."""
    begin = threading.Event()
    signals.bind(SimpleNamespace(pool=SimpleNamespace(closed=False)))

    def hold(_context: Any) -> None:
        begin.wait(30)

    signals.queue(hold, signals.DECISIONS)
    try:
        yield begin
    finally:
        begin.set()
        signals.wait()
        signals.bind(None)


def test_the_last_work_of_a_lane_runs_once_behind_everything_else(lane: threading.Event) -> None:
    """Also behind what was queued after it, and behind the further pieces a piece of work queues."""
    ran: list[str] = []

    def drain(_context: Any) -> None:
        ran.append("drain")
        if len(ran) < 4:
            signals.queue(drain, signals.DECISIONS)

    def last(_context: Any) -> None:
        ran.append("last")

    def other(_context: Any) -> None:
        ran.append("other")

    signals.queue(drain, signals.DECISIONS)
    for _call in range(3):
        assert signals.queue_last(last, signals.DECISIONS) is True
    signals.queue_last(other, signals.DECISIONS)
    signals.queue(drain, signals.DECISIONS)
    lane.set()
    signals.wait()
    assert ran[:-2] == ["drain"] * 5
    assert sorted(ran[-2:]) == ["last", "other"]
    assert signals._last == set()
    assert set(signals._waiting.values()) == {0}


def test_last_work_asked_for_while_it_runs_runs_again(lane: threading.Event) -> None:
    ran: list[int] = []

    def last(_context: Any) -> None:
        ran.append(len(ran))
        if len(ran) == 1:
            signals.queue_last(last, signals.DECISIONS)

    signals.queue_last(last, signals.DECISIONS)
    lane.set()
    signals.wait()
    assert ran == [0, 1]


def test_no_last_work_is_queued_without_a_context() -> None:
    signals.bind(None)
    assert signals.queue_last(lambda _context: None) is False
    assert signals._last == set()
