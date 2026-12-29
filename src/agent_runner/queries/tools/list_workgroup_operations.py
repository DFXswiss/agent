"""`list_workgroup_operations {workgroup_id?, since?, until?, type?, state?, group_by?, view?, before?, limit? <= 200}`
(03-api.md section 8.1, ADR-097 section 3): the operations of every task of one workgroup the session may read
(`workgroup_id`, default the session's; `ReadScope.readable`, ADR-089) from
`GET /v1/device/workgroups/{wg}/operations`, newest first, one page with the hub's cursor. With `group_by` `type` the
counts per type, state and error code instead (largest first, at most 200 groups, `truncated`). Rows are checked and
bounded by `analysis_api`. With `view` `refused_starts` the starts of work and test VMs that got no VM, each with the
hub's reason and figures, and with `view` `devices` the devices that take the workgroup's test VMs
(`analysis_api.starts_view`); neither goes with `type`, `state` or `group_by`. `list_operations` stays the read of the
session's own task on this device. Workgroup level.
"""

from __future__ import annotations

from agent_runner.queries import analysis_api, common, device_api
from agent_runner.subagents import guest_features
from agent_runner.subagents.extensions import QueryCall, QueryOutcome

OF_OPERATIONS = frozenset({"type", "state", "group_by"})
"""The arguments that filter and count operations."""
ARGUMENTS = OF_OPERATIONS | {common.WORKGROUP_ID, "since", "until", "view", "before", "limit"}


async def list_workgroup_operations(call: QueryCall) -> QueryOutcome:
    async def read() -> QueryOutcome:
        found = common.arguments(call, ARGUMENTS)
        since, until, _end = analysis_api.period(found)
        query = {
            "since": since,
            "until": until,
            "type": analysis_api.optional(found, "type", analysis_api.pattern(device_api.OPERATION_TYPE_RE)),
            "state": analysis_api.optional(found, "state", analysis_api.one_of(device_api.OPERATION_STATES)),
            "before": analysis_api.cursor(found),
        }
        grouped = analysis_api.optional(found, "group_by", analysis_api.one_of(frozenset({"type"}))) is not None
        view = analysis_api.optional(found, "view", analysis_api.one_of(analysis_api.VIEWS))
        if view is not None and not OF_OPERATIONS.isdisjoint(found):
            raise common.PARAMS_INVALID
        limit = common.integer(found, "limit", 1, analysis_api.MAX_LIMIT, analysis_api.DEFAULT_LIMIT)
        scope = common.scope_of(call)
        scope.require_workgroup()
        wg_id = await common.workgroup(call, scope, found)
        if view is not None:
            result = await analysis_api.starts_view(call.context, wg_id, view, query=query, limit=limit)
            count = len(result[view])
            return common.ok(result, count, target_kind="workgroup", target_id=wg_id, read_wg_id=wg_id)
        result = await analysis_api.operations(call.context, wg_id, query=query, grouped=grouped, limit=limit)
        rows = result["groups"] if grouped else result["operations"]
        async with common.store(call.context) as (conn, _key):
            forks = await guest_features.current_guest(conn, call.session.vm_id, guest_features.FORKS)
            moves = await guest_features.current_guest(conn, call.session.vm_id, guest_features.MOVES)
            hosts = await guest_features.current_guest(conn, call.session.vm_id, guest_features.HOSTS)
            labels = await guest_features.current_guest(conn, call.session.vm_id, guest_features.LABELS)
            reviews = await guest_features.current_guest(conn, call.session.vm_id, guest_features.REVIEWS)
            sizes = await guest_features.current_guest(conn, call.session.vm_id, guest_features.VM_CPUS)
            releases = await guest_features.current_guest(conn, call.session.vm_id, guest_features.RELEASES)
            outdated = await guest_features.current_guest(conn, call.session.vm_id, guest_features.OUTDATED)
            lost = await guest_features.current_guest(conn, call.session.vm_id, guest_features.LOST)
            questions = await guest_features.current_guest(conn, call.session.vm_id, guest_features.QUESTION_RULE)
        # a guest before HOT-33 knows no `repo_read_only`, one without ADR-631 no `device_short`, one without
        # HOST-BRIDGE no `host_offline`, one without ADR-983 no `label_forbidden`, one without ADR-1145 no
        # `review_duplicate`, one without ADR-1085 no `vm_size_invalid`, one without MERGE-RELEASE-BASE no
        # `merge_release_base`, one without RUNNER-OUTDATED no `runner_outdated`, one without PARAMS-LOST no
        # `params_lost`, one without WORK-THROUGH no `question_needs_reason`
        current = (
            forks and moves and hosts and labels and reviews and sizes and releases and outdated and lost and questions
        )
        for row in [] if current else rows:
            row["error_code"] = guest_features.code_for(
                row["error_code"],
                forks=forks,
                moves=moves,
                hosts=hosts,
                labels=labels,
                reviews=reviews,
                sizes=sizes,
                releases=releases,
                outdated=outdated,
                lost=lost,
                questions=questions,
                op_type=row.get("type"),
            )
        count = len(rows)
        return common.ok(result, count, target_kind="workgroup", target_id=wg_id, read_wg_id=wg_id)

    return await common.answered(read)


TOOL = list_workgroup_operations
