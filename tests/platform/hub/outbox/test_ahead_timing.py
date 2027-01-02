"""U-HUB-outbox-timing (rule E-87, ADR-4525) for ADR-048, a start passes the backlog: `POST /v1/device/outbox` with
`ahead`, all steps of a start before its first turn, and the same steps with the queue beside it.

The audit chain is seeded with `AUDIT_ROWS` rows and `hub.session_transition` with `TRANSITIONS` rows of other sessions,
both quieted. Each form runs `CALLS` pushes of these steps, each of a session set back to `requested`, measured at the
hub from the request handed to the application to its last byte. The second copies are those of steps that came ahead,
with the queue once the session works: each is looked up among the transitions (`transitions.TAKEN`), and the one of
`vm_ready` names the VM the session has not (`handlers_session.FILL_VM`). Every push is held to the maximum of the
endpoint; the suite's guard judges the statements. The figures, with the slowest statement of each form, are printed
(`pytest -s`)."""

from __future__ import annotations

import gc

import pytest

from agent_hub.http import timing
from agent_hub.outbox.ahead import STATES as KNOWN
from agent_hub.outbox.handlers_session import FILL_VM
from agent_hub.sessions.transitions import TAKEN
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.events.support import Json
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.outbox.test_ahead import Start
from tests.platform.hub.outbox.test_session_wait_timing import BOUND_SECONDS, _figures, seeded
from tests.platform.hub.quiet import quiet

__all__ = ["seeded"]

CALLS = 50
STATES = KNOWN[:-1]
"""Without the failure, which ends the session."""
TRANSITIONS = 200_000
PER_SESSION = 20
"""Transitions of one seeded session: a start and some turns."""


@pytest.fixture
def history(seeded: Outbox, migrated_db: HubDatabase) -> Outbox:
    """`TRANSITIONS` transitions of sessions of their own, written as the server's superuser."""
    with migrated_db.admin() as connection, connection.transaction():
        connection.execute("SELECT set_config('agent_hub.restoring', 'on', true)")  # no trigger reads their sessions
        connection.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
            " SELECT s.id, n, (ARRAY['requested', 'vm_assigning', 'vm_ready', 'sandbox_ready', 'agent_starting'])[n],"
            " now(), now() FROM (SELECT gen_random_uuid() AS id FROM generate_series(1, %(sessions)s)) s,"
            " generate_series(1, 5) n UNION ALL SELECT s.id, n,"
            " CASE WHEN n %% 2 = 0 THEN 'working' ELSE 'idle' END, now(), now()"
            " FROM (SELECT gen_random_uuid() AS id FROM generate_series(1, %(sessions)s)) s,"
            " generate_series(6, %(each)s) n",
            {"sessions": TRANSITIONS // PER_SESSION, "each": PER_SESSION},
        )
    quiet(migrated_db, "hub.session_transition")
    return seeded


@pytest.mark.timing
def test_the_steps_of_a_start_hold_the_bound_ahead_with_the_queue_and_again(
    history: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    outbox = history
    start = Start(outbox)
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    position = 0

    def push(steps: list[Json], ahead: bool, expected: str) -> float:
        nonlocal position
        response = outbox.push(*steps, device=start.device, ahead=ahead)
        assert [result["status"] for result in response.json()["results"]] == [expected] * len(STATES)
        position += 0 if ahead else len(STATES)
        return timer.seen[-1]

    def steps() -> list[Json]:
        outbox.hub.clock.advance(0.01)  # a start of its own each time: a step is known again by its device time
        outbox.desk.execute("UPDATE hub.session SET state = 'requested' WHERE id = %s", start.session)
        return [
            outbox.transition(
                position + place, start.session, state, **({"vm_id": "vm-0000e001"} if state == "vm_ready" else {})
            )
            for place, state in enumerate(STATES, start=1)
        ]

    def again() -> float:
        copies = steps()
        push(copies, True, "ok")
        # without its VM, as after a step that came before the VM's own item: the copy names it (`FILL_VM`)
        outbox.desk.execute("UPDATE hub.session SET state = 'working', vm_id = NULL WHERE id = %s", start.session)
        return push(copies, False, "replayed")

    forms = {
        "ahead": lambda: push(steps(), True, "ok"),
        "with the queue": lambda: push(steps(), False, "ok"),
        "again with the queue": again,
    }
    over = {}
    for name, form in forms.items():
        form()  # warm
        gc.collect()
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        seen = [form() for _call in range(CALLS)]
        print(_figures(f"POST /v1/device/outbox start {name}", seen))
        ran = [one for one in figures.snapshot().statements if one.owner.endswith("/v1/device/outbox")]
        slowest = max(ran, key=lambda one: one.largest)
        print(f"  slowest statement {slowest.largest * 1000:.1f} ms: {slowest.shape.text[:100]!r}")
        if name.startswith("again"):
            digests = {one.shape.digest for one in ran}
            assert {timing.shape_of(text).digest for text in (TAKEN, FILL_VM)} <= digests
        if max(seen) > BOUND_SECONDS:
            over[name] = f"{max(seen) * 1000:.1f} ms"
    assert not over, over
