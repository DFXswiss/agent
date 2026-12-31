"""`get_task {task_id, ci?, ci_check?, ci_run?, ci_before?}` (03-api.md section 8.1, ADR-089): one task of a workgroup
the session may read - the hub's task row names it - with its sessions and operations (`GET /v1/device/tasks/{task}`)
and the title of its verified `task.meta` event of that workgroup's scope. A task of any other workgroup is `not_found`,
like an unknown one. Workgroup level.

With `ci: true` the answer adds `ci`: one page of the task's newest `ci.check` events of the platform's own CI, newest
first, each with its run, state, exit code, job, log reference and, for a red check, its masked failure tail
(`queries.ci`, ADR-080 clarification of 2026-12-16); `ci_before` (its `next_before`) reads the older page, and
`ci_check` (`ck-<12 hex>`, the `check_id` of a `ci.job` audit row) keeps that one check and `ci_run` (the `run` of an
entry) that one run, on a page of its own events (ADR-889). Without any of them the answer is as before, so a guest of
an older version never sees the field.

A session names what it does in `meaning` beside its reported `state`, for a guest with `guest_features.WAITS`
(ADR-4759).
"""

from __future__ import annotations

from typing import Any

from agent_runner.queries import ci, common, device_api
from agent_runner.queries.tools.list_tasks import title
from agent_runner.subagents.extensions import QueryCall, QueryOutcome

MAX_SEQ = 2**53 - 1


async def get_task(call: QueryCall) -> QueryOutcome:
    async def read() -> QueryOutcome:
        found_args = common.arguments(
            call, frozenset({"task_id", "ci", "ci_check", "ci_run", "ci_before"}), frozenset({"task_id"})
        )
        task_id = common.uuid_argument(found_args, "task_id")
        wanted, check_id = found_args.get("ci", False), found_args.get("ci_check")
        run = common.uuid_argument(found_args, "ci_run") if "ci_run" in found_args else None
        before = common.integer(found_args, "ci_before", 1, MAX_SEQ, 1) if "ci_before" in found_args else None
        if type(wanted) is not bool or (
            check_id is not None and (not isinstance(check_id, str) or ci.CHECK_ID_RE.fullmatch(check_id) is None)
        ):
            raise common.PARAMS_INVALID
        scope = common.scope_of(call)
        scope.require_workgroup()
        detail = await common.known_task(call.context, scope, task_id)
        row, waits = detail.task, await common.knows_waits(call)
        result: dict[str, Any] = {
            "id": row.task_id,
            "title": await title(call, row.wg_id, row.task_id),
            "state": row.state if waits else device_api.older_state(row.state),
            "owner_id": row.owner_id,
            "created_at": row.created_at,
            "sessions": detail.sessions if waits else device_api.without_meaning(detail.sessions),
            "operations": detail.operations,
        }
        if wanted or check_id is not None or run is not None or before is not None:
            result["ci"] = await ci.checks(call, scope, task_id, row.wg_id, check_id=check_id, run=run, before=before)
        return common.ok(result, 1, target_kind="task", target_id=task_id, read_wg_id=row.wg_id)

    return await common.answered(read)


TOOL = get_task
