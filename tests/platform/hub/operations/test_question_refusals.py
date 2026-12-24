"""The questions of ADR-2194 at the hub's registration (`agent_hub.operations.register`): a question the device refused
for want of a reason is recorded like every local refusal, so the refusals are counted; a subagent never asks a person,
whatever the switch `work_through`."""

from __future__ import annotations

from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

QUESTION_TYPES = ("human.question", "human.approval", "person.request")


def test_a_refusal_for_want_of_a_reason_is_recorded_like_every_local_refusal(ops: Ops) -> None:
    """The runner refuses the question locally (`agent_runner.rules.questions`) and registers it `rejected` with its
    code; the hub keeps that code (`hub.operation.error_code`), which `list_workgroup_operations` counts per type,
    state and error code - the measure of the question gate."""
    _task, session = ops.session()
    for op_type in QUESTION_TYPES:
        operation, answer = ops.decide(session, op_type, local_check="rejected", error_code="question_needs_reason")
        assert answer == {"state": "rejected", "error_code": "question_needs_reason"}, op_type
        assert ops.operation(operation)[:2] == ("rejected", "question_needs_reason")


def test_a_subagent_never_asks_a_person(ops: Ops) -> None:
    """ADR-076 section 3, HOT-53: a subagent's `human.question` and `human.approval` are denied by the hub (check H4),
    so the question rule needs no reason of its own for a subagent and its device never checks one."""
    _task, session = ops.session()
    child = new_id()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s::uuid, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working', now()"
        " FROM hub.session WHERE id = %s",
        child,
        session,
    )
    ops.scene.sessions[child] = ops.scene.sessions[session]
    for op_type in ("human.question", "human.approval"):
        assert ops.decide(child, op_type)[1] == {"state": "denied", "error_code": "rights_denied"}, op_type
    # the main session asks as before: the hub sees no parameter and decides no reason (the device does)
    assert ops.decide(session, "human.question")[1] == {"state": "accepted"}
