"""`get_operation {operation_id, wait_seconds? <= 30}` (03-api.md sections 8.1 and 9): the current outcome of an
operation of the session's task, from the operation pipeline (`Pipeline.wait_answer`, RUN-07): at once when it is
final, else after `wait_seconds` (default 0) with `status:"pending"`. An operation of another task, or one this
device does not know, is `not_found` - also of a task of another readable workgroup (ADR-089 section 3: parameters
and results stay with the session's own task). Workgroup level. A guest before HOT-33 or ADR-390 gets the answer in
the form its contracts allow (`guest_features.answer_for`). A `pending` answer to a main session about its own
operation carries `wake` (`pings.note`, `_woken`): it gets a prompt when the operation is final, so it need not ask
again.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.operations import records
from agent_runner.operations.pipeline import pipeline_for
from agent_runner.pings import note
from agent_runner.queries import common
from agent_runner.queries.rights import ReadRefused
from agent_runner.subagents import guest_features
from agent_runner.subagents.extensions import QueryCall, QueryOutcome

MAX_WAIT_S = 30
NOT_FOUND = ReadRefused("not_found", "There is no such operation in this task.")
NO_PIPELINE = ReadRefused("unavailable", "Operations are not available on this device right now.")


def _woken(answer: Mapping[str, Any], op: records.Operation, session_id: str) -> bool:
    """Whether the session that asks is woken when the operation is final, so its `pending` answer may say so: only its
    own operation (`operation.finished` goes to the session that requested it, `pings.op_finished`), and not a
    duplicate whose original still runs (its answer stays `pending` and gets no notice of its own)."""
    return answer["status"] == "pending" and not answer.get("duplicate_of") and op.session_id == session_id


async def get_operation(call: QueryCall) -> QueryOutcome:
    async def read() -> QueryOutcome:
        found_args = common.arguments(call, frozenset({"operation_id", "wait_seconds"}), frozenset({"operation_id"}))
        operation_id = common.uuid_argument(found_args, "operation_id")
        wait = common.integer(found_args, "wait_seconds", 0, MAX_WAIT_S, 0)
        scope = common.scope_of(call)
        scope.require_workgroup()
        pipeline = pipeline_for(call.context)
        if pipeline is None:
            raise NO_PIPELINE
        async with common.store(call.context) as (conn, _key):
            op = await records.get(conn, operation_id)
        if op is None or op.task_id != call.session.task_id or op.wg_id != scope.wg_id:
            raise NOT_FOUND
        answer = await pipeline.wait_answer(operation_id, wait)
        assert answer is not None
        async with common.store(call.context) as (conn, _key):
            # before HOT-33 or ADR-390; `runner_outdated` by the operation's type
            answer = await guest_features.answer_for(conn, call.session.vm_id, answer, op.type)
            if _woken(answer, op, call.session.id):
                answer = await note.noted(conn, call.session, answer, note.OPERATION, op.type)
        return common.ok(answer, 1, target_kind="operation", target_id=operation_id, read_wg_id=scope.wg_id)

    return await common.answered(read)


TOOL = get_operation
