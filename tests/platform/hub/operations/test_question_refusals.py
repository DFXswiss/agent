"""No session turns to a person (ADR-2911 as amended by #3282) at the hub's registration
(`agent_hub.operations.register`, check H4a): a question or an open step of a main session is refused whatever its
device checked, a subagent's is denied as before, and a refusal of the device is recorded like every local refusal,
so the refusals are counted."""

from __future__ import annotations

import pytest

from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

TURNS = ("human.question", "human.approval", "person.request")
REFUSED = {"state": "rejected", "error_code": "question_needs_reason"}


@pytest.mark.parametrize("op_type", TURNS)
def test_a_question_or_an_open_step_of_a_main_session_is_refused_for_every_runner(ops: Ops, op_type: str) -> None:
    """An older runner passes it on; the hub refuses it with a code that runner knows, and nobody is
    asked: no attention record waits for a person and no task is captured."""
    task, session = ops.session()
    operation, answer = ops.decide(session, op_type)
    assert answer == REFUSED
    assert ops.operation(operation)[:2] == ("rejected", "question_needs_reason")
    asked = "SELECT count(*) FROM hub.task_attention WHERE task_id = %s AND reason IN ('question', 'approval')"
    assert ops.desk.rows(asked, task) == [(0,)]
    captured = "SELECT count(*) FROM hub.task WHERE request_operation_id = %s"
    assert ops.desk.rows(captured, operation) == [(0,)]


@pytest.mark.parametrize("person", ["owner", "member"])
def test_an_open_step_an_older_runner_hands_over_captures_no_task(ops: Ops, person: str) -> None:
    """The step that offered the owner a choice in DFXswiss/agent#3240 came as a task for a person. A registration as
    a runner before #3282 sends it - with the person, the urgency and the sealed `task.meta` of the new task - is
    refused for the task owner and for a colleague alike: no task, no notice, nothing in anybody's list."""
    _asking, session = ops.session()
    whom = {"owner": ops.scene.writer, "member": ops.scene.admin}[person]
    body, task = ops.request(session, "person.request"), new_id()
    meta = ops.scene.wg_event(ops.device, "task.meta", task=task)
    body["person_request"] = {"task_id": task, "assignee_id": whom.id, "urgency": "high", "meta_event": meta}
    response = ops.register(body)
    assert (response.status_code, response.json()) == (200, REFUSED), response.text
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]
    assert whom.browser.get("/v1/me/open-steps").json()["items"] == []
    assert ops.desk.rows("SELECT count(*) FROM hub.notification WHERE recipient_id = %s", whom.id) == [(0,)]


def test_a_refusal_of_the_device_is_recorded_like_every_local_refusal(ops: Ops) -> None:
    """The runner refuses the question locally (`agent_runner.rules.questions`) and registers it `rejected` with its
    code; the hub keeps that code (`hub.operation.error_code`), which `list_workgroup_operations` counts per type,
    state and error code - the measure of the rule."""
    _task, session = ops.session()
    for op_type in TURNS:
        operation, answer = ops.decide(session, op_type, local_check="rejected", error_code="question_needs_reason")
        assert answer == REFUSED, op_type
        assert ops.operation(operation)[:2] == ("rejected", "question_needs_reason")


def test_a_subagent_never_turns_to_a_person(ops: Ops) -> None:
    """ADR-076 section 3, HOT-53: a subagent's requests to a person are denied by the hub (check H4),
    before the refusal of a main session's; it reports to its main agent."""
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
    for op_type in TURNS:
        assert ops.decide(child, op_type)[1] == {"state": "denied", "error_code": "rights_denied"}, op_type
