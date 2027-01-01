"""U-HUB-outbox-steps-ahead (ADR-048, a start passes the backlog): the steps of a start after `vm_ready` come before the
older items of their device too, up to `working` or the `failed` that ends the start (`agent_hub.outbox.ahead`). So the
hub never reads a session that works, or whose start failed, as `vm_ready` for as long as the device's queue runs
behind; the copies in the queue and a repeated push change nothing."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import pytest

from agent_hub.failover import watchdog
from tests.platform.hub.events.support import Json
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.outbox.test_ahead import BEHIND, Start

LATER = ("sandbox_ready", "agent_starting", "prompt_delivering")


@pytest.fixture
def start(outbox: Outbox) -> Start:
    return Start(outbox)


def add(start: Start, state: str, reason: str | None = None) -> Json:
    """The next step of the start as the runner writes it, a second later."""
    start.outbox.hub.clock.advance(1)
    body = dict(start.outbox.transition(0, start.session, state, reason)["body"])
    start.steps.append(body)
    return body


def states(start: Start) -> list[str]:
    return [state for state, _ahead in start.stored()]


def test_a_session_that_works_is_read_as_working_while_older_items_wait(outbox: Outbox, start: Start) -> None:
    """The case of 2027-01-01: the hub knew `vm_ready` within a second and everything after it hours later."""
    start.ahead()
    for state in (*LATER, "working"):
        add(start, state)
    later = start.items()[2:]
    answer = start.ahead(*later)
    assert [(r["origin_seq"], r["status"]) for r in answer["results"]] == [(i["origin_seq"], "ok") for i in later]
    assert (answer["acked_through"], start.state) == (0, "working")
    assert outbox.receipts(start.device) == []
    # the queue catches up: every step is acknowledged, none is refused or stored twice
    older = [start.metrics(seq) for seq in range(1, BEHIND + 1)]
    answered = start.queue(*older, *start.items())
    assert [status for _seq, status, _error in answered[BEHIND:]] == ["replayed"] * 5 + ["ok"]
    assert outbox.rejected_audit() == []
    assert start.stored() == [("requested", False), *((state, True) for state in states(start)[1:])]
    assert states(start) == ["requested", "vm_assigning", "vm_ready", *LATER, "working"]


def test_a_repeat_that_comes_after_the_end_of_the_turn_sets_nothing_back(outbox: Outbox, start: Start) -> None:
    """The answer was lost, and the queue brought the step and the end of its turn before the repeat arrived."""
    for state in (*LATER, "working"):
        add(start, state)
    steps = start.items(first=1)
    add(start, "idle")
    assert [status for _seq, status, _error in start.queue(*start.items(first=1))] == ["ok"] * 7
    assert [result["status"] for result in start.ahead(*steps)["results"]] == ["replayed"] * 6
    assert start.state == "idle"
    assert states(start).count("working") == 1
    # the next turn of the session is a step of its own
    add(start, "working")
    assert start.queue(start.items(first=1)[-1]) == [(8, "ok", None)]
    assert start.state == "working"


def test_a_start_that_failed_ends_at_the_hub_at_once(outbox: Outbox, start: Start) -> None:
    start.ahead()
    add(start, "failed", "sandbox_failed")
    assert start.ahead()["results"][-1]["status"] == "ok"
    assert start.state == "failed"
    older = [start.metrics(seq) for seq in range(1, BEHIND + 1)]
    answered = start.queue(*older, *start.items())
    assert [status for _seq, status, _error in answered[BEHIND:]] == ["replayed", "replayed", "ok"]
    assert outbox.rejected_audit() == []
    assert states(start) == ["requested", "vm_assigning", "vm_ready", "failed"]


def test_the_end_of_a_session_that_worked_does_not_come_ahead(outbox: Outbox, start: Start) -> None:
    """Its turn's older items are still to come, so it waits for its place in the queue."""
    add(start, "working")
    start.queue(*start.items(first=1))
    add(start, "failed", "agent_exited")
    last = start.items(first=1)[-1]
    refused = {"origin_seq": 4, "status": "rejected", "error": "request_invalid", "state": "working"}
    assert start.ahead(last)["results"] == [refused]
    assert start.state == "working"
    assert start.queue(last) == [(4, "ok", None)]
    assert start.state == "failed"


@pytest.mark.parametrize("behind", [("working", "failed"), ("idle",), ("working", "idle"), ("stopped",)])
def test_nothing_behind_the_end_of_a_start_comes_ahead(
    outbox: Outbox, start: Start, behind: tuple[str, ...]
) -> None:
    for state in behind:
        add(start, state, "agent_exited" if state == "failed" else None)
    response = outbox.push(*start.items(), device=start.device, ahead=True)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert start.state == "requested"


def test_a_session_the_hub_replaced_meanwhile_stays_ended(outbox: Outbox, start: Start) -> None:
    start.ahead()
    outbox.desk.transition(start.session, "failed", "stalled", device=start.device)
    add(start, "sandbox_ready")
    add(start, "working")
    answered = start.ahead(*start.items()[2:])["results"]
    assert [(r["status"], r["state"]) for r in answered] == [("rejected", "failed")] * 2
    assert start.state == "failed"


def test_the_first_turn_on_time_does_not_hide_the_delay_of_the_device(outbox: Outbox, start: Start) -> None:
    device, late = UUID(str(start.device.id)), timedelta(seconds=300)
    outbox.desk.transition(start.session, "vm_assigning", device=start.device, at=outbox.hub.clock() - late)
    add(start, "working")
    assert start.ahead(start.items()[-1])["results"][0]["status"] == "ok"
    with outbox.hub.pool.connection() as connection:
        assert watchdog.report_lag(connection, device, outbox.hub.clock()) == late
