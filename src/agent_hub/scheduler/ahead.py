"""What the scheduler's worker reads for a waiting session before it takes any lock (ADR-3361, ADR-1191 section 4).

The worker places a waiting session (`agent_hub.scheduler.reschedule`) under the placement lock and, from its first
audited write on, the global audit lock, both held to the commit: every other placement and every audited writer waits
that long in one statement. At 1,000 candidates of one organization the hold took up to 145 ms, and most of it read what
no other placement changes: which devices open a subscription of the session, and the organization's subscriptions with
their verdicts and readings.

`Planned` gives the worker the same waiting sessions and plans each one right before its turn, in a transaction of its
own that takes no lock (`plan`):

- **the reach** (`load.Reached`): which usable device opens a subscription the session may run on;
- **the access** (`agent_hub.models.access.Ahead`): the decision looked at once as if the session were placed on the
  device the scheduler would choose now, the turn among equal devices included (`occupancy.coming_turn`).

Under the locks the worker reads again everything another placement or a person changes - the candidates with their
occupancy, reservations and pending sessions, the task's device, model and program, the placements on each subscription,
its limits - and checks with one statement that no list of subscriptions moved since (`access._taken`). It makes the
decision there; a plan only saves it reads. A plan for another device still gives the organization's subscriptions; one
whose list moved, or a session without a plan, is read in full under the locks as before.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.models import access
from agent_hub.scheduler import health, load, occupancy
from agent_hub.scheduler.core import Candidate, Placement, choose
from agent_hub.sessions import child_retry

OWNER = (
    "SELECT t.owner_id FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    " WHERE s.id = %s AND s.device_id IS NULL AND s.state = 'requested' AND t.state <> 'closed'"
)
"""The owner of a session that still waits for a device: two probes of primary keys."""


@dataclass(frozen=True)
class Plan:
    """What `plan` read for the waiting session `session`."""

    session: UUID
    reached: load.Reached
    access: access.Ahead | None
    """None when no device would take the session now."""


_CURRENT: ContextVar[Plan | None] = ContextVar("agent_hub_scheduler_ahead", default=None)
"""The plan of the session whose turn it is (`Planned`)."""


def of(session_id: UUID) -> Plan | None:
    """The plan of the session whose turn it is, None when it has none."""
    found = _CURRENT.get()
    return found if found is not None and found.session == session_id else None


def plan(
    connection: Any, session_id: UUID, task_id: UUID, wg: UUID, *, now: datetime, online_seconds: int
) -> Plan | None:
    """The plan of a waiting session (module docstring), None when it no longer waits or its workgroup has no candidate.
    It takes no lock; the filters and preferences are those of `reschedule._one`."""
    row = connection.execute(OWNER, (session_id,)).fetchone()
    found = [] if row is None else load.candidates(connection, wg, now, online_seconds, reserved_now=False)
    if row is None or not found:
        return None
    turn = occupancy.coming_turn(connection)
    counted = [replace(item, turn=turn) for item in load.refreshed(connection, found, locked=False)]
    owned = load.held(connection, load.with_owner(connection, counted, row[0]), task_id, now, online_seconds)
    running = load.with_runtime(connection, owned, load.runtime_of(connection, task_id))
    running = load.with_model(connection, running, load.task_model(connection, task_id))
    fitting: list[Candidate] | None  # of a waiting child, by the lookup its turn makes; None for a main session
    if load.child_anywhere():
        child = child_retry.waiting(connection, session_id)
        fitting = None if child is None else child_retry.waiting_candidates(connection, child, running, now)
    else:
        fitting = child_retry.candidates(connection, session_id, running, now)
    if fitting is not None:
        pick, preferred = fitting, None
        avoid = health.avoided_child(connection, session_id)
    else:
        keyed = load.with_monitor_keys(connection, running, wg, task_id)
        pin = load.preference(connection, task_id, load.task_pin(connection, task_id), row[0], now)
        pick, preferred = load.pinned(keyed, load.mac_preference(connection, wg, pin, now))
        avoid = health.avoided(connection, session_id)
    reached = load.reached_ahead(connection, pick, wg, row[0], task=task_id, now=now)
    likely = choose(load.without(pick, reached.lacking), now=now, preferred=preferred, avoid=avoid)
    looked = None
    if isinstance(likely, Placement):
        looked = access.look_ahead(connection, session_id, UUID(likely.device_id), now)
    return Plan(session_id, reached, looked)


class Planned:
    """The waiting sessions of a pass (`(session, task, workgroup, ...)`), each planned right before it is handed out:
    its plan is `of` its ID until the next one is asked for. A session is planned once, so going over them again hands
    them out without a plan and reads nothing."""

    def __init__(self, context: Any, waiting: Sequence[tuple[Any, ...]], online_seconds: int) -> None:
        self._context, self._waiting, self._online = context, waiting, online_seconds
        self._done: set[UUID] = set()

    def __iter__(self) -> Iterator[tuple[Any, ...]]:
        try:
            for row in self._waiting:
                _CURRENT.set(self._plan(row))
                yield row
        finally:
            _CURRENT.set(None)

    def _plan(self, row: tuple[Any, ...]) -> Plan | None:
        session_id, task_id, wg = row[:3]
        if session_id in self._done:
            return None
        self._done.add(session_id)
        with transaction(self._context.pool) as connection:
            now = self._context.clock()
            return plan(connection, session_id, task_id, wg, now=now, online_seconds=self._online)
