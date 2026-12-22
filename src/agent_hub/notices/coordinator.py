"""The jobs of the working mode `coordinator` as the hub hands them (ADR-1417 section 5, ADR-1316 P4).

- `listed`: for every task with the mode on whose newest main session runs on the requesting device and has ended its
  turn (`idle`, `suspended`), the task's current job while it is not delivered (`driver_state.order`, written by
  `agent_hub.coordinator.store.step`), with the hub's text (`agent_hub.coordinator.texts.text`). `prompt_id` is derived
  from the job and the session (`agent_hub.autofix.delivery.prompt_id`), so a repeated hand-over to the same session is
  the same prompt and the guest takes it once. The job of every other open pull request of the task (the driver
  state's `others`, ADR-1417 addendum "Every open pull request") is listed the same way, but one job of a task at a
  time: its oldest undelivered one, and none while a job of the task delivered after the session's newest transition
  has its turn still running (`_next`), so a second job never ends the turn of the first early.
- `outcome`: `delivered` sets the job's `delivered_at` once (`agent_hub.coordinator.store.delivered`); `held` and
  `refused` change nothing - the job stays listed. A job that is no job of the task's newest or of another open pull
  request of it (ADR-1417 addendum "Every open pull request"), of a session the device runs, is `404 not_found`. A
  repeated `delivered` of a job whose `delivered_at` the read already finds set is answered from that read,
  unchanged, without locking the mode's row: the lock made the repetition a write transaction with a durable commit of
  its own that changed nothing (ADR-1191 section 4; `delivered_at` is only ever set once, so a set one stays set).
  Otherwise the mode's row is waited for at most `LOCK_WAIT_MS` (ADR-1191); a held row answers `503` with
  `Retry-After` and the device reports again, and `store.delivered` decides under the lock, also for a report that
  raced another one past the read.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.autofix.delivery import prompt_id
from agent_hub.coordinator import store, texts
from agent_hub.coordinator.machine import Order, State
from agent_hub.errors import HubError, busy
from agent_hub.supervision.rules import DELIVERY_BOUND

KIND = "coordinator"
HOLD = DELIVERY_BOUND
"""How long a delivered job holds the next job of its task at most while no later transition of the session comes
(`_next`): the bound the hub's supervision gives a wake for its delivery, which the machine's delivery wait reuses as
well (`machine._unconfirmed`, ADR-1417 addendum "No silent stall")."""
LINE = "the coordinator of the task's pull request has a job for this session."
LOCK_WAIT_MS = 50
_NEWEST = (
    "JOIN LATERAL (SELECT s.id, s.device_id, s.state FROM hub.session s WHERE s.task_id = tm.task_id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1) s ON true"
)
_UNDELIVERED = "jsonb_typeof({state} -> 'order' -> 'delivered_at') = 'null'"
"""A state with a job whose `delivered_at` is not set (`null` only for an order object that names it so)."""
_HELD = (
    " AND NOT EXISTS (SELECT 1 FROM (SELECT tm.driver_state AS v UNION ALL SELECT o.value FROM"
    f" jsonb_each(coalesce(tm.driver_state -> '{store.OTHERS}', '{{}}'::jsonb)) o) d"
    " WHERE d.v -> 'order' ->> 'session_id' = s.id::text"
    " AND (d.v -> 'order' ->> 'delivered_at')::timestamptz >= coalesce(e.entered, '-infinity'::timestamptz)"
    " AND (d.v -> 'order' ->> 'delivered_at')::timestamptz > %s)"
)
"""A task whose job was delivered to the session after the hub received the session's newest transition, within
`HOLD`: that job's turn still runs (`_next`), so the task is left out in the statement itself and takes no room of the
limit (Review 1 of #2055)."""
_LISTED = (
    "SELECT tm.task_id, tm.driver_state, s.id, e.entered"
    f" FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id {_NEWEST}"
    # when the hub received the session's newest transition (the hub's clock, as `delivered_at`)
    " JOIN LATERAL (SELECT max(st.received_at) AS entered FROM hub.session_transition st"
    " WHERE st.session_id = s.id) e ON true"
    " WHERE tm.mode = %s AND tm.state = 'on' AND t.state <> 'closed' AND s.device_id = %s AND s.state = ANY(%s)"
    f" AND ({_UNDELIVERED.format(state='tm.driver_state')} OR EXISTS (SELECT 1 FROM"
    f" jsonb_each(coalesce(tm.driver_state -> '{store.OTHERS}', '{{}}'::jsonb)) o"
    f" WHERE {_UNDELIVERED.format(state='o.value')})){_HELD}"
    # the task with the oldest undelivered job first, its own or one under `others`
    f" ORDER BY LEAST(CASE WHEN {_UNDELIVERED.format(state='tm.driver_state')} THEN"
    " tm.driver_state -> 'order' ->> 'at' END, (SELECT min(o.value -> 'order' ->> 'at') FROM"
    f" jsonb_each(coalesce(tm.driver_state -> '{store.OTHERS}', '{{}}'::jsonb)) o"
    f" WHERE {_UNDELIVERED.format(state='o.value')})), tm.task_id LIMIT %s"
)
"""The tasks with a job not delivered: of the task's newest pull request or of another open one of it (the addendum
"Every open pull request")."""


def _states(value: dict[str, Any]) -> list[State]:
    """The states of the driver state: the task's newest pull request's, then those of its other open ones."""
    own = {key: item for key, item in value.items() if key != store.OTHERS}
    found = [State.of(own)] if own else []
    return found + [State.of(item) for item in (value.get(store.OTHERS) or {}).values() if isinstance(item, dict)]


def listed(connection: Any, device: UUID, limit: int, now: datetime) -> list[dict[str, Any]]:
    """At most `limit` jobs the device is to hand now (module docstring), the oldest first: the room the route's answer
    leaves (`routes._listed`); none for a `limit` below one. One job of a task at a time (`_next`): a task with several
    open pull requests that each have a job hands its oldest one, and the next one only once the session's turn of that
    job has ended, or `HOLD` after its delivery at the latest (ADR-1417 section 3: one bounded job at a time; Review 2
    of #1958, Review 1 of #2055). A held task is left out by the statement (`_HELD`), so it takes no room of `limit`."""
    since = now - HOLD
    params = (store.MODE, device, list(store.TURN_ENDED), since, max(limit, 0))
    rows = connection.execute(_LISTED, params).fetchall()
    found: list[tuple[datetime, dict[str, Any]]] = []
    for _task, value, session, entered in rows:
        state = _next(_states(value), session, entered, since)
        if state is None:
            continue
        order = cast(Order, state.order)
        item = {
            "id": str(order.id),
            "kind": KIND,
            "session_id": str(session),
            "prompt_id": str(prompt_id(order.id, session)),
            "text": texts.text(order, cast(str, state.repo), cast(int, state.number)),
            "line": LINE,
            "covers": [str(order.id)],
        }
        found.append((order.at, item))
    found.sort(key=lambda pair: pair[0])  # the oldest job first, of the tasks the device runs
    return [item for _at, item in found[: max(limit, 0)]]


def _next(states: list[State], session: UUID, entered: datetime | None, since: datetime) -> State | None:
    """The state whose job the task's session is to take now: none while a job of the task was delivered to this
    session after the hub received its newest transition (`entered`, the hub's clock as `delivered_at`) and after
    `since` (`HOLD` before now) - that job's turn still runs, and a second prompt would end it early (Review 2 of
    #1958); a job counted delivered by its result (`machine._unconfirmed`, no session) holds nothing, and a hold ends
    after `HOLD` also when no later transition comes (a report written after the transition that ended the turn, a
    prompt that started no turn; Review 1 of #2055) -; else the state of the task's oldest undelivered job. The
    statement leaves the held tasks out already (`_HELD`); this is the same rule on the row read."""
    delivered = [
        s.order.delivered_at
        for s in states
        if s.order is not None and s.order.delivered_at is not None and s.order.session_id == session
    ]
    newest = max(delivered) if delivered else None
    if newest is not None and newest > since and (entered is None or newest >= entered):
        return None
    waiting = [s for s in states if s.order is not None and s.order.delivered_at is None]
    return min(waiting, key=lambda s: cast(Order, s.order).at) if waiting else None


def outcome(
    connection: Any, device: UUID, key: UUID, outcome: str, *, session: UUID, covers: list[UUID], now: datetime
) -> dict[str, Any]:
    """The device's outcome of the job `key` handed to `session` (module docstring)."""
    if covers != [key]:
        raise HubError("request_invalid", detail={"pointers": ["/covers"]})
    row = connection.execute(
        f"SELECT tm.task_id, tm.driver_state FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id {_NEWEST}"
        " WHERE tm.mode = %s AND tm.state = 'on' AND t.state <> 'closed' AND s.id = %s AND s.device_id = %s"
        " AND (tm.driver_state -> 'order' ->> 'id' = %s OR EXISTS (SELECT 1 FROM"
        f" jsonb_each(coalesce(tm.driver_state -> '{store.OTHERS}', '{{}}'::jsonb)) o"
        " WHERE o.value -> 'order' ->> 'id' = %s))",
        (store.MODE, session, device, str(key), str(key)),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    if outcome != "delivered":
        unchanged()
        return {"state": "open"}
    handed = next(state.order for state in _states(row[1]) if state.order is not None and state.order.id == key)
    if handed.delivered_at is not None:
        unchanged()  # a repeated report, answered from the read without a row lock (module docstring)
        return {"state": "delivered"}
    connection.execute(f"SET LOCAL lock_timeout = '{LOCK_WAIT_MS}ms'")
    try:
        changed = store.delivered(connection, row[0], key, session, now, device=device)
    except psycopg.errors.LockNotAvailable as held:
        raise busy() from held
    if not changed:
        unchanged()  # a repeated report
    return {"state": "delivered"}
