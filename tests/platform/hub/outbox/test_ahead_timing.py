"""U-HUB-outbox-timing (rule E-87, ADR-4525) for ADR-048, a start passes the backlog: `POST /v1/device/outbox` with
`ahead`, all steps of a start before its first turn, and the same steps with the queue beside it.

The audit chain is seeded with `AUDIT_ROWS` rows and quieted. Each form runs `CALLS` pushes of these steps, each of a
session set back to `requested`, measured at the hub from the request handed to the application to its last byte. Every
push is held to the maximum of the endpoint; the suite's guard judges the statements. The
figures are printed (`pytest -s`)."""

from __future__ import annotations

import gc

import pytest

from agent_hub.outbox.ahead import STATES as KNOWN
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.outbox.test_ahead import Start
from tests.platform.hub.outbox.test_session_wait_timing import BOUND_SECONDS, _figures, seeded

__all__ = ["seeded"]

CALLS = 50
STATES = KNOWN[:-1]
"""Without the failure, which ends the session."""


@pytest.mark.timing
def test_the_steps_of_a_start_hold_the_bound_ahead_and_with_the_queue(
    seeded: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    outbox = seeded
    start = Start(outbox)
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    position = 0

    def push(ahead: bool) -> None:
        nonlocal position
        outbox.hub.clock.advance(0.01)  # a start of its own each time: a step is known again by its device time
        outbox.desk.execute("UPDATE hub.session SET state = 'requested' WHERE id = %s", start.session)
        steps = [
            outbox.transition(position + place, start.session, state) for place, state in enumerate(STATES, start=1)
        ]
        response = outbox.push(*steps, device=start.device, ahead=ahead)
        assert [result["status"] for result in response.json()["results"]] == ["ok"] * len(STATES)
        position += 0 if ahead else len(STATES)

    slowest = {}
    for name, ahead in (("ahead", True), ("with the queue", False)):
        push(ahead)  # warm
        gc.collect()
        timer.seen.clear()
        for _call in range(CALLS):
            push(ahead)
        print(_figures(f"POST /v1/device/outbox start {name}", timer.seen))
        slowest[name] = max(timer.seen)
    over = {name: f"{seconds * 1000:.1f} ms" for name, seconds in slowest.items() if seconds > BOUND_SECONDS}
    assert not over, over
