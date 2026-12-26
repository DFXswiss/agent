"""No session asks a question (ADR-2911, the successor of ADR-2194) at the hub's registration
(`agent_hub.operations.register`, check H4a): a question of a main session is refused whatever its device checked, a
subagent's is denied as before, and a refusal of the device is recorded like every local refusal, so the refusals are
counted."""

from __future__ import annotations

import pytest

from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

QUESTIONS = ("human.question", "human.approval")
REFUSED = {"state": "rejected", "error_code": "question_needs_reason"}


@pytest.mark.parametrize("op_type", QUESTIONS)
def test_a_question_of_a_main_session_is_refused_for_every_runner(ops: Ops, op_type: str) -> None:
    """A runner before ADR-2911 passes the question on; the hub refuses it with a code that runner knows, and nobody is
    asked: the task gets no attention `question` or `approval`."""
    task, session = ops.session()
    operation, answer = ops.decide(session, op_type)
    assert answer == REFUSED
    assert ops.operation(operation)[:2] == ("rejected", "question_needs_reason")
    asked = "SELECT count(*) FROM hub.task_attention WHERE task_id = %s AND reason IN ('question', 'approval')"
    assert ops.desk.rows(asked, task) == [(0,)]


def test_a_refusal_of_the_device_is_recorded_like_every_local_refusal(ops: Ops) -> None:
    """The runner refuses the question locally (`agent_runner.rules.questions`) and registers it `rejected` with its
    code; the hub keeps that code (`hub.operation.error_code`), which `list_workgroup_operations` counts per type,
    state and error code - the measure of the rule."""
    _task, session = ops.session()
    for op_type in (*QUESTIONS, "person.request"):
        operation, answer = ops.decide(session, op_type, local_check="rejected", error_code="question_needs_reason")
        assert answer == REFUSED, op_type
        assert ops.operation(operation)[:2] == ("rejected", "question_needs_reason")


def test_a_subagent_never_turns_to_a_person(ops: Ops) -> None:
    """ADR-076 section 3, HOT-53: a subagent's `human.question` and `human.approval` are denied by the hub (check H4),
    before the refusal of a main session's question; it reports to its main agent."""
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
    for op_type in QUESTIONS:
        assert ops.decide(child, op_type)[1] == {"state": "denied", "error_code": "rights_denied"}, op_type
