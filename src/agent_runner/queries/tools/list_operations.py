"""`list_operations {limit? <= 100}` (03-api.md section 8.1): the operations of the session's task that this device
registered (`runner.operation`, newest first) with state, error code and creation time. Workgroup level.

Operations of the task requested on another device (a task moved between devices) are not listed: the hub's
`GET /v1/device/tasks/{task}` has no creation time; `get_task` lists every operation of the task. For the same reason
the tool has no `task_id` for another task (ADR-089 section 3 names `list_operations {task_id?}`): the result's
`created_at` is required and the hub's task detail has none, so the operations of another readable task are read with
`get_task` (id, type, state) until the hub adds the creation time.
"""

from __future__ import annotations

from typing import Any

from agent_runner.queries import common, device_api
from agent_runner.sessions.records import time_text
from agent_runner.subagents import guest_features
from agent_runner.subagents.extensions import QueryCall, QueryOutcome

DEFAULT_LIMIT, MAX_LIMIT = 50, 100
ERROR_CODES = frozenset(
    {
        "unknown_type",
        "params_invalid",
        "repo_not_allowed",
        "repo_not_accessible",
        "branch_protected",
        "branch_exists",
        "non_fast_forward",
        "path_invalid",
        "secret_detected",
        "size_exceeded",
        "github_not_connected",
        "not_found",
        "limit_exceeded",
        "budget_exceeded",
        "credit_exhausted",
        "rights_denied",
        "hub_unreachable",
        "upstream_error",
        "timeout",
        "model_not_allowed",
        "combination_unavailable",
        "tree_mismatch",
        "no_changes",
        "workvm_unavailable",
        "identity_forbidden",
        "identity_unavailable",
        "conflict_markers",
        "conflicts_unresolved",
        "merge_outdated",
        "merge_pending",
        "merge_unsupported",
        "workspace_dirty",
        "device_failed",
        "repo_read_only",
        "mode_not_instructed",
        "mode_needs",
        "device_short",
        "host_offline",
        "label_forbidden",
        "review_duplicate",
        "vm_size_invalid",
        "merge_release_base",
        "runner_outdated",
        "params_lost",
        "head_conflicts_with_base",
        "mergeability_unknown",
    }
)
"""`contracts/enums/operation-error-codes.json` (a test compares them)."""


async def list_operations(call: QueryCall) -> QueryOutcome:
    async def read() -> QueryOutcome:
        limit = common.integer(common.arguments(call, frozenset({"limit"})), "limit", 1, MAX_LIMIT, DEFAULT_LIMIT)
        scope = common.scope_of(call)
        scope.require_workgroup()
        async with common.store(call.context) as (conn, _key):
            cur = await conn.execute(
                "SELECT id::text, type, state, error_code, created_at FROM runner.operation"
                " WHERE task_id = %s AND wg_id = %s ORDER BY created_at DESC, id DESC LIMIT %s",
                (call.session.task_id, scope.wg_id, limit),
            )
            rows = await cur.fetchall()
            forks = await guest_features.current_guest(conn, call.session.vm_id, guest_features.FORKS)
            moves = await guest_features.current_guest(conn, call.session.vm_id, guest_features.MOVES)
            hosts = await guest_features.current_guest(conn, call.session.vm_id, guest_features.HOSTS)
            labels = await guest_features.current_guest(conn, call.session.vm_id, guest_features.LABELS)
            reviews = await guest_features.current_guest(conn, call.session.vm_id, guest_features.REVIEWS)
            sizes = await guest_features.current_guest(conn, call.session.vm_id, guest_features.VM_CPUS)
            releases = await guest_features.current_guest(conn, call.session.vm_id, guest_features.RELEASES)
            outdated = await guest_features.current_guest(conn, call.session.vm_id, guest_features.OUTDATED)
            lost = await guest_features.current_guest(conn, call.session.vm_id, guest_features.LOST)
            starts = await guest_features.current_guest(conn, call.session.vm_id, guest_features.STARTS)
        # a guest before HOT-33 knows no `repo_read_only`, one without ADR-631 no `device_short`, one without
        # HOST-BRIDGE no `host_offline`, one without ADR-983 no `label_forbidden`, one without ADR-1145 no
        # `review_duplicate`, one without ADR-1085 no `vm_size_invalid`, one without MERGE-RELEASE-BASE no
        # `merge_release_base`, one without RUNNER-OUTDATED no `runner_outdated`, one without PARAMS-LOST no
        # `params_lost`, one without ADR-2039 no `head_conflicts_with_base` and no `mergeability_unknown`
        # (`code_for`)
        found: list[dict[str, Any]] = [
            {
                "operation_id": op_id,
                "type": op_type,
                "state": state,
                "error_code": (
                    guest_features.code_for(
                        code,
                        forks=forks,
                        moves=moves,
                        hosts=hosts,
                        labels=labels,
                        reviews=reviews,
                        sizes=sizes,
                        releases=releases,
                        outdated=outdated,
                        lost=lost,
                        op_type=op_type,
                        starts=starts,
                    )
                    if code in ERROR_CODES
                    else None
                ),
                "created_at": time_text(created.timestamp()),
            }
            for op_id, op_type, state, code, created in rows
            if device_api.OPERATION_TYPE_RE.fullmatch(op_type) and state in device_api.OPERATION_STATES
        ]
        target = call.session.task_id
        return common.ok(
            {"operations": found}, len(found), target_kind="task", target_id=target, read_wg_id=scope.wg_id
        )

    return await common.answered(read)


TOOL = list_operations
