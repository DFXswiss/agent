"""The jobs of the working mode `coordinator` as the hub hands them (ADR-1417 section 5, ADR-1316 P4).

- `listed`: for every task with the mode on whose newest main session runs on the requesting device and has ended its
  turn (`idle`, `suspended`), the task's current job while it is not delivered (`driver_state.order`, written by
  `agent_hub.coordinator.store.step`), with the hub's text (`agent_hub.coordinator.texts.text`). `prompt_id` is derived
  from the job and the session (`agent_hub.autofix.delivery.prompt_id`), so a repeated hand-over to the same session is
  the same prompt and the guest takes it once. The job of every other open pull request of the task (the driver
  state's `others`, ADR-1417 addendum "Every open pull request") is listed the same way, each its own prompt; the hub
  gives a task one job at a time (`agent_hub.coordinator.store._one_job`), so the jobs of a task are listed one after
  another. No job is listed while the early-stop check may still continue the session (ADR-1417 addendum "An early stop
  no job continues"): the device takes a job before a continuation, and a hand-back, an urgent job or one ordered before
  the person's instruction does not wait for the end of the turn.
- `outcome`: `delivered` sets the job's `delivered_at` once (`agent_hub.coordinator.store.delivered`); `held` and
  `refused` change nothing - the job stays listed. A job that is no job of the task's newest or of another open pull
  request of it (ADR-1417 addendum "Every open pull request"), of a session the device runs, is `404 not_found`. A
  repeated `delivered` of a job whose `delivered_at` the read already finds set is answered from that read,
  unchanged, without locking the mode's row: the lock made the repetition a write transaction with a durable commit of
  its own that changed nothing (ADR-1191 section 4; `delivered_at` is only ever set once, so a set one stays set).
  Otherwise the global audit lock and then the mode's row are waited for at most `LOCK_WAIT_MS` each (ADR-1191); a
  held one answers `503` with `Retry-After` and the device reports again, and `store.delivered` decides under the
  locks, also for a report that raced another one past the read. Every start of a main session is audited, so under
  the audit lock the newest one is read again: a session replaced while its report waited for the lock
  (`agent_hub.coordinator.untaken`, ADR-3370) is answered `404` like every older one, and the job, whose ID stays the
  same, remains for the new session. The audit lock comes first, the one order of
  `agent_hub.sessions.taskstate`: a writer of the mode's row under the audit lock (a switch of the mode,
  `agent_hub.modes.store`, after `lock_task`) waits for that row, so a report that held the row and then waited for the
  audit lock of its audit row crossed it, and one of the two waited out its lock timeout.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.audit.recorder import unchanged
from agent_hub.autofix.delivery import prompt_id
from agent_hub.coordinator import store, texts
from agent_hub.coordinator.machine import State, outdated
from agent_hub.earlystop import store as earlystop
from agent_hub.errors import HubError, busy

KIND = "coordinator"
LINE = "the coordinator of the task's pull request has a job for this session."
LOCK_WAIT_MS = 50
_NEWEST = (
    "JOIN LATERAL (SELECT s.id, s.device_id, s.state FROM hub.session s WHERE s.task_id = tm.task_id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1) s ON true"
)
_UNDELIVERED = "jsonb_typeof({state} -> 'order' -> 'delivered_at') = 'null'"
"""A state with a job whose `delivered_at` is not set (`null` only for an order object that names it so)."""
_LISTED = (
    f"SELECT tm.task_id, tm.driver_state, s.id FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id {_NEWEST}"
    " WHERE tm.mode = %s AND tm.state = 'on' AND t.state <> 'closed' AND s.device_id = %s AND s.state = ANY(%s)"
    f" AND ({_UNDELIVERED.format(state='tm.driver_state')} OR EXISTS (SELECT 1 FROM"
    f" jsonb_each(coalesce(tm.driver_state -> '{store.OTHERS}', '{{}}'::jsonb)) o"
    f" WHERE {_UNDELIVERED.format(state='o.value')}))"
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


def listed(
    connection: Any,
    device: UUID,
    limit: int,
    *,
    classes: bool = False,
    outside: bool = False,
    hub: bool = False,
    records: bool = False,
    continued: datetime | None = None,
) -> list[dict[str, Any]]:
    """At most `limit` jobs the device is to hand now (module docstring), the oldest first: the room the route's answer
    leaves (`routes._listed`); none for a `limit` below one. A task with several open pull requests has its jobs one
    after another (`agent_hub.coordinator.store._one_job`), each its own prompt. `classes` is the switch
    `finding_classes` of the hub, which the review prompts follow (`texts.text`, ADR-2294); `outside` is
    `agent_hub.records.outside.on`, which the hand-back follows (`texts.HAND_BACK_OUTSIDE`), and `hub`
    `agent_hub.records.outside_read.acting`, with which it names the hub's own Ready and merge there
    (`texts.HAND_BACK_OUTSIDE_HUB`). `records` is the switch `records_decide`: a review job ordered before it was on is
    left out then, and the next pass of the coordinator orders anew (`machine.outdated`). `continued` is the time of the
    request while the switch `work_through` is on: the jobs of a session whose early stop may still be continued then
    are left out (`earlystop.pending`); None while it is off."""
    rows = connection.execute(_LISTED, (store.MODE, device, list(store.TURN_ENDED), max(limit, 0))).fetchall()
    waiting = set() if continued is None else earlystop.pending(connection, [row[2] for row in rows], continued)
    found: list[tuple[datetime, dict[str, Any]]] = []
    for _task, value, session in rows:
        for state in () if session in waiting else _states(value):
            order = state.order
            if order is None or order.delivered_at is not None or (records and outdated(order)):
                continue
            item = {
                "id": str(order.id),
                "kind": KIND,
                "session_id": str(session),
                "prompt_id": str(prompt_id(order.id, session)),
                "text": texts.text(
                    order, cast(str, state.repo), cast(int, state.number), classes=classes, outside=outside, hub=hub
                ),
                "line": LINE,
                "covers": [str(order.id)],
            }
            found.append((order.at, item))
    found.sort(key=lambda pair: pair[0])  # the oldest job first, whichever pull request of its task it is of
    return [item for _at, item in found[: max(limit, 0)]]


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
    try:  # the global audit lock before the mode's row, which the audit row of `store.delivered` needs after it
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        # read again under the lock: the session may have been replaced while the report waited (module docstring)
        newest = store.newest_main(connection, row[0])
        if newest is None or (newest[0], newest[2]) != (session, device):
            raise HubError("not_found")
        changed = store.delivered(connection, row[0], key, session, now, device=device)
    except psycopg.errors.LockNotAvailable as held:
        raise busy() from held
    if not changed:
        unchanged()  # a repeated report
    return {"state": "delivered"}
