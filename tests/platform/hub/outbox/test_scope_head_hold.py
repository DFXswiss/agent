"""U-HUB-outbox-scope-head (rule E-87, ADR-1191 sections 3 and 6): what a push does while it holds the scope head of
its workgroup.

The scope head of a workgroup (`hub.scope_head`) is the one row every event of the workgroup takes its `scope_seq`
from: a push holds it from the call that creates and locks it (`agent_hub.events.store._lock_heads`) to its commit, and
every other push, registration and event of the workgroup waits for it meanwhile. Measured on the push's thread: the
statements the push runs from that call to its commit, its commit included. Held: their number does not grow with the
events of the push (the heads, the second look for replays, the increments, the rows with their notifications and the
bookkeeping are one statement each), every event of the push gets its `scope_seq` without a gap and in the order of
the push, and every body of the push is checked before the lock.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from agent_hub.events import store
from agent_hub.http import timing
from agent_hub.outbox import bodies
from tests.platform.hub.outbox.support import Outbox

LOCKED_STATEMENTS = 9
"""The most statements a push of only events runs from the lock of its scope heads to its commit: the creation and the
lock of the heads, the second look for replays, the increments, the rows with their notifications, the release of the
event phase's savepoint, the receipts, the stream position and the commit."""


class Holds:
    """The statements of the push between the lock of its scope heads and its commit (module docstring), and the
    bodies checked while the lock was held."""

    def __init__(self) -> None:
        self.found: list[int] = []
        self.parsed_under_lock = 0
        self._local = threading.local()

    def locked(self) -> None:
        owner = timing.CURRENT.get()
        self._local.begun = 0 if owner is None else owner.statements

    def holding(self) -> bool:
        return getattr(self._local, "begun", None) is not None

    def ended(self) -> None:
        begun = getattr(self._local, "begun", None)
        if begun is None:
            return
        self._local.begun = None
        owner = timing.CURRENT.get()
        self.found.append((0 if owner is None else owner.statements) - begun)


@pytest.fixture
def holds(monkeypatch: pytest.MonkeyPatch) -> Holds:
    found = Holds()
    lock_heads, done, parse = store._lock_heads, timing.statement_done, bodies.parse

    def measured_lock(*args: Any, **kwargs: Any) -> Any:
        found.locked()
        return lock_heads(*args, **kwargs)

    def measured_done(query: Any, seconds: float, **kwargs: Any) -> None:
        done(query, seconds, **kwargs)
        # the route's transaction commits when its block ends, on the thread of the push: the hold ends with it
        if kwargs.get("command") and timing.command_shape(query).text == "COMMIT":
            found.ended()

    def measured_parse(*args: Any, **kwargs: Any) -> Any:
        if found.holding():
            found.parsed_under_lock += 1
        return parse(*args, **kwargs)

    monkeypatch.setattr(store, "_lock_heads", measured_lock)
    monkeypatch.setattr(timing, "statement_done", measured_done)
    monkeypatch.setattr("agent_hub.outbox.process.parse", measured_parse)
    return found


@pytest.mark.parametrize("events", [1, 40])
def test_a_push_runs_a_fixed_number_of_statements_under_the_scope_head(
    outbox: Outbox, holds: Holds, events: int
) -> None:
    sessions = [outbox.session()[1] for _ in range(3)]
    ids: list[str] = []
    items = []
    for seq in range(1, events + 1):
        event = outbox.scene.session_event(outbox.device, sessions[seq % 3])
        ids.append(event["header"]["id"])
        items.append(outbox.event(seq, event))
    assert {status for _seq, status, _error in outbox.statuses(*items)} == {"ok"}
    assert len(holds.found) == 1
    assert holds.found[0] <= LOCKED_STATEMENTS, f"statements under the scope head: {holds.found}"
    assert holds.parsed_under_lock == 0
    rows = outbox.desk.rows(
        "SELECT id::text, scope_seq FROM hub.event WHERE scope_id = %s ORDER BY scope_seq", outbox.desk.wg
    )
    assert [row[0] for row in rows] == ids
    assert [row[1] for row in rows] == list(range(1, events + 1))


def test_the_events_of_two_pushes_follow_each_other_without_a_gap(outbox: Outbox, holds: Holds) -> None:
    session = outbox.session()[1]
    first = [outbox.scene.session_event(outbox.device, session) for _ in range(3)]
    second = [outbox.scene.session_event(outbox.device, session) for _ in range(4)]
    assert {status for _seq, status, _error in outbox.statuses(*map(outbox.event, (1, 2, 3), first))} == {"ok"}
    # the second push repeats the last item of the first (a resend) and brings four new events
    fresh = (outbox.event(seq, event) for seq, event in zip((4, 5, 6, 7), second, strict=True))
    pushed = [outbox.event(3, first[2]), *fresh]
    statuses = outbox.statuses(*pushed)
    assert statuses == [(3, "replayed", None), *((seq, "ok", None) for seq in (4, 5, 6, 7))]
    rows = outbox.desk.rows(
        "SELECT id::text, scope_seq FROM hub.event WHERE scope_id = %s ORDER BY scope_seq", outbox.desk.wg
    )
    assert [row[0] for row in rows] == [event["header"]["id"] for event in [*first, *second]]
    assert [row[1] for row in rows] == list(range(1, 8))
    assert max(holds.found) <= LOCKED_STATEMENTS
