"""The next attempt of a subagent a device refused for lack of capacity, on the parent's device (the owner's order of
2026-12-15: "abgelehnte Kinder auf ein anderes Gerät legen bzw. erneut versuchen, und der Session einen klaren Grund
melden").

A device fails a child `failed` with `capacity_exhausted` when it has no room for the child's VM. A hub that knows it
(this runner announces `FEATURE`) creates the child's next attempt on another device (`agent_hub.sessions.child_retry`)
and lists it in `remote_children` with `retry_of` - the first child of the chain, the session ID the parent holds -,
its `operation_id` and the `reason` it waits. This area follows the chain:

- the hub withdraws a start that does not end in time the same way (`stalled`, ADR-2928): the child before it never
  ran, and the hub decides about it as about a refused one (`RETRIED`);
- which ends the hub decides about it says itself (`reasons`: `retry_reasons` of the device state, which a hub sends
  to a runner that announced `REASONS_FEATURE`), so this device keeps no list of them beyond the two it knew before
  the hub named them. The first further one is `device_shutdown`: the start of a child that a restart of this daemon
  cut off (`controller.Subagents._interrupted`), which the hub starts again on a device with room. An older hub
  names nothing and decides nothing about such a child: its end counts at once, as before;
- the hub may place an attempt on the parent's own device too (ADR-2928): `remote.Remote` starts it by the request of
  its own operation, and it is a session row here besides its row of the chain (`adopt`);
- `record` (from `remote.Remote.reconcile`): a listed attempt of a child of a session here becomes a
  `runner.remote_child` row with `retry_of`, and the request moves to it as its first instruction (its row of
  `runner.subagent_instruction`), as for a child the hub placed on another device at once;
- `current` (from `controller.Subagents.view`, `turns.Turns.instruct`, `turns.Turns.stop`): the newest attempt of the
  chain of a child ID, so `get_subagent_result`, `subagent.instruct` and `subagent.stop` with the first child's ID act
  on the attempt (the answer of `get_subagent_result` keeps the ID asked for);
- `waits` (from the view and the end ping): the hub decides in the refusal's transaction whether an attempt follows
  and says so in `refused_children` of the device state (the refused child with `attempt_id`, or without one); this
  device keeps no clock of its own (E-76, ADR-820). The hub lists a decision as long as the parent has not ended,
  whenever this device reads its state; `keep` stores it with the session once first seen
  (`runner.session.retry_decided`), so it also counts after a restart of this daemon and after the parent's end, and a
  missing one means only "not decided yet". A local child that a device refused for capacity before it ever started
  (`runner.session.failure_reason`, `ready_at` NULL) the hub has not decided about yet - it has not received its end -
  is answered `requested` with a cause that promises no retry (`undecided`) and its end is not pinged; with an
  attempt its own end is
  never pinged (the attempt's turns and end are), without one its end counts as before (`alone`: no other device can
  take it). A hub without the field (an older one) decides nothing: the end counts at once;
- `explained`: the answer of a failed child, and of a child that waits for capacity, carries `reason` (`{code,
  detail?}`) and `cause` for a guest with the contract change `SUBAGENT-RETRY` (`guest_features.SUBAGENT_RETRY`); an
  older guest gets its answer as before (it would refuse the fields);
- `turn_refused`: a child whose last turn the model provider refused, while the platform still continues it, is answered
  `idle` with the `cause` of its wait (ADR-4686), and so is a child without a model access;
- `rests_elsewhere`: the same for a child on another device, from the `wait` the hub lists for it; without one it is
  answered `unknown`, never `working`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

from agent_runner.model.orders import Order
from agent_runner.sessions.records import LocalSession, time_text
from agent_runner.subagents import guest_features

FEATURE = "subagent.retry"
"""The device feature this runner announces (`sync.ws.FEATURES`): it follows the hub's attempts of a refused child."""
REASON = "capacity_exhausted"
STALLED = "stalled"
RETRIED = frozenset({REASON, STALLED})
"""The reasons of a child that never worked which the hub follows with an attempt: a device had no room for it, or its
start did not end in time and the hub withdrew it (ADR-2928, `agent_runner.sessions.start`)."""
FIELD = "refused_children"
"""The hub's decisions about refused children in the device state (contracts/changes/SUBAGENT-RETRY.md)."""
REASONS_FEATURE = "subagent.retry_reasons"
"""The device feature this runner announces (`sync.ws.FEATURES`): it takes the reasons the hub decides about from the
device state (`reasons`)."""
REASONS_FIELD = "retry_reasons"
"""The reasons of a child's end the hub decides an attempt for, in the device state (`reasons`)."""
SHUTDOWN = "device_shutdown"
"""The end of a start that a restart of this daemon cut off (`controller.Subagents._interrupted`)."""
CAUSE_WAITING = (
    "The device had no {what} for this subagent ({code}); the platform tries it again on another device and starts it"
    " as soon as one has room."
)
CAUSE_WAITING_DEVICE = (
    "No eligible device can take this subagent now ({code}); the platform starts it on another device as soon as one"
    " has room."
)
"""A child that waits since its registration for another reason than capacity (rule E-92, contracts/changes/E-92-V5.md):
the hub's typed reason, never a device without room it did not have."""
UNDECIDED = "access_pending"
"""The reason of a child that has its device and waits for the hub's decision of its model access
(`agent_hub.models.pending.UNDECIDED`, contracts/changes/SUBAGENT-START-WAITING.md)."""
CAUSE_WAITING_ACCESS = (
    "The subagent has its device; the hub has not decided its model access yet ({code}). It starts by itself once that"
    " is decided."
)
CAUSE_STARTING = "Another device starts this subagent and has not reported the start yet."
"""A child placed on another device for which the hub names no reason to wait."""
CAUSE_WAITING_STALLED = (
    "The subagent did not start in time on its device ({code}); the platform starts it on another device as soon as one"
    " has room."
)
CAUSE_UNDECIDED_STALLED = (
    "The subagent did not start in time on its device ({code}); the hub has not decided yet whether another device"
    " takes it."
)
CAUSE_UNDECIDED = (
    "The device had no {what} for this subagent ({code}); the hub has not decided yet whether another device takes it."
)
CAUSE_WAITING_SHUTDOWN = (
    "A restart of the device's runner cut the start of this subagent off ({code}); the platform starts it again as"
    " soon as a device has room."
)
CAUSE_UNDECIDED_SHUTDOWN = (
    "A restart of the device's runner cut the start of this subagent off ({code}); the hub has not decided yet whether"
    " the platform starts it again."
)
CAUSE_UNDECIDED_AGAIN = (
    "The subagent ended before it started to work ({code}); the hub has not decided yet whether the platform starts it"
    " again."
)
"""A child the hub has not decided about that ended with a reason only the hub names (`reasons`), for which this
runner has no sentence of its own."""
CAUSE_FAILED = "The subagent failed ({code}{detail})."
CAUSE_FAILED_CAPACITY = "The subagent could not start: the device had no {what} for it ({code}{detail})."
CAUSE_ALONE = " No other device of the workgroup can take it, so the platform does not try it again."
CAUSE_ENDED = " The platform does not start it again."
"""The hub decided no attempt for a child that ended with another reason than capacity: whether a device could take it
is only one of the hub's conditions then (its parent's device, or the hub wanted it stopped), so the sentence names
none."""
RESTING = frozenset({"idle", "suspended"})
"""The states of a live child between two turns."""
STARTS_S = 60.0
"""How long after its time a next try still counts as starting (the hub's `derive.RETRY_STARTS_S`)."""
LOGIN = "authentication_failed"
CAUSE_REFUSED = (
    "The model provider refused the subagent's last request ({code}), so it waits since {since}; the platform continues"
    " its turn at about {due}. Its instructions stay in the queue."
)
CAUSE_LOGIN = (
    "The model provider refused the subagent's sign-in ({code}), so it waits since {since} until a person signs in"
    " again; the platform then continues its turn by itself. Its instructions stay in the queue."
)
CAUSE_MISSING = (
    "No model access serves the subagent ({code}) since {since}: its credential is gone or its sign-in was refused, and"
    " no other access is allowed for it. The platform goes on with it by itself once an access serves it again. Its"
    " instructions stay in the queue."
)
CAUSE_USED_UP = (
    "Every model access the subagent may use is used up ({code}) since {since}; the platform hands it its next"
    " instruction once one is free again. Its instructions stay in the queue."
)
CAUSE_REFUSED_OPEN = (
    "The model provider refused the subagent's last request ({code}), so it waits since {since}; no time of its next"
    " try is known. Its instructions stay in the queue."
)
CAUSE_LISTED = "The subagent waits since {since} ({code}). Its instructions stay in the queue."
"""A wait the hub names for another reason than those this runner has a sentence for."""
CAUSE_UNNAMED = (
    "The hub lists the subagent as {state} on another device and names nothing it waits for, so it is not known whether"
    " its instruction runs: the instruction or its result may be on the way, or the hub or the subagent's device is"
    " too old to name a wait."
)
LISTED_CAUSES = {
    "model_authentication_failed": CAUSE_LOGIN,
    "model_access_unavailable": CAUSE_MISSING,
    "model_quota_exhausted": CAUSE_USED_UP,
}
LISTED_REFUSALS = frozenset({"model_rate_limit", "model_overloaded", "model_server_error"})
"""The reasons of `wait` in `remote_children` that a time of the next try may follow (`until`)."""
WAIT_FIELD = "wait"
UNKNOWN = "unknown"
WHAT = {"disk": "disk space", "memory": "memory", "turn": "room while requests of another kind went first"}


def reasons(desired: Mapping[str, Any] | None) -> frozenset[str]:
    """The reasons of a child's end the hub decides an attempt for: `RETRIED`, and those `retry_reasons` of the device
    state names beside them (module docstring). A hub without the field names none beside them; neither does a field
    that is no list, and an item that is no text is left out (`check_reasons` logs both)."""
    found = (desired or {}).get(REASONS_FIELD)
    if not isinstance(found, list):
        return RETRIED
    return RETRIED | {item for item in found if isinstance(item, str)}


def check_reasons(desired: Mapping[str, Any] | None, log: Callable[[str], None]) -> None:
    """Log a `retry_reasons` of the device state that `reasons` cannot read as the hub sent it: a field that is no
    list (`cause=not_list`; the device then waits only after the two reasons of `RETRIED`) or an item that is no text
    (`cause=not_text`; left out). A missing decision is logged (`decision_missing`), as the device treats every value
    of the device state it cannot read (`listed_reason`); an absent field is none - the contract allows its omission."""
    found = desired or {}
    if REASONS_FIELD not in found:
        return
    value = found[REASONS_FIELD]
    if not isinstance(value, list):
        log(f"decision_missing field={REASONS_FIELD} cause=not_list")
    elif not all(isinstance(item, str) for item in value):
        log(f"decision_missing field={REASONS_FIELD} cause=not_text")


def refused(child: LocalSession, desired: Mapping[str, Any] | None = None) -> bool:
    """A child that ended before it ever started with a reason the hub decides an attempt for (module docstring,
    `reasons`): a device refused it for capacity, the hub withdrew its start, or - for a hub that names it in
    `desired` - a restart of this daemon cut its start off."""
    return child.depth > 0 and child.failure_reason in reasons(desired) and child.ready_at is None


def decisions(desired: Mapping[str, Any] | None) -> dict[str, str | None] | None:
    """The hub's decisions by refused child (`refused_children`): the attempt's ID, or None when no attempt follows;
    None for a hub that sends no such field (it decides nothing this device could wait for)."""
    found = (desired or {}).get(FIELD)
    if not isinstance(found, list):
        return None
    return {
        str(item["session_id"]): item.get("attempt_id")
        for item in found
        if isinstance(item, Mapping) and isinstance(item.get("session_id"), str)
    }


ATTEMPT = "attempt"
NONE = "none"


async def keep(conn: AsyncConnection[Any], desired: Mapping[str, Any] | None) -> None:
    """Keep the hub's decisions of `refused_children` with the sessions here, once first seen
    (`runner.session.retry_decided`): a missing entry must mean only "not decided yet", also after a restart of this
    daemon and after the parent's end, when the hub no longer lists it (module docstring)."""
    found = decisions(desired) or {}
    by_value: dict[str, list[str]] = {ATTEMPT: [], NONE: []}
    for child_id, attempt in found.items():
        by_value[ATTEMPT if attempt else NONE].append(child_id)
    for value, ids in by_value.items():
        if ids:
            await conn.execute(
                "UPDATE runner.session SET retry_decided = %s WHERE id = ANY(%s::uuid[]) AND retry_decided IS NULL"
                " AND depth > 0",
                (value, ids),
            )


def decided(child: LocalSession, desired: Mapping[str, Any] | None) -> str | None:
    """The hub's decision about a refused child: the kept one, else the one the device state lists now (before `keep`
    ran for it); None: not decided yet."""
    if child.retry_decided is not None:
        return child.retry_decided
    found = decisions(desired) or {}
    if child.id not in found:
        return None
    return ATTEMPT if found[child.id] else NONE


def waits(child: LocalSession, desired: Mapping[str, Any] | None) -> bool:
    """A refused local child the hub has not decided about yet, from a hub that decides (module docstring)."""
    return refused(child, desired) and decisions(desired) is not None and decided(child, desired) is None


def attempted(child: LocalSession, desired: Mapping[str, Any] | None) -> bool:
    """A refused local child the hub tries again (module docstring)."""
    return refused(child, desired) and decided(child, desired) == ATTEMPT


def alone(child: LocalSession, desired: Mapping[str, Any] | None) -> bool:
    """A refused local child the hub decided not to try again: no other device can take it (module docstring)."""
    return refused(child, desired) and decided(child, desired) == NONE


def reason_of(code: str, detail: str | None) -> dict[str, str]:
    """`reason` of an answer (`contracts/mcp/objects.json#/$defs/subagent_reason`)."""
    return {"code": code} if not detail else {"code": code, "detail": detail}


def listed_reason(entry: Mapping[str, Any], child_id: str, log: Callable[[str], None]) -> str | None:
    """The `reason` of a child's entry in `remote_children` exactly as the hub named it: a text is passed on unchanged,
    whatever code it is (this device keeps no list of the hub's reasons, and checks a text no further than the entry's
    other fields, `retry_of`, `operation_id` and `session_id`, which it takes as any text); a field that is present but
    no text - `null` included - is a missing decision, logged (`decision_missing field=reason cause=not_text`) and
    passed on as none, as the device treats a value of the device state it cannot read (`agent_runner.vm.pool.
    warm_pool_unreadable`); None without the field (the contract allows its omission)."""
    if "reason" not in entry:
        return None
    reason = entry["reason"]
    if isinstance(reason, str):
        return reason
    log(f"decision_missing field=reason child_session_id={child_id} cause=not_text")
    return None


def cause_of(code: str, detail: str | None, *, waiting: bool, single: bool = False, undecided: bool = False) -> str:
    """`cause` of an answer: one English sentence, two for a refused child no other device can take (`single`); for a
    refused child the hub has not decided about yet (`undecided`) one that promises no retry. For a child that waits
    the sentence is chosen only from the code the hub sent: `capacity_exhausted` (`REASON`) the one of a device without
    room, `stalled` the one of a start that did not end, `access_pending` (`UNDECIDED`) the one of an open access
    decision, `device_shutdown` (`SHUTDOWN`) the one of a start a restart cut off, any other code the one that names
    it (`CAUSE_WAITING_DEVICE`). A child the hub has not decided about that ended with a reason only the hub names
    (`reasons`) gets a sentence that names the code alone (`CAUSE_UNDECIDED_AGAIN`), and the second sentence of
    `single` says that no other device can take the child only after a reason of `RETRIED`."""
    what = WHAT.get(detail or "", "room")
    if code == STALLED and (undecided or waiting):
        return (CAUSE_UNDECIDED_STALLED if undecided else CAUSE_WAITING_STALLED).format(code=code)
    if code == SHUTDOWN and (undecided or waiting):
        return (CAUSE_UNDECIDED_SHUTDOWN if undecided else CAUSE_WAITING_SHUTDOWN).format(code=code)
    if undecided and code != REASON:
        return CAUSE_UNDECIDED_AGAIN.format(code=code)
    if undecided:
        return CAUSE_UNDECIDED.format(what=what, code=code if not detail else f"{code}, {detail}")
    if waiting and code == UNDECIDED:
        return CAUSE_WAITING_ACCESS.format(code=code)
    if waiting and code != REASON:
        return CAUSE_WAITING_DEVICE.format(code=code)
    if waiting:
        return CAUSE_WAITING.format(what=what, code=code if not detail else f"{code}, {detail}")
    suffix = f", {detail}" if detail else ""
    template = CAUSE_FAILED_CAPACITY if code == REASON else CAUSE_FAILED
    alone = CAUSE_ALONE if code in RETRIED else CAUSE_ENDED
    return template.format(what=what, code=code, detail=suffix) + (alone if single else "")


async def explained(
    conn: Any,
    caller: LocalSession,
    answer: Mapping[str, Any],
    code: str | None,
    detail: str | None = None,
    *,
    waiting: bool = False,
    single: bool = False,
    undecided: bool = False,
) -> dict[str, Any]:
    """`answer` with `reason` and `cause` for a guest that knows them (module docstring), else as it is; nothing
    without a `code`."""
    out = dict(answer)
    if code is None or not await guest_features.current_guest(conn, caller.vm_id, guest_features.SUBAGENT_RETRY):
        return out
    out["reason"] = reason_of(code, detail)
    out["cause"] = cause_of(code, detail, waiting=waiting, single=single, undecided=undecided)
    return out


async def turn_refused(
    conn: Any, caller: LocalSession, answer: Mapping[str, Any], child: LocalSession, order: Order | None, *, now: float
) -> dict[str, Any]:
    """`answer` about a live child between two turns: when the model provider refused its last one and the platform
    still continues it (`model.retry`), the child waits and does not work, so the answer says `idle` and names what it
    waits for since when (ADR-4686, KONZEPT E-106). It has no `final_text`: the instruction is not done. The same for
    a suspended child whose next instruction waits because its access order `order` names no access
    (`turns.Turns._hand_over`), and a child whose order waits for an access that does not exist waits for that one, not
    for a next try. The time of the next try is the one the hub hears too (`model.retry`): the end of a hold behind the
    answer of another session once the turn's own time came, and none once that passed `STARTS_S` before `now`, as the
    hub names none to a parent on another device then (`agent_hub.sessions.child_wait.wait_of`)."""
    cursor = await conn.execute(
        "SELECT stop_error, failed_at, GREATEST(due_at, held_until) FROM runner.turn_retry WHERE session_id = %s"
        " AND continued_at IS NULL",
        (child.id,),
    )
    row = await cursor.fetchone()
    if row is not None and row[2].timestamp() + STARTS_S <= now:
        row = (*row[:2], None)
    unserved = order is not None and order.unserved
    if row is None and not (unserved and child.state == "suspended"):
        return dict(answer)
    out = {**answer, "state": "idle"}
    if await guest_features.current_guest(conn, caller.vm_id, guest_features.SUBAGENT_RETRY):
        cause = _waits_for(row, order if unserved else None)
        if cause is not None:
            out["cause"] = cause
    return out


def _waits_for(row: Any, order: Order | None) -> str | None:
    """What a child between two turns waits for (`turn_refused`): `row` its refused turn (error, failure, next try or
    None), `order` its order when that names no access; None when an older hub names no beginning of a wait without a
    refused turn."""
    refused = None if row is None else time_text(row[1].timestamp())
    began = refused if order is None or order.since is None else time_text(order.since)
    if row is not None and row[0] == LOGIN:
        return CAUSE_LOGIN.format(code=row[0], since=refused)
    if order is not None and began is not None and order.missing:
        return CAUSE_MISSING.format(code=order.reason, since=began)
    if row is not None and row[2] is None:
        return CAUSE_REFUSED_OPEN.format(code=row[0], since=refused)
    if row is not None:
        return CAUSE_REFUSED.format(code=row[0], since=refused, due=time_text(row[2].timestamp()))
    return None if order is None or began is None else CAUSE_USED_UP.format(code=order.reason, since=began)


async def rests_elsewhere(
    conn: Any, caller: LocalSession, answer: Mapping[str, Any], state: str, entry: Mapping[str, Any]
) -> dict[str, Any]:
    """`answer` about a child on another device that rests in `state` at the hub while its instruction is open
    (ADR-4686, KONZEPT E-106): `idle` with the cause and the beginning of the `wait` the hub lists in its `entry`.
    Without one - an older hub, a child whose runner reports no refusal, or an instruction still on its way - nothing
    here tells whether the instruction runs, so the state is `unknown`; a guest that does not know that state reads the
    hub's one."""
    named = listed_cause(entry.get(WAIT_FIELD))
    if named is not None:
        out = {**answer, "state": "idle"}
    else:
        knows = await guest_features.current_guest(conn, caller.vm_id, guest_features.SUBAGENT_WAITS)
        out = {**answer, "state": UNKNOWN if knows else state}
    if await guest_features.current_guest(conn, caller.vm_id, guest_features.SUBAGENT_RETRY):
        out["cause"] = CAUSE_UNNAMED.format(state=state) if named is None else named
    return out


def listed_cause(wait: object) -> str | None:
    """The sentence of a `wait` the hub lists for a child elsewhere; None without one this runner can read."""
    if not isinstance(wait, Mapping):
        return None
    reason, since, until = wait.get("reason"), wait.get("since"), wait.get("until")
    if not isinstance(reason, str) or not isinstance(since, str):
        return None
    if reason not in LISTED_REFUSALS:
        return LISTED_CAUSES.get(reason, CAUSE_LISTED).format(code=reason, since=since)
    if isinstance(until, str):
        return CAUSE_REFUSED.format(code=reason, since=since, due=until)
    return CAUSE_REFUSED_OPEN.format(code=reason, since=since)


async def root_of(conn: AsyncConnection[Any], child_id: str) -> str:
    """The first child of the chain `child_id` belongs to (`runner.remote_child.retry_of`), `child_id` itself for a
    child that is no attempt."""
    cursor = await conn.execute("SELECT retry_of::text FROM runner.remote_child WHERE session_id = %s", (child_id,))
    row = await cursor.fetchone()
    return child_id if row is None or row[0] is None else str(row[0])


async def current(conn: AsyncConnection[Any], child_id: str) -> str:
    """The newest attempt of the chain of `child_id` (module docstring), `child_id` itself without an attempt."""
    first = await root_of(conn, child_id)
    cursor = await conn.execute(
        "SELECT session_id::text FROM runner.remote_child WHERE retry_of = %s ORDER BY created_at DESC, session_id DESC"
        " LIMIT 1",
        (first,),
    )
    row = await cursor.fetchone()
    return child_id if row is None else str(row[0])


async def record(conn: AsyncConnection[Any], listed: Mapping[str, Mapping[str, Any]], wall: float) -> list[str]:
    """The attempts the hub lists (`remote_children[]` with `retry_of` and `operation_id`) of children of the sessions
    of this device, as `runner.remote_child` rows with the request as their first instruction (module docstring); the
    IDs recorded now. An attempt whose parent is no session here, or whose operation is no `subagent.request` of that
    parent, is left out."""
    recorded: list[str] = []
    for child_id, item in listed.items():
        first, operation = item.get("retry_of"), item.get("operation_id")
        if not isinstance(first, str) or not isinstance(operation, str):
            continue
        if await adopt(
            conn, child_id, first=first, operation=operation, parent_id=item.get("parent_session_id"), wall=wall
        ):
            recorded.append(child_id)
    return recorded


async def adopt(
    conn: AsyncConnection[Any], child_id: str, *, first: str, operation: str, parent_id: object, wall: float
) -> bool:
    """Record the attempt `child_id` of the chain of `first` for the `subagent.request` `operation` of the session
    `parent_id` here, once: its row with `retry_of` (`current` follows it), and the request as its first instruction -
    the child before it never got it. Of an attempt on another device (`record`), and of one the hub placed beside its
    parent (`remote.Remote._start`), which becomes a session row here as well. False when it was recorded before or its
    operation is no request of that parent."""
    cursor = await conn.execute(
        "INSERT INTO runner.remote_child (session_id, parent_id, task_id, org_id, wg_id, operation_id, created_at,"
        " retry_of) SELECT %s, s.id, s.task_id, s.org_id, s.wg_id, o.id, %s, %s FROM runner.session s"
        " JOIN runner.operation o ON o.session_id = s.id AND o.id = %s AND o.type = 'subagent.request'"
        " WHERE s.id = %s ON CONFLICT (session_id) DO NOTHING RETURNING session_id",
        (child_id, datetime.fromtimestamp(wall, UTC), first, operation, parent_id),
    )
    if await cursor.fetchone() is None:
        return False
    await conn.execute(
        "UPDATE runner.subagent_instruction SET child_session_id = %s WHERE operation_id = %s", (child_id, operation)
    )
    return True
