"""U-HUB-workflows (ADR-906 section 1, work package WM-02): the status of a task - the built-in default workflow,
a status change through `PUT /v1/tasks/{task}/fields` with its transition and conditions, the resolution, a move to
another topic, the moves a task may take, the hub's own status changes, the row's trigger for every writer, and the
feature switched off (`agent_hub.workflows.status`, `agent_hub.workflows.conditions`, migration
`20261211180655_workflows`)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import pytest

from agent_hub.errors import HubError
from agent_hub.registry import RegistryError
from agent_hub.sessions import rows
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.tasks import fields as task_fields
from agent_hub.workflows import conditions, store, transition_conditions
from agent_hub.workflows import status as status_module
from agent_hub.workflows import task_fields as workflow_fields
from agent_hub.workflows.conditions import Condition
from tests.platform.hub.conftest import SWITCHED_OFF, switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk, frames
from tests.platform.hub.workflows.support import (
    Flow,
    assign,
    audited,
    capture,
    fields,
    move,
    refusal,
    resolution,
    status,
    stored,
    topic,
)

OFF_CONTRACT: dict[str, Any] = {"extensions": {"contract": False}}


def _moves(desk: Desk, task: str, actor: Any = None) -> dict[str, Any]:
    response = (actor or desk.scene.reader).browser.get(f"/v1/tasks/{task}/transitions")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _in_flow(desk: Desk, flow: Flow) -> tuple[str, str]:
    """A topic that uses the workflow and a captured task in it."""
    subject, task = topic(desk), capture(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    assert fields(desk, task, {"topic_id": subject}).status_code == 200
    return subject, task


# ------------------------------------------------------------------------------------- the built-in default workflow


def test_every_task_is_in_the_default_workflow_without_a_row(desk: Desk, published: MemoryPublisher) -> None:
    task = capture(desk)
    row = desk.task(task)
    assert (row["status"], row["status_id"], row["resolution_id"], row["status_at"]) == (
        "todo",
        None,
        None,
        row["created_at"],
    )
    assert _moves(desk, task) == {
        "task_id": task,
        "workflow_id": None,
        "category": "todo",
        "status_id": None,
        "transitions": [
            {"transition_id": None, "to_status_id": None, "category": "inProgress", "blocked_by": []},
            {"transition_id": None, "to_status_id": None, "category": "completed", "blocked_by": []},
        ],
    }
    assert len(audited(desk, "read.task.transitions")) == 1
    # every change is allowed, as before; the hub times it with its clock
    desk.hub.clock.advance(5)
    published.clear()
    changed = fields(desk, task, {"status": "inProgress"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["task"]["status_at"] == frames(published, "task")[-1]["status_at"] != row["status_at"]
    assert audited(desk, "task.fields")[-1][3] == {"status": "inProgress"}
    # null names the default status, which the task holds: nothing changes
    assert fields(desk, task, {"status_id": None}).status_code == 200
    assert len(audited(desk, "task.fields")) == 1
    # the built-in workflow has no status with an ID, and a task that is not completed takes no resolution
    done = resolution(desk)
    assert refusal(fields(desk, task, {"status_id": new_id()})) == (
        400,
        "request_invalid",
        {"pointers": ["/status_id"]},
    )
    assert refusal(fields(desk, task, {"resolution_id": done})) == (
        400,
        "request_invalid",
        {"pointers": ["/resolution_id"]},
    )
    assert refusal(fields(desk, task, {"status": "completed", "resolution_id": new_id()})) == (
        400,
        "request_invalid",
        {"pointers": ["/resolution_id"]},
    )
    for body in ({"status_id": 5}, {"resolution_id": "x"}, {"status_id": "open"}):
        assert fields(desk, task, body, **OFF_CONTRACT).status_code == 400
    assert stored(desk, task) == ("inProgress", None, None)


def test_a_resolution_comes_with_a_completed_status_and_goes_with_it(desk: Desk) -> None:
    task, wont, fixed = capture(desk), resolution(desk, 0), resolution(desk, 1)
    closed = fields(desk, task, {"status": "completed", "resolution_id": wont})
    assert closed.status_code == 200, closed.text
    assert (closed.json()["task"]["state"], closed.json()["task"]["resolution_id"]) == ("closed", wont)
    assert audited(desk, "task.fields")[-1][3] == {"status": "completed", "resolution_id": wont}
    # a completed task keeps its resolution unless the request names one; null is the built-in one
    assert fields(desk, task, {"urgency": "high"}).status_code == 200
    assert fields(desk, task, {"status": "completed"}).status_code == 200
    assert stored(desk, task) == ("completed", None, wont)
    assert fields(desk, task, {"resolution_id": fixed}).json()["task"]["resolution_id"] == fixed
    # an archived resolution stays on the task that holds it and is offered to no other
    path = f"/v1/orgs/{desk.org}/resolutions/{fixed}/archive"
    assert desk.scene.admin.browser.post(path, json={}).status_code == 200
    assert stored(desk, task) == ("completed", None, fixed)
    assert fields(desk, task, {"resolution_id": fixed}).status_code == 200
    other = capture(desk)
    assert refusal(fields(desk, other, {"status": "completed", "resolution_id": fixed})) == (
        400,
        "request_invalid",
        {"pointers": ["/resolution_id"]},
    )
    assert fields(desk, task, {"resolution_id": None}).json()["task"]["resolution_id"] is None
    assert fields(desk, task, {"resolution_id": wont}).status_code == 200
    # leaving the completed status reopens the task and takes the resolution away
    status_at = desk.task(task)["status_at"]
    desk.hub.clock.advance(5)
    reopened = fields(desk, task, {"status": "todo"})
    assert (reopened.json()["task"]["state"], reopened.json()["task"]["resolution_id"]) == ("idle", None)
    assert reopened.json()["task"]["status_at"] != status_at
    assert audited(desk, "task.fields")[-1][3] == {"status": "todo", "resolution_id": None}
    # a resolution of another organization is none of this one
    theirs = desk.scene.world.public_org()
    foreign = new_id()
    made = theirs.founder.browser.put(f"/v1/orgs/{theirs.id}/resolutions/{foreign}", json={"position": 0})
    assert made.status_code == 200
    assert refusal(fields(desk, task, {"status": "completed", "resolution_id": foreign}))[:2] == (
        400,
        "request_invalid",
    )


# ------------------------------------------------------------------------------------------------ an own workflow


def test_the_hub_enforces_the_transitions_of_an_own_workflow(desk: Desk, published: MemoryPublisher) -> None:
    review, parked = new_id(), new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress"), status(parked, "todo")])
    start, to_review, finish, park = new_id(), new_id(), new_id(), new_id()
    flow.transitions = [
        move(start, flow.todo, flow.doing),
        move(to_review, flow.doing, review),
        move(finish, review, flow.done),
        move(park, None, parked),
    ]
    flow.saved()
    _subject, task = _in_flow(desk, flow)
    assert desk.task(task)["status_id"] is None
    assert _moves(desk, task)["status_id"] == flow.todo
    # no transition leads there: from the default status to review, and to completed by the status code
    for body in ({"status_id": review}, {"status": "completed"}, {"status_id": flow.done}):
        assert refusal(fields(desk, task, body)) == (409, "conflict", {"reason": "transition"})
    assert stored(desk, task) == ("todo", None, None)
    # the status code is the default status of its category: the same check, and the row holds no own status
    assert fields(desk, task, {"status": "inProgress"}).status_code == 200
    assert stored(desk, task) == ("inProgress", None, None)
    # a status of the same request that names another category than the status's
    assert refusal(fields(desk, task, {"status": "todo", "status_id": review})) == (
        400,
        "request_invalid",
        {"pointers": ["/status"]},
    )
    desk.hub.clock.advance(5)
    published.clear()
    moved = fields(desk, task, {"status": "inProgress", "status_id": review})
    assert moved.status_code == 200, moved.text
    assert (moved.json()["task"]["status_id"], moved.json()["task"]["status"]) == (review, "inProgress")
    assert moved.json()["task"]["status_at"] == frames(published, "task")[-1]["status_at"]
    assert audited(desk, "task.fields")[-1][3] == {"status_id": review}
    # the same status again, and its category by the code, change nothing
    for body in ({"status_id": review}, {"status": "inProgress"}):
        assert fields(desk, task, body).status_code == 200
    assert len(audited(desk, "task.fields")) == 3
    # from every status: to the parked status of another category; the category follows the status
    assert fields(desk, task, {"status_id": parked}).status_code == 200
    assert stored(desk, task) == ("todo", parked, None)
    assert audited(desk, "task.fields")[-1][3] == {"status": "todo", "status_id": parked}
    # a default status named by its ID is stored as none
    assert refusal(fields(desk, task, {"status_id": flow.doing})) == (409, "conflict", {"reason": "transition"})
    assert fields(desk, task, {"status_id": None}, **OFF_CONTRACT).status_code == 409
    flow.transitions.append(move(new_id(), parked, flow.todo))
    flow.saved()
    assert fields(desk, task, {"status_id": flow.todo}).status_code == 200
    assert stored(desk, task) == ("todo", None, None)
    # entering a completed status closes the task; leaving it needs its transition too
    assert fields(desk, task, {"status": "inProgress"}).status_code == 200
    assert fields(desk, task, {"status_id": review}).status_code == 200
    closed = fields(desk, task, {"status_id": flow.done})
    assert (closed.json()["task"]["state"], closed.json()["task"]["status"]) == ("closed", "completed")
    assert refusal(fields(desk, task, {"status": "inProgress"})) == (409, "conflict", {"reason": "transition"})
    assert fields(desk, task, {"status_id": parked}).json()["task"]["state"] == "idle"
    assert stored(desk, task) == ("todo", parked, None)
    # a status of another workflow, an archived one and an unknown one are no status of the topic's workflow
    other = Flow(desk).saved()
    flow.statuses[3] = status(review, "inProgress", archived=True)
    flow.transitions[1]["archived"] = flow.transitions[2]["archived"] = True
    flow.saved()
    for unknown in (other.todo, review, new_id()):
        assert refusal(fields(desk, task, {"status_id": unknown})) == (
            400,
            "request_invalid",
            {"pointers": ["/status_id"]},
        )


def test_conditions_are_judged_on_the_task_as_the_request_leaves_it(desk: Desk) -> None:
    review, own_done = new_id(), new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress"), status(own_done, "completed")])
    to_review, any_review, finish, close = new_id(), new_id(), new_id(), new_id()
    flow.transitions = [
        move(to_review, flow.todo, review, "assignee_required"),
        move(finish, review, own_done, "assignee_required", "resolution_required"),
        move(close, None, flow.done, "resolution_required"),
    ]
    flow.saved()
    _subject, task = _in_flow(desk, flow)
    assert _moves(desk, task)["transitions"] == [
        {
            "transition_id": to_review,
            "to_status_id": review,
            "category": "inProgress",
            "blocked_by": [{"condition": "assignee_required", "field": "assignee_id"}],
        },
        {
            "transition_id": close,
            "to_status_id": flow.done,
            "category": "completed",
            "blocked_by": [{"condition": "resolution_required", "field": "resolution_id"}],
        },
    ]
    assert refusal(fields(desk, task, {"status_id": review})) == (
        409,
        "conflict",
        {"reason": "condition", "conditions": ["assignee_required"]},
    )
    # the person given with the move meets the condition
    assert fields(desk, task, {"status_id": review, "assignee_id": desk.scene.writer.id}).status_code == 200
    wont = resolution(desk)
    assert _moves(desk, task)["transitions"][0]["blocked_by"] == [
        {"condition": "resolution_required", "field": "resolution_id"}
    ]
    # both conditions fail without the person; the built-in resolution does not meet `resolution_required`
    assert refusal(fields(desk, task, {"status_id": own_done, "assignee_id": None})) == (
        409,
        "conflict",
        {"reason": "condition", "conditions": ["assignee_required", "resolution_required"]},
    )
    assert refusal(fields(desk, task, {"status": "completed"})) == (
        409,
        "conflict",
        {"reason": "condition", "conditions": ["resolution_required"]},
    )
    done = fields(desk, task, {"status_id": own_done, "resolution_id": wont})
    assert done.status_code == 200, done.text
    assert (done.json()["task"]["state"], stored(desk, task)) == ("closed", ("completed", own_done, wont))
    assert audited(desk, "task.fields")[-1][3] == {"status": "completed", "status_id": own_done, "resolution_id": wont}
    # between two completed statuses the stored resolution counts for the move
    assert _moves(desk, task)["transitions"] == [
        {"transition_id": close, "to_status_id": flow.done, "category": "completed", "blocked_by": []}
    ]
    assert fields(desk, task, {"status_id": flow.done}).status_code == 200
    assert stored(desk, task) == ("completed", None, wont)
    # of a transition from the status and one from every status the hub takes one that passes
    flow.transitions.append(move(any_review, None, review))
    flow.saved()
    other = capture(desk)
    assert fields(desk, other, {"topic_id": desk.task(task)["topic_id"]}).status_code == 200
    assert _moves(desk, other)["transitions"][0] == {
        "transition_id": any_review,
        "to_status_id": review,
        "category": "inProgress",
        "blocked_by": [],
    }
    assert fields(desk, other, {"status_id": review}).status_code == 200


def test_a_move_to_another_topic_keeps_the_category(desk: Desk) -> None:
    review = new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress")])
    flow.transitions = [move(new_id(), None, review), move(new_id(), None, flow.done, "assignee_required")]
    flow.saved()
    check = new_id()
    other = Flow(desk, statuses=[status(check, "inProgress")])
    other.saved()
    first, task = _in_flow(desk, flow)
    second, third = topic(desk), topic(desk)
    assert assign(desk, second, flow.id).status_code == 200
    assert assign(desk, third, other.id).status_code == 200
    assert fields(desk, task, {"status_id": review}).status_code == 200
    # two topics that share a workflow: the status stays
    assert fields(desk, task, {"topic_id": second}).status_code == 200
    assert stored(desk, task) == ("inProgress", review, None)
    assert audited(desk, "task.fields")[-1][3] == {"topic_id": second, "status_id": review, "status_kept": True}
    # another workflow: the default status of the category there, without a transition check (it has none)
    assert fields(desk, task, {"topic_id": third}).status_code == 200
    assert stored(desk, task) == ("inProgress", None, None)
    assert audited(desk, "task.fields")[-1][3] == {"topic_id": third, "status_id": None}
    # a status of the target workflow named with the move is a change there, with its checks
    assert refusal(fields(desk, task, {"topic_id": first, "status_id": check})) == (
        400,
        "request_invalid",
        {"pointers": ["/status_id"]},
    )
    assert refusal(fields(desk, task, {"topic_id": first, "status": "completed"})) == (
        409,
        "conflict",
        {"reason": "condition", "conditions": ["assignee_required"]},
    )
    assert fields(desk, task, {"topic_id": first, "status_id": review}).status_code == 200
    assert stored(desk, task) == ("inProgress", review, None)
    # no topic: the built-in default workflow
    assert fields(desk, task, {"topic_id": None}).status_code == 200
    assert stored(desk, task) == ("inProgress", None, None)
    assert _moves(desk, task)["workflow_id"] is None


def test_the_moves_of_a_task_are_read_by_its_readers_only(desk: Desk) -> None:
    task = capture(desk)
    assert desk.scene.stranger.browser.get(f"/v1/tasks/{task}/transitions").status_code == 404
    assert desk.scene.reader.browser.get(f"/v1/tasks/{new_id()}/transitions").status_code == 404
    assert desk.scene.reader.browser.get("/v1/tasks/x/transitions", **OFF_CONTRACT).status_code == 404


def test_the_hubs_own_status_changes_pass_no_transition(desk: Desk) -> None:
    """Open decision D-906-10, built by its recommendation: the close paths and the first prompt follow facts that
    have happened and leave the task in the default status of the target category."""
    review = new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress")])
    flow.transitions = [move(new_id(), None, review), move(new_id(), None, flow.done, "resolution_required")]
    flow.saved()
    _subject, task = _in_flow(desk, flow)
    assert fields(desk, task, {"status_id": review}).status_code == 200
    closed = desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    row = desk.task(task)
    assert (row["status"], row["status_id"], row["resolution_id"], row["status_at"]) == (
        "completed",
        None,
        None,
        row["state_at"],
    )
    # the first prompt of a captured task moves it to the default status of `inProgress`, whatever the workflow says
    strict = Flow(desk).saved()
    _other, captured = _in_flow(desk, strict)
    assert refusal(fields(desk, captured, {"status": "inProgress"})) == (409, "conflict", {"reason": "transition"})
    assert desk.prompt(desk.scene.writer, captured).status_code == 200
    assert stored(desk, captured) == ("inProgress", None, None)


# ------------------------------------------------------------------------------------------ the row for every writer


def test_the_trigger_repairs_what_any_writer_leaves(desk: Desk) -> None:
    """The statements of a writer that knows only the status code - the previous hub release during a rollout and
    after a rollback - and of one that names an invalid status leave a valid row (ADR-906 section 12, invariant 6)."""
    review, own_done = new_id(), new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress"), status(own_done, "completed")])
    flow.transitions = [move(new_id(), None, review), move(new_id(), None, own_done)]
    flow.saved()
    subject, task = _in_flow(desk, flow)
    plain = topic(desk)
    wont = resolution(desk)

    def write(assignments: str, *params: object) -> tuple[str, str | None, str | None]:
        desk.execute(f"UPDATE hub.task SET {assignments} WHERE id = %s", *params, task)
        return stored(desk, task)

    assert fields(desk, task, {"status": "inProgress"}, **OFF_CONTRACT).status_code == 409
    assert write("status = 'inProgress'") == ("inProgress", None, None)
    assert write("status_id = %s", review) == ("inProgress", review, None)
    # a status of another category, a default status by its ID, an unknown and an archived one become none
    assert write("status_id = %s", own_done) == ("inProgress", None, None)
    assert write("status_id = %s", flow.doing) == ("inProgress", None, None)
    desk.execute("UPDATE hub.workflow_status SET archived_at = %s WHERE id = %s", desk.hub.clock(), review)
    assert write("status_id = %s", review) == ("inProgress", None, None)
    desk.execute("UPDATE hub.workflow_status SET archived_at = NULL WHERE id = %s", review)
    assert write("status_id = %s", review) == ("inProgress", review, None)
    # a write that touches neither status nor topic leaves the row as it is
    ((before,),) = desk.rows("SELECT status_at FROM hub.task WHERE id = %s", task)
    assert write("urgency = 'high'") == ("inProgress", review, None)
    # the status code of the same category keeps the status, of another category takes it away
    assert write("status = 'inProgress'") == ("inProgress", review, None)
    assert desk.rows("SELECT status_at FROM hub.task WHERE id = %s", task) == [(before,)]
    assert write("status = 'todo'") == ("todo", None, None)
    ((after,),) = desk.rows("SELECT status_at FROM hub.task WHERE id = %s", task)
    assert after > before
    # a resolution on a task that is not completed is cleared; a close keeps what the statement names
    assert write("resolution_id = %s", wont) == ("todo", None, None)
    now = desk.hub.clock()
    assert write(
        "state = 'closed', state_at = %s, closed_at = %s, status_id = %s, resolution_id = %s", now, now, own_done, wont
    ) == (
        "completed",
        own_done,
        wont,
    )
    assert desk.rows("SELECT status_at FROM hub.task WHERE id = %s", task) == [(now,)]
    # a reopening by the state alone: the category follows (0044), the own status and the resolution go
    assert write("state = 'idle', closed_at = NULL") == ("inProgress", None, None)
    # a topic with another workflow, or none: the own status goes; a writer that times the change itself is kept
    assert write("status_id = %s", review) == ("inProgress", review, None)
    assert write("topic_id = %s", plain) == ("inProgress", None, None)
    assert write("topic_id = %s, status_id = %s, status_at = %s", subject, review, now) == ("inProgress", review, None)
    assert desk.rows("SELECT status_at FROM hub.task WHERE id = %s", task) == [(now,)]
    assert write("topic_id = NULL") == ("inProgress", None, None)
    # a new row: an invalid status is none, the time of the status is the creation unless the statement names one
    created = new_id()
    desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, topic_id,"
        " status_id, resolution_id) VALUES (%s, %s, %s, %s, 'working', %s, %s, %s, %s, %s, %s)",
        created,
        desk.org,
        desk.wg,
        desk.scene.writer.id,
        now,
        now,
        now,
        subject,
        own_done,
        wont,
    )
    assert stored(desk, created) == ("inProgress", None, None)
    assert desk.rows("SELECT status_at FROM hub.task WHERE id = %s", created) == [(now,)]
    # every overwritten status and resolution of a task is kept
    kept = desk.rows("SELECT count(*) FROM hub.row_history WHERE table_name = 'task' AND row_key ->> 'id' = %s", task)
    assert kept[0][0] >= 8


def test_a_change_of_the_configuration_is_never_waited_behind(desk: Desk) -> None:
    review = new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress")])
    flow.transitions = [move(new_id(), None, review)]
    flow.saved()
    _subject, task = _in_flow(desk, flow)
    with desk.hub.pool.connection() as held, held.transaction():
        held.execute("SELECT 1 FROM hub.workflow WHERE id = %s FOR UPDATE", (flow.id,))
        busy = fields(desk, task, {"status_id": review})
        assert (busy.status_code, busy.json()["error"], busy.headers["retry-after"]) == (503, "unavailable", "1")
        # a request that names no status takes no lock
        assert fields(desk, task, {"urgency": "high"}).status_code == 200
    assert stored(desk, task) == ("todo", None, None)
    assert fields(desk, task, {"status_id": review}).status_code == 200


def test_a_topic_given_another_workflow_meanwhile_is_no_place(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    flow, other = Flow(desk).saved(), Flow(desk).saved()
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    found = iter([UUID(flow.id), UUID(other.id)])
    monkeypatch.setattr(store, "topic_workflow", lambda connection, org, topic, lock="": next(found))
    with desk.hub.pool.connection() as connection, pytest.raises(HubError) as error:
        status_module.place(connection, UUID(desk.org), UUID(subject), hold=True)
    assert (error.value.code, error.value.headers) == ("unavailable", {"Retry-After": "1"})


def test_place_and_its_statuses(desk: Desk) -> None:
    review = new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress")]).saved()
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    with desk.hub.pool.connection() as connection:
        org = UUID(desk.org)
        built_in = status_module.place(connection, org, None)
        own = status_module.place(connection, org, UUID(subject))
        assert store.topic_workflow(connection, org, UUID(new_id())) is None
        # the same ref in another organization is another topic, without a workflow of its own
        assert store.topic_workflow(connection, UUID(new_id()), UUID(subject)) is None
    assert (built_in.workflow, built_in.effective("todo", None), built_in.keeps("todo", UUID(review))) == (
        None,
        None,
        None,
    )
    assert (own.workflow, own.default("completed"), own.effective("todo", None)) == (
        UUID(flow.id),
        UUID(flow.done),
        UUID(flow.todo),
    )
    assert own.effective("inProgress", UUID(review)) == UUID(review)
    assert own.keeps("inProgress", UUID(review)) == UUID(review)
    # a workflow whose stored rows miss a default status takes no move: a refusal, never a hanging request
    broken = status_module.Place(UUID(flow.id), {UUID(review): ("inProgress", False)})
    with pytest.raises(HubError) as error:
        broken.default("todo")
    assert (error.value.code, error.value.detail) == ("conflict", {"reason": "transition"})
    # a status of another category, a default status and none are kept as none
    assert (own.keeps("todo", UUID(review)), own.keeps("todo", UUID(flow.todo)), own.keeps("todo", None)) == (
        None,
        None,
        None,
    )


# ------------------------------------------------------------------------------------------- the condition catalog


def test_the_condition_catalog_is_an_extension_point() -> None:
    found = conditions.configure()
    # the catalog of every area, areas sorted: the dates' `due_date_required` (ADR-906 section 5, WM-09), this area's
    # two, then the hierarchy's `children_done` (ADR-906 section 2, WM-03) and the points of the sprints area
    # (`points_required`, ADR-906 section 4, WM-07)
    assert {code: found[code] for code in transition_conditions.CONDITIONS} == transition_conditions.CONDITIONS
    assert list(found) == [
        "due_date_required",
        "assignee_required",
        "resolution_required",
        "children_done",
        "points_required",
    ]
    assert [entry.field for entry in found.values()] == ["due_date", "assignee_id", "resolution_id", None, "points"]
    conditions._state.clear()
    assert conditions.registered() == found
    for bad in ({"Assignee": found["assignee_required"]}, {1: found["assignee_required"]}, {"points_given": len}):
        with pytest.raises(RegistryError, match="must map condition codes to Condition entries"):
            conditions.configure(bad)  # type: ignore[arg-type]
    assert conditions.registered() == found


def test_a_condition_nobody_can_judge_never_passes(desk: Desk) -> None:
    task = TaskRow(UUID(new_id()), UUID(desk.org), UUID(desk.wg), UUID(desk.scene.writer.id), "idle", None)
    seen: list[Mapping[str, Any]] = []

    def points(connection: Any, row: TaskRow, after: Mapping[str, Any]) -> bool:
        seen.append(after)
        return row is task and after["points"] > 3

    conditions.configure({**conditions.configure(), "points_given": Condition(holds=points)})
    with desk.hub.pool.connection() as connection:
        codes = ["points_given", "removed_condition", "assignee_required"]
        assert conditions.failed(connection, task, {"points": 5, "assignee_id": None}, codes) == [
            "removed_condition",
            "assignee_required",
        ]
        assert conditions.failed(connection, task, {"points": 1, "assignee_id": task.owner_id}, codes[:1]) == codes[:1]
    assert seen == [{"points": 5, "assignee_id": None}, {"points": 1, "assignee_id": task.owner_id}]


def test_a_transition_carries_at_most_eight_conditions(desk: Desk) -> None:
    extra = {f"extra_{index}": Condition(holds=lambda connection, task, after: True) for index in range(9)}
    conditions.configure({**conditions.configure(), **extra})
    flow = Flow(desk)
    flow.transitions = [move(new_id(), None, flow.done, *list(extra)[:8])]
    assert flow.put(**OFF_CONTRACT).status_code == 200
    more = Flow(desk)
    more.transitions = [move(new_id(), None, more.done, *extra)]
    assert refusal(more.put(**OFF_CONTRACT))[:2] == (400, "request_invalid")


def test_a_condition_without_a_field_is_answered_so(desk: Desk) -> None:
    conditions.configure({**conditions.configure(), "never": Condition(holds=lambda connection, task, after: False)})
    flow = Flow(desk).saved()
    _subject, task = _in_flow(desk, flow)
    edge = new_id()
    desk.execute(
        "INSERT INTO hub.workflow_transition (id, workflow_id, org_id, from_status_id, to_status_id, conditions,"
        ' position) VALUES (%s, %s, %s, NULL, %s, \'["never", "gone"]\', 0)',
        edge,
        flow.id,
        desk.org,
        flow.doing,
    )
    found = desk.scene.reader.browser.get(f"/v1/tasks/{task}/transitions", **OFF_CONTRACT).json()
    assert found["transitions"] == [
        {
            "transition_id": edge,
            "to_status_id": flow.doing,
            "category": "inProgress",
            "blocked_by": [{"condition": "never", "field": None}, {"condition": "gone", "field": None}],
        }
    ]


# ------------------------------------------------------------------------------------------------- the registration


def test_the_fields_of_the_workflows_area() -> None:
    found = task_fields.configure()
    # areas in sorted order: the boards (ADR-906 section 3, WM-05), the dates (section 5, WM-09), the tasks, the
    # workflows, the hierarchy (section 2)
    assert list(found)[:9] == [
        *("rank", "start_date", "due_date", "status", "urgency"),
        *("assignee_id", "topic_id", "status_id", "resolution_id"),
    ]
    for name, entry in workflow_fields.FIELDS.items():
        assert found[name] is entry
        assert (entry.feature, entry.after_status, entry.types) == ("work_management", True, (str,))
        # a change of either tells the task's watchers (ADR-906 section 9): the package of the field marks it
        assert (entry.notifies, entry.topic_move) == (True, None)
    assert [name for name, entry in found.items() if entry.after_status] == ["status_id", "resolution_id"]


def test_the_sealed_names_are_an_admins(desk: Desk) -> None:
    scene = desk.scene
    for kind in ("workflow.profile", "resolution.profile"):
        taken = scene.post(scene.admin, scene.org_event(scene.admin, kind, ref=new_id()))
        assert taken.status_code == 200, taken.text
        refused = scene.post(scene.writer, scene.org_event(scene.writer, kind, ref=new_id()))
        assert (refused.status_code, refused.json()["error"]) == (400, "author_not_writer")
    listed = scene.reader.browser.get(f"/v1/scopes/{desk.org}/events?kinds=workflow.profile,resolution.profile")
    assert listed.status_code == 200, listed.text
    kinds = [stored_event["event"]["header"]["kind"] for stored_event in listed.json()["events"]]
    assert kinds == ["workflow.profile", "resolution.profile"]


# ------------------------------------------------------------------------------------------------------ switched off


def _own_status(desk: Desk) -> tuple[str, str, str]:
    """A workflow with a status, a topic that uses it and a task in that status, stored as a hub with the feature on
    stored them (the routes do not exist while it is off)."""
    flow, review, subject, task = new_id(), new_id(), topic(desk), capture(desk)
    now, admin = desk.hub.clock(), desk.scene.admin.id
    desk.execute(
        "INSERT INTO hub.workflow (id, org_id, created_by, created_at) VALUES (%s, %s, %s, %s)",
        flow,
        desk.org,
        admin,
        now,
    )
    desk.execute(
        "INSERT INTO hub.workflow_status (id, workflow_id, org_id, category, position) VALUES (%s, %s, %s, 'todo', 0)",
        review,
        flow,
        desk.org,
    )
    desk.execute(
        "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, updated_by, updated_at)"
        " VALUES (%s, %s, %s, %s, %s)",
        subject,
        desk.org,
        flow,
        admin,
        now,
    )
    desk.execute("UPDATE hub.task SET topic_id = %s, status_id = %s WHERE id = %s", subject, review, task)
    return flow, review, task


@switched_off
def test_switched_off_nothing_of_work_management_is_reachable(desk: Desk) -> None:
    """Off: the routes do not exist, the fields and the event kinds are refused, the row carries no field of the
    feature - and what was stored while it was on stays valid (ADR-906 section 12, invariants 10 and 11)."""
    flow, review, task = _own_status(desk)
    org, admin = desk.org, desk.scene.admin.browser
    assert stored(desk, task) == ("todo", review, None)
    for path in (
        f"/v1/orgs/{org}/workflows",
        f"/v1/orgs/{org}/workflows/{flow}",
        f"/v1/orgs/{org}/resolutions",
        f"/v1/orgs/{org}/topics/work",
        f"/v1/orgs/{org}/topics/{new_id()}/work",
        f"/v1/tasks/{task}/transitions",
    ):
        assert refusal(admin.get(path, **OFF_CONTRACT)) == (404, "not_found", None), path
    for method, path, body in (
        ("put", f"/v1/orgs/{org}/workflows/{new_id()}", Flow(desk).body()),
        ("post", f"/v1/orgs/{org}/workflows/{flow}/archive", {}),
        ("post", f"/v1/orgs/{org}/workflows/{flow}/unarchive", {}),
        ("put", f"/v1/orgs/{org}/resolutions/{new_id()}", {"position": 0}),
        ("post", f"/v1/orgs/{org}/resolutions/{new_id()}/archive", {}),
        ("post", f"/v1/orgs/{org}/resolutions/{new_id()}/unarchive", {}),
        ("put", f"/v1/orgs/{org}/topics/{new_id()}/workflow", {"workflow_id": None}),
    ):
        assert refusal(getattr(admin, method)(path, json=body, **OFF_CONTRACT)) == (404, "not_found", None), path
    for body, pointers in (
        ({"status_id": None}, ["/status_id"]),
        ({"resolution_id": None, "status": "completed"}, ["/resolution_id"]),
    ):
        assert refusal(fields(desk, task, body, **OFF_CONTRACT)) == (400, "request_invalid", {"pointers": pointers})
    row = desk.task(task)
    assert not {"status_id", "resolution_id", "status_at"} & set(row)
    # a status code is written as before the feature: no transition is asked for, and the row stays valid
    changed = fields(desk, task, {"status": "inProgress"})
    assert changed.status_code == 200, changed.text
    assert not {"status_id", "resolution_id", "status_at"} & set(changed.json()["task"])
    assert stored(desk, task) == ("inProgress", None, None)
    assert audited(desk, "task.fields")[-1][3] == {"status": "inProgress"}
    scene = desk.scene
    for kind in ("workflow.profile", "resolution.profile"):
        refused = scene.post(scene.admin, scene.org_event(scene.admin, kind, ref=new_id()), **OFF_CONTRACT)
        assert (refused.status_code, refused.json()["error"]) == (400, "kind_not_allowed")
        read = scene.reader.browser.get(f"/v1/scopes/{org}/events?kinds={kind}", **OFF_CONTRACT)
        assert (read.status_code, read.json()["error"]) == (400, "request_invalid")


def test_the_row_carries_the_fields_only_while_the_hub_serves_the_feature(desk: Desk) -> None:
    task = capture(desk)
    with desk.hub.pool.connection() as connection:
        on = rows.task_json(connection, task)
        rows.bind(SWITCHED_OFF)
        try:
            off = rows.task_json(connection, task)
        finally:
            rows.bind(desk.hub.config.features)
    assert on is not None
    assert off is not None
    # with the fields of the hierarchy (ADR-906 section 2, WM-03), whose own test is in tests/platform/hub/workitems
    assert set(on) - set(off) >= {"status_id", "resolution_id", "status_at"}
    assert {"filter.profile", "workflow.profile", "resolution.profile"} <= SWITCHED_OFF.off_kinds()
    assert desk.hub.config.features.off_kinds() == frozenset()
