"""The next attempt of a subagent a device refused for lack of capacity, on the parent's device (the owner's order of
2026-12-15: "abgelehnte Kinder auf ein anderes Gerät legen bzw. erneut versuchen, und der Session einen klaren Grund
melden").

A device fails a child `failed` with `capacity_exhausted` when it has no room for the child's VM. A hub that knows it
(this runner announces `FEATURE`) creates the child's next attempt on another device (`agent_hub.sessions.child_retry`)
and lists it in `remote_children` with `retry_of` - the first child of the chain, the session ID the parent holds -,
its `operation_id` and the `reason` it waits. This area follows the chain:

- `record` (from `remote.Remote.reconcile`): a listed attempt of a child of a session here becomes a
  `runner.remote_child` row with `retry_of`, and the request moves to it as its first instruction (its row of
  `runner.subagent_instruction`), as for a child the hub placed on another device at once;
- `current` (from `controller.Subagents.view`, `turns.Turns.instruct`, `turns.Turns.stop`): the newest attempt of the
  chain of a child ID, so `get_subagent_result`, `subagent.instruct` and `subagent.stop` with the first child's ID act
  on the attempt (the answer of `get_subagent_result` keeps the ID asked for);
- `waits` (from the view and the end ping): a local child that a device refused for capacity before it ever started
  (`runner.session.failure_reason`, `ready_at` NULL) waits up to `WAIT_S` after its end for the hub's attempt: its end
  is not pinged meanwhile, and `get_subagent_result` answers it `requested`; once an attempt is listed the refused
  child's end is never pinged (the attempt's turns and end are), and without one after `WAIT_S` its end counts as
  before;
- `explained`: the answer of a failed child, and of a child that waits for capacity, carries `reason` (`{code,
  detail?}`) and `cause` for a guest with the contract change `SUBAGENT-RETRY` (`guest_features.SUBAGENT_RETRY`); an
  older guest gets its answer as before (it would refuse the fields).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import guest_features

FEATURE = "subagent.retry"
"""The device feature this runner announces (`sync.ws.FEATURES`): it follows the hub's attempts of a refused child."""
REASON = "capacity_exhausted"
WAIT_S = 60.0
"""How long a refused local child waits for the hub's attempt to be listed before its end counts (module docstring):
the hub creates the attempt in the transaction that stores the refusal, so the next device state lists it within
seconds; a hub that does not retry it (its parent began to end, an older hub) never lists one."""
CAUSE_WAITING = (
    "The device had no {what} for this subagent ({code}); the platform tries it again on another device and starts it"
    " as soon as one has room."
)
CAUSE_FAILED = "The subagent failed ({code}{detail})."
CAUSE_FAILED_CAPACITY = "The subagent could not start: the device had no {what} for it ({code}{detail})."
WHAT = {"disk": "disk space", "memory": "memory", "turn": "room while requests of another kind went first"}


def refused(child: LocalSession) -> bool:
    """A child that a device refused for capacity before it ever started (module docstring)."""
    return child.depth > 0 and child.failure_reason == REASON and child.ready_at is None


def waits(child: LocalSession, wall: float) -> bool:
    """A refused local child still waits for the hub's attempt (`WAIT_S` after its end)."""
    return refused(child) and child.ended_at is not None and wall - child.ended_at.timestamp() < WAIT_S


def reason_of(code: str, detail: str | None) -> dict[str, str]:
    """`reason` of an answer (`contracts/mcp/objects.json#/$defs/subagent_reason`)."""
    return {"code": code} if not detail else {"code": code, "detail": detail}


def cause_of(code: str, detail: str | None, *, waiting: bool) -> str:
    """`cause` of an answer: one English sentence (module docstring)."""
    what = WHAT.get(detail or "", "room")
    if waiting:
        return CAUSE_WAITING.format(what=what, code=code if not detail else f"{code}, {detail}")
    suffix = f", {detail}" if detail else ""
    template = CAUSE_FAILED_CAPACITY if code == REASON else CAUSE_FAILED
    return template.format(what=what, code=code, detail=suffix)


async def explained(
    conn: Any,
    caller: LocalSession,
    answer: Mapping[str, Any],
    code: str | None,
    detail: str | None = None,
    *,
    waiting: bool = False,
) -> dict[str, Any]:
    """`answer` with `reason` and `cause` for a guest that knows them (module docstring), else as it is; nothing
    without a `code`."""
    out = dict(answer)
    if code is None or not await guest_features.current_guest(conn, caller.vm_id, guest_features.SUBAGENT_RETRY):
        return out
    out["reason"] = reason_of(code, detail)
    out["cause"] = cause_of(code, detail, waiting=waiting)
    return out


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
    at = datetime.fromtimestamp(wall, UTC)
    for child_id, item in listed.items():
        first, operation = item.get("retry_of"), item.get("operation_id")
        if not isinstance(first, str) or not isinstance(operation, str):
            continue
        cursor = await conn.execute(
            "INSERT INTO runner.remote_child (session_id, parent_id, task_id, org_id, wg_id, operation_id, created_at,"
            " retry_of) SELECT %s, s.id, s.task_id, s.org_id, s.wg_id, o.id, %s, %s FROM runner.session s"
            " JOIN runner.operation o ON o.session_id = s.id AND o.id = %s AND o.type = 'subagent.request'"
            " WHERE s.id = %s ON CONFLICT (session_id) DO NOTHING RETURNING session_id",
            (child_id, at, first, operation, item.get("parent_session_id")),
        )
        if await cursor.fetchone() is None:
            continue
        # the request is the attempt's first instruction: the refused child never got it
        await conn.execute(
            "UPDATE runner.subagent_instruction SET child_session_id = %s WHERE operation_id = %s",
            (child_id, operation),
        )
        recorded.append(child_id)
    return recorded
