"""`list_tasks {state?, limit? <= 100, before?, workgroup_id?}` (03-api.md section 8.1, ADR-089): the tasks of the
session's workgroup (`workgroup_id` names only that one, `ReadScope.readable`, ADR-636), newest
first, one page from `GET /v1/device/workgroups/{wg}/tasks` (metadata) with the titles of the verified `task.meta`
events of that workgroup's scope (empty while the device holds none). Workgroup level.
"""

from __future__ import annotations

import re

from agent_runner.queries import common, device_api, refetch
from agent_runner.sessions import profiles
from agent_runner.subagents.extensions import QueryCall, QueryOutcome

DEFAULT_LIMIT, MAX_LIMIT = 50, 100
TITLE_MAX = 256
_BEFORE_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")


async def title(call: QueryCall, wg_id: str, task_id: str) -> str:
    """The title of the task's latest verified `task.meta` the device keeps, else - for a task this device wiped
    (ADR-776) and while it keeps none since - the one the hub sends again (`queries.refetch`); "" without one."""
    org_id = call.session.org_id
    async with common.store(call.context) as (conn, key):
        found = await profiles.name(conn, key, refetch.TITLE, org_id, task_id, scope_id=wg_id)
        kept = await profiles.kept(conn, refetch.TITLE, org_id, task_id, scope_id=wg_id)
    if found is None and not kept:
        found = await refetch.latest_name(call.context, org_id=org_id, wg_id=wg_id, task_id=task_id, kind=refetch.TITLE)
    return "" if found is None else found[:TITLE_MAX]


async def list_tasks(call: QueryCall) -> QueryOutcome:
    async def read() -> QueryOutcome:
        found_args = common.arguments(call, frozenset({"state", "limit", "before", common.WORKGROUP_ID}))
        state, before = found_args.get("state"), found_args.get("before")
        limit = common.integer(found_args, "limit", 1, MAX_LIMIT, DEFAULT_LIMIT)
        if state is not None and (not isinstance(state, str) or state not in device_api.TASK_STATES):
            raise common.PARAMS_INVALID
        if before is not None and (not isinstance(before, str) or not _BEFORE_RE.fullmatch(before)):
            raise common.PARAMS_INVALID
        scope = common.scope_of(call)
        scope.require_workgroup()
        wg_id = await common.workgroup(call, scope, found_args)
        rows, following = await device_api.tasks(call.context, scope, wg_id, state=state, before=before, limit=limit)
        waits = await common.knows_waits(call)
        if waits and state is not None:
            # under `scheduling` the hub also lists what a runner of an earlier version is shown as `scheduling`
            rows = [row for row in rows if row.state == state]
        listed = [
            {
                "id": row.task_id,
                "title": await title(call, wg_id, row.task_id),
                "state": row.state if waits else device_api.older_state(row.state),
                "owner_id": row.owner_id,
                "created_at": row.created_at,
                "last_activity_at": row.last_activity_at,
            }
            for row in rows[:limit]
        ]
        result = {"tasks": listed, "next_before": following}
        return common.ok(result, len(listed), target_kind="workgroup", target_id=wg_id, read_wg_id=wg_id)

    return await common.answered(read)


TOOL = list_tasks
