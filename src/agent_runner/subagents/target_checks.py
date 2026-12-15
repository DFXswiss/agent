"""Pre-checks of `subagent.instruct` and `subagent.stop` (registered in `op_prechecks.py:PRECHECKS`, ADR-041; 03-api.md
section 9, ADR-088 section 1).

The hub cannot read the parameters, so the runner checks the target locally before the registration: `session_id`
must name a child of the requesting session in the same task that has not ended (not `stopping`, `stopped` or
`failed`; a child the hub placed on another device in the state the hub lists for it, ADR-631 section 7,
`remote.RemoteChild`; with the first child's ID of a child a device refused for capacity, the hub's newest attempt,
`retries.current`); anything else is refused with `not_found`. An instruction for a `suspended` child resumes it;
that is never refused because the child's own VM is full (HOT-32: a child belongs to running work; it resumes on its
own VM, ADR-075 addendum 9; the placement of new tasks keeps a reserve, `vm.room`).
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.orgs.db import session as store_session
from agent_runner.sessions import records
from agent_runner.sessions.records import FINAL, LocalSession
from agent_runner.subagents import remote, retries, texts

NOT_CHILD = texts.NOT_CHILD


async def _target(conn: AsyncConnection[Any], request: PrecheckRequest) -> LocalSession | remote.RemoteChild:
    parent = request.session
    child_id = str(request.params["session_id"])
    # the hub's newest attempt of a child a device refused for capacity: the first child's ID acts on it (`retries`)
    newest = await retries.current(conn, child_id)
    child = None if newest != child_id else await records.get(conn, child_id)
    placed = None if child is not None else await remote.get(conn, newest)
    if placed is not None:
        # a child the hub placed on another device (ADR-631 section 7), as the hub lists it
        if placed.parent_id != parent.id or placed.task_id != parent.task_id or placed.state in remote.ENDING:
            raise CheckFailed("not_found", message=NOT_CHILD)
        return placed
    if (
        child is None
        or child.parent_id != parent.id
        or child.task_id != parent.task_id
        or child.state in FINAL
        or child.state == "stopping"
    ):
        raise CheckFailed("not_found", message=NOT_CHILD)
    return child


async def instruct_check(request: PrecheckRequest) -> PrecheckResult:
    async with store_session(request.context.pool) as conn:
        await _target(conn, request)
    return PrecheckResult()


async def stop_check(request: PrecheckRequest) -> PrecheckResult:
    async with store_session(request.context.pool) as conn:
        await _target(conn, request)
    return PrecheckResult()
