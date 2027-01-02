"""The jobs of the working mode `coordinator` as the hub hands them (ADR-1417 section 5, ADR-1316 P4).

- `listed`: for every task with the mode on whose newest main session runs on the requesting device and has ended its
  turn (`idle`, `suspended`), its jobs that are not delivered (`driver_state.order` and the driver state's `others`,
  written by `agent_hub.coordinator.store.step`), with the hub's text (`agent_hub.coordinator.texts.text`). While the
  hub leads, a session whose turn runs (`working`) gets them too (ADR-3486): the guest tells it that an instruction
  waits, and its turn ends. Not a job that waits for that turn (`machine.Order.parked`). A session that took a job
  whose turn has not begun yet (`_begins`) is told as one in a turn to go on with it (`texts.MID_TURN`).
  All jobs of one session are one prompt (`texts.prompt`): `covers` names them, `id` is the oldest, and `prompt_id` is
  derived from it and the session (`agent_hub.autofix.delivery.prompt_id`), so a repeated hand-over to the same session
  is the same prompt and the guest takes it once. The device reports a prompt the session took before for
  exactly the jobs it held (`agent_runner.notices.delivery.taken`), so a job that came later is listed again. What
  does not fit one prompt (`texts.TEXT_MAX`) is a further one. No job is listed while the early-stop check may still
  continue the session (ADR-1417 addendum "An early stop no job continues"): the device takes a job before a
  continuation, and a hand-back, an urgent job or one ordered before the person's instruction does not wait for the end
  of the turn. A job for the rows of the heavy runs is listed only while
  the kept facts of its head still say that the head waits for these rows alone (`store.rows_waited`, ADR-3478): a light
  check may have started again or gone red since the pass that ordered it, and the next pass withdraws it then. A job
  `rerun` is listed only while they still name every run of it as red at the attempt the job names (`machine.stands`,
  ADR-4700 point 10): a session that got it later could start a third attempt, or retry a run that passed. Where only a
  part is red, the next pass takes the others out first. For one offered again after its session was lost only facts
  from after that offer count, or ones built 15 minutes after it (`machine.proves`). Once its wait for that proof is
  over it is listed without it (`machine.Order.unproven`). A job the facts hid in the newest pass (`State.hidden_since`)
  is not listed until a pass shows it, which tells the device (`store._rows`), and takes no place in the list: it is
  left out before the limit, so tasks whose jobs wait for hours keep no other task's job from the device.
- `outcome`: `delivered` sets the `delivered_at` of each job of `covers` once (`agent_hub.coordinator.store.delivered`);
  `held` and `refused` change nothing - the jobs stay listed. When none of them is a job of the task's newest or of
  another open pull request of it (ADR-1417 addendum "Every open pull request"), of a session the device runs, it is
  `404 not_found`; one that is no job any more beside others that are changes nothing. When the hub cannot read the
  state of a job reported (`agent_hub.coordinator.failing`), `delivered` answers `503` as for a held row, so it is
  reported again until the state is readable or given up; what it says of the other jobs is kept at once (`AGAIN`),
  since a job that stayed listed without the unreadable one would be another prompt and handed a second time. A
  repeated `delivered` of jobs whose `delivered_at` the read already finds set is answered from that read,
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

from collections.abc import Iterable, Iterator
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.audit.recorder import unchanged
from agent_hub.autofix.delivery import prompt_id
from agent_hub.coordinator import store, texts
from agent_hub.coordinator.failing import FAILED, readable
from agent_hub.coordinator.machine import CLOSED, HANDED_BACK, QUICK, Order, State, outdated
from agent_hub.earlystop import store as earlystop
from agent_hub.errors import HubError, busy
from agent_hub.supervision.rules import DELIVERY_BOUND

KIND = "coordinator"
LINE = "the coordinator of the task's pull requests has work for this session."
AGAIN = "again"
"""The answer of `outcome` when a job of the report is that of a state the hub cannot read: what the report says of the
others is kept, and once that is committed the route answers `503`, so the device reports all of them again."""
LOCK_WAIT_MS = 50
_NEWEST = (
    "JOIN LATERAL (SELECT s.id, s.device_id, s.state FROM hub.session s WHERE s.task_id = tm.task_id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1) s ON true"
)
_UNDELIVERED = (
    "(jsonb_typeof({state} -> 'order' -> 'delivered_at') = 'null'"
    " AND {state} -> 'hidden_since' IS NULL"
    f" AND (s.state <> '{store.WORKING}'"
    " OR {state} -> 'order' -> 'leads' = 'true' AND {state} -> 'order' -> 'parked' IS NULL))"
)
"""A state with a job whose `delivered_at` is not set (`null` only for an order object that names it so), that the facts
did not hide in the newest pass (`_listable`) and that the session may get now (`_due`)."""
_BEGAN = (
    "(SELECT max(tr.received_at) FROM hub.session_transition tr WHERE tr.session_id = s.id AND tr.state = 'working')"
)
"""When the hub received the session's newest `working`, through the index `session_transition_working`."""
_LISTED = (
    f"SELECT s.state, tm.driver_state, s.id, {_BEGAN}, tm.task_id"
    f" FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id {_NEWEST}"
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


def _kept(value: dict[str, Any]) -> list[dict[str, Any]]:
    """The states of the driver state as they are stored: the task's newest pull request's, then those of its other
    open ones."""
    own = {key: item for key, item in value.items() if key not in (store.OTHERS, FAILED)}
    others = [item for item in (value.get(store.OTHERS) or {}).values() if isinstance(item, dict)]
    return [own, *others] if own else others


def _states(value: dict[str, Any]) -> list[State]:
    """The states of the driver state (`_kept`); one the machine cannot read holds no job a session could get, and
    stops no other (`failing`)."""
    return [state for item in _kept(value) if (state := readable(item)) is not None]


def _unread(value: dict[str, Any], named: list[str]) -> bool:
    """Whether one of the jobs `named` is that of a state the machine cannot read (`failing`), so a report of its
    delivery cannot be kept yet."""
    held = [item for item in _kept(value) if isinstance(item.get("order"), dict) and item["order"].get("id") in named]
    return any(readable(item) is None for item in held)


def listed(
    connection: Any,
    device: UUID,
    limit: int,
    now: datetime,
    *,
    classes: bool = False,
    outside: bool = False,
    hub: bool = False,
    records: bool = False,
    continued: datetime | None = None,
    triage: bool = False,
) -> list[dict[str, Any]]:
    """At most `limit` prompts the device is to hand now (module docstring), the one with the oldest job first: the room
    the route's answer leaves (`routes._listed`); none for a `limit` below one. `now` is the time of the request.
    `classes` is the switch `finding_classes` of the hub, which the review prompts follow (`texts.text`, ADR-2294);
    `outside` is `agent_hub.records.outside.on`, which the hand-back follows (`texts.HAND_BACK_OUTSIDE`), and `hub`
    `agent_hub.records.outside_read.acting`, with which it names the hub's own Ready and merge there
    (`texts.HAND_BACK_OUTSIDE_HUB`). `records` is the switch `records_decide`: a review job ordered before it was on is
    left out then, and the next pass of the coordinator orders anew (`machine.outdated`), as is a job `quick_checks` of
    before ADR-3486. `continued` is the time of the request while the switch `work_through` is on: the jobs of a session
    whose early stop may still be continued then are left out (`earlystop.pending`); None while it is off.
    `triage` is the switch `coordinator_check_triage`, by which the checks of a head are judged."""
    turns = [*store.TURN_ENDED, store.WORKING]
    rows = connection.execute(_LISTED, (store.MODE, device, turns, max(limit, 0))).fetchall()
    waiting = set() if continued is None else earlystop.pending(connection, [row[2] for row in rows], continued)
    held = [() if row[2] in waiting else _states(row[1]) for row in rows]
    due = [(row[4], state) for row, states in zip(rows, held, strict=True) for state in states if _listable(state)]
    standing = store.rows_waited(connection, due, now, triage=triage)
    found: list[tuple[datetime, dict[str, Any]]] = []
    for (turn, _value, session, began, _task), states in zip(rows, held, strict=True):
        mid = turn == store.WORKING
        jobs = [
            (order, texts.text(order, state.repo, state.number, classes=classes, outside=outside, hub=hub))
            for state in states
            if (order := _due(state, mid=mid, records=records)) is not None
            and (not store.proved(order) or order.id in standing)
        ]
        jobs.sort(key=lambda job: job[0].at)
        # a finished pull request still counts: its base may move or a check turn red while another job runs
        several = sum(state.step not in (CLOSED, HANDED_BACK) for state in states) > 1 or len(jobs) > 1
        # only a hub that leads waits for a subagent that writes a head (`machine._authored`)
        parallel = several and any(order.leads for order, _text in jobs)
        busy = mid or _begins(states, session, began, now)
        for orders, text in _prompts(jobs, parallel=parallel, mid=busy):
            item = {
                "id": str(orders[0].id),
                "kind": KIND,
                "session_id": str(session),
                "prompt_id": str(prompt_id(orders[0].id, session)),
                "text": text,
                "line": LINE,
                "covers": [str(order.id) for order in orders],
            }
            found.append((orders[0].at, item))
    found.sort(key=lambda pair: pair[0])  # the oldest job first, whichever pull request of its task it is of
    return [item for _at, item in found[: max(limit, 0)]]


def _listable(state: State) -> bool:
    """The state holds a job not delivered yet that the newest pass did not hide (`_UNDELIVERED`)."""
    return state.waiting and state.hidden_since is None


def _due(state: State, *, mid: bool, records: bool) -> Order | None:
    """The job of the state a session may get now (module docstring); with `mid` one whose turn runs."""
    order = state.order if _listable(state) else None
    if order is None or order.kind == QUICK or (records and outdated(order)):
        return None
    return None if mid and (order.parked or not order.leads) else order


def _begins(states: Iterable[State], session: UUID, began: datetime | None, at: datetime) -> bool:
    """Whether the session took a job of the task within `DELIVERY_BOUND` before `at` whose turn the hub has not seen
    begin (as `store._running`)."""
    orders = [state.order for state in states if state.order is not None and state.order.session_id == session]
    return any(
        order.delivered_at is not None
        and order.delivered_at > at - DELIVERY_BOUND
        and (began is None or order.delivered_at >= store.in_ms(began))
        for order in orders
    )


def _prompts(jobs: list[tuple[Order, str]], *, parallel: bool, mid: bool) -> Iterator[tuple[list[Order], str]]:
    """The jobs of one session as its prompts, in their order: each holds as many as `texts.TEXT_MAX` takes, at least
    one. A single job so long that nothing fits beside it goes without what the prompt adds, since a device refuses a
    longer text. A prompt after the first one comes while the session works on that (`texts.MID_TURN`)."""
    while jobs:
        ways = [(count, parallel, mid) for count in range(len(jobs), 0, -1)] + [(1, False, mid), (1, False, False)]
        for count, with_parallel, with_mid in ways:
            text = texts.prompt([job[1] for job in jobs[:count]], parallel=with_parallel, mid=with_mid)
            if len(text) <= texts.TEXT_MAX:
                break
        yield [order for order, _text in jobs[:count]], text
        jobs, mid = jobs[count:], True


def outcome(
    connection: Any, device: UUID, key: UUID, outcome: str, *, session: UUID, covers: list[UUID], now: datetime
) -> dict[str, Any]:
    """The device's outcome of the prompt `key` with the jobs `covers` handed to `session` (module docstring)."""
    if key not in covers:
        raise HubError("request_invalid", detail={"pointers": ["/covers"]})
    named = [str(item) for item in covers]
    row = connection.execute(
        f"SELECT tm.task_id, tm.driver_state FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id {_NEWEST}"
        " WHERE tm.mode = %s AND tm.state = 'on' AND t.state <> 'closed' AND s.id = %s AND s.device_id = %s"
        " AND (tm.driver_state -> 'order' ->> 'id' = ANY(%s) OR EXISTS (SELECT 1 FROM"
        f" jsonb_each(coalesce(tm.driver_state -> '{store.OTHERS}', '{{}}'::jsonb)) o"
        " WHERE o.value -> 'order' ->> 'id' = ANY(%s)))",
        (store.MODE, session, device, named, named),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    if outcome != "delivered":
        unchanged()
        return {"state": "open"}
    orders = [state.order for state in _states(row[1]) if state.order is not None and state.order.id in covers]
    if not orders:
        raise busy()  # the state of no job reported can be read (`failing`), so nothing of the report can be kept yet
    answer = {"state": AGAIN if _unread(row[1], named) else "delivered"}
    if all(order.delivered_at is not None for order in orders):
        unchanged()  # a repeated report, answered from the read without a row lock (module docstring)
        return answer
    connection.execute(f"SET LOCAL lock_timeout = '{LOCK_WAIT_MS}ms'")
    try:  # the global audit lock before the mode's row, which the audit row of `store.delivered` needs after it
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        # read again under the lock: the session may have been replaced while the report waited (module docstring)
        newest = store.newest_main(connection, row[0])
        if newest is None or (newest[0], newest[2]) != (session, device):
            raise HubError("not_found")
        changed = store.delivered(connection, row[0], covers, session, now, device=device)
    except psycopg.errors.LockNotAvailable as held:
        raise busy() from held
    if not changed:
        unchanged()  # a repeated report
    return answer
