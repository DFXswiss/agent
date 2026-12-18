"""U-HUB-tasks (ADR-906, work package WM-01): the task fields as an extension point (`agent_hub.tasks.fields`,
`<area>/task_fields.py:FIELDS`) - the four ticket fields as the first entries of the base (the rank of the boards area,
ADR-906 section 3, sorts before them) with their unchanged behaviour through
`PUT /v1/tasks/{task}/fields`, and a field of a feature: taken while the feature is on, refused while it is off."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.detail_schemas import DETAIL_SCHEMAS
from agent_hub.errors import HubError
from agent_hub.features import WORK_MANAGEMENT, Switches
from agent_hub.registry import RegistryError
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.tasks import fields, task_fields
from agent_hub.tasks.fields import TaskField
from tests.platform.hub.conftest import SWITCHED_OFF, switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk, audit_rows, frames

ON = Switches("local", frozenset({WORK_MANAGEMENT}))
DISCOVERED = [
    "rank",
    *("start_date", "due_date"),  # ADR-906 section 5, WM-09 (tests/platform/hub/dates)
    *("status", "urgency", "assignee_id", "topic_id", "status_id", "resolution_id"),
    *("issue_type", "type_id", "parent_id", "color"),
    *("estimate_seconds", "remaining_seconds"),  # ADR-906 section 9, WM-16b (tests/platform/hub/worklogs)
    *("sprint_id", "points"),  # ADR-906 section 4, WM-07 (tests/platform/hub/sprints)
]
"""The discovered fields in their order (areas sorted): the rank of the boards area (ADR-906 section 3,
`agent_hub.boards.task_fields`), the two dates of the dates area (ADR-906 section 5, `agent_hub.dates.task_fields`),
the four ticket fields of the tasks area, then the two of the workflows area (ADR-906 section 1,
`agent_hub.workflows.task_fields`), then the four of the hierarchy (ADR-906 section 2,
`agent_hub.workitems.task_fields`)."""
TICKET = DISCOVERED[3:7]
"""The four ticket fields of the tasks area."""
FLAG = "model_consent"
"""A column of `hub.task` no registered field writes: the test field of a feature."""
SEEN: list[tuple[str, Any, str]] = []


def _flag(value: Any, pointer: str) -> bool:
    return bool(value)


def _flag_check(connection: Any, task: TaskRow, value: Any, pointer: str) -> None:
    SEEN.append((str(task.id), value, pointer))


def _flag_after_move(connection: Any, task: TaskRow, topic: UUID | None) -> bool:
    SEEN.append((str(task.id), topic, "move"))
    return False


def _flag_audit(value: Any) -> int:
    return int(value)


TEST_FIELD = TaskField(
    parse=_flag,
    types=(bool,),
    check=_flag_check,
    audit=_flag_audit,
    notifies=True,
    topic_move=_flag_after_move,
    feature=WORK_MANAGEMENT,
)


@pytest.fixture(autouse=True)
def discovered_fields() -> Iterator[None]:
    """Every test starts and ends with the discovered fields."""
    fields.configure()
    SEEN.clear()
    yield
    fields.configure()


@pytest.fixture
def with_test_field(monkeypatch: pytest.MonkeyPatch) -> dict[str, TaskField]:
    """The test field registered beside the discovered ones. The audit detail of `task.fields` is a closed contract
    (`contracts/audit/task.fields.json`), so a package that adds a field adds its property there; the test field's
    property is added to the loaded schema for the test."""
    schema = DETAIL_SCHEMAS["task.fields"]
    properties = {**schema["properties"], FLAG: [{"type": "integer"}]}
    monkeypatch.setitem(DETAIL_SCHEMAS, "task.fields", {**schema, "properties": properties})
    return fields.configure({**fields.configure(), FLAG: TEST_FIELD})


def refused(body: Any, switches: Switches = ON) -> list[str]:
    with pytest.raises(HubError) as error:
        fields.requested(body, switches)
    assert (error.value.code, error.value.status) == ("request_invalid", 400)
    return list((error.value.detail or {})["pointers"])


def _capture(desk: Desk) -> str:
    task = new_id()
    actor = desk.scene.writer
    events = [desk.scene.wg_event(actor, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)]
    response = actor.browser.post("/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": events})
    assert response.status_code == 200, response.text
    return task


def _topic(desk: Desk) -> str:
    topic = new_id()
    response = desk.scene.post(desk.scene.writer, desk.scene.org_event(desk.scene.writer, "topic.profile", ref=topic))
    assert response.status_code == 200, response.text
    return topic


def _put(desk: Desk, task: str, body: Any) -> Any:
    return desk.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json=body, extensions={"contract": False})


def _audited(desk: Desk) -> list[Any]:
    """The details of the audit rows `task.fields`, oldest first. `audit_rows` checks a detail against the closed
    contract, which has no property of the test field (a package adds its field's there)."""
    return [row[0] for row in desk.rows("SELECT detail FROM hub.audit WHERE action = 'task.fields' ORDER BY seq")]


def _flag_of(desk: Desk, task: str) -> bool:
    return bool(desk.rows(f"SELECT {FLAG} FROM hub.task WHERE id = %s", task)[0][0])


# ------------------------------------------------------------------------------------------------- the registration


def test_the_four_ticket_fields_are_the_first_entries_of_the_base() -> None:
    found = fields.configure()
    assert list(found) == DISCOVERED
    assert {name: found[name] for name in TICKET} == task_fields.FIELDS
    assert fields.registered() is found
    for entry in task_fields.FIELDS.values():
        assert entry.after_status is False
        # a change of each tells the task's watchers (ADR-906 section 9; tests/platform/hub/watchers/test_changes.py)
        assert (entry.feature, entry.notifies, entry.topic_move, entry.types) == (None, True, None, (str,))
        assert entry.audit is fields.audit_text
    assert {name: entry.notify_kind for name, entry in found.items() if entry.notify_kind} == {
        "status": "task.status",
        "status_id": "task.status",
    }
    assert (found["status"].check, found["urgency"].check) == (None, None)


def test_registered_discovers_on_first_use() -> None:
    fields._state.clear()
    assert list(fields.registered()) == DISCOVERED


@pytest.mark.parametrize(
    ("found", "message"),
    [
        ({"Status": TEST_FIELD}, "must map column names to TaskField entries"),
        ({"status; DROP": TEST_FIELD}, "must map column names to TaskField entries"),
        ({1: TEST_FIELD}, "must map column names to TaskField entries"),
        ({"velocity": _flag}, "must map column names to TaskField entries"),
        ({"velocity": TaskField(parse=_flag, feature="unknown")}, "velocity names no feature of agent_hub.features"),
    ],
)
def test_an_entry_out_of_form_is_refused(found: Any, message: str) -> None:
    with pytest.raises(RegistryError, match=message):
        fields.configure(found)
    assert list(fields.registered()) == DISCOVERED


def test_audit_text_is_the_text_of_a_value() -> None:
    assert (fields.audit_text(None), fields.audit_text("low"), fields.audit_text(UUID(int=7))) == (
        None,
        "low",
        "00000000-0000-0000-0000-000000000007",
    )


# ------------------------------------------------------------------------------------------------- the request body


def test_requested_parses_the_named_fields_in_registered_order() -> None:
    person, topic = new_id(), new_id()
    body = {"topic_id": topic, "assignee_id": person, "urgency": "high", "status": "todo"}
    found = fields.requested(body, ON)
    assert list(found.items()) == [
        ("status", "todo"),
        ("urgency", "high"),
        ("assignee_id", UUID(person)),
        ("topic_id", UUID(topic)),
    ]
    assert fields.requested({"assignee_id": None, "topic_id": None}, SWITCHED_OFF) == {
        "assignee_id": None,
        "topic_id": None,
    }


@pytest.mark.parametrize(
    ("body", "pointers"),
    [
        ({}, [""]),
        ({"velocity": 3}, [""]),
        ({"status": "todo", "velocity": 3}, [""]),
        ({"status": 5}, ["/status"]),
        ({"urgency": True, "assignee_id": 7, "velocity": 3}, ["/urgency", "/assignee_id", ""]),
        ({"topic_id": ["x"]}, ["/topic_id"]),
        ({"status": None}, ["/status"]),
        ({"urgency": None}, ["/urgency"]),
        ({"status": "done"}, ["/status"]),
        ({"status": "done", "urgency": "critical"}, ["/status"]),
        ({"assignee_id": "x"}, ["/assignee_id"]),
        ({"topic_id": "01930003-0000-7000-8000-00000000000A"}, ["/topic_id"]),
    ],
)
def test_requested_refuses_a_body_out_of_form(body: dict[str, Any], pointers: list[str]) -> None:
    assert refused(body) == pointers


def test_optional_id() -> None:
    value = new_id()
    assert fields.optional_id(None, "/x") is None
    assert fields.optional_id(value, "/x") == UUID(value)
    for bad in (7, value.upper(), value.replace("-", ""), "x", ""):
        with pytest.raises(HubError) as error:
            fields.optional_id(bad, "/x")
        assert error.value.detail == {"pointers": ["/x"]}


def test_a_field_of_a_feature_is_taken_only_while_the_feature_is_on(with_test_field: dict[str, TaskField]) -> None:
    assert list(with_test_field) == [*DISCOVERED, FLAG]
    assert fields.requested({FLAG: True, "status": "todo"}, ON) == {"status": "todo", FLAG: True}
    assert refused({FLAG: "yes"}) == [f"/{FLAG}"]  # another JSON type than the field's
    assert refused({FLAG: 1}) == [f"/{FLAG}"]
    assert refused({FLAG: True}, SWITCHED_OFF) == [f"/{FLAG}"]
    assert refused({FLAG: None, "status": 1, "x": 1}, SWITCHED_OFF) == ["/status", f"/{FLAG}", ""]
    assert fields.requested({"status": "todo"}, SWITCHED_OFF) == {"status": "todo"}


# ------------------------------------------------------------------------------------------------- the route


def test_the_route_refuses_what_the_hub_does_not_take(desk: Desk) -> None:
    """The unchanged answers of the route: the pointer of an unknown field is the body (its name is request text)."""
    task = _capture(desk)
    for body, pointers in (
        ({"velocity": 3}, [""]),
        ({"status": 5}, ["/status"]),
        ({"urgency": "high", "velocity": 3}, [""]),
        ({"status": None}, ["/status"]),
        ({"assignee_id": 7, "topic_id": False}, ["/assignee_id", "/topic_id"]),
    ):
        response = _put(desk, task, body)
        assert (response.status_code, response.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": pointers}},
        )
    out_of_form: list[Any] = [[], "status", 3]
    for other in out_of_form:
        response = _put(desk, task, other)
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert audit_rows(desk, "task.fields") == []


def test_a_registered_field_is_checked_written_and_audited(
    desk: Desk, published: MemoryPublisher, with_test_field: dict[str, TaskField]
) -> None:
    task = _capture(desk)
    published.clear()
    response = _put(desk, task, {FLAG: True, "urgency": "high"})
    assert response.status_code == 200, response.text
    assert _flag_of(desk, task) is True
    assert [(task, True, f"/{FLAG}")] == SEEN
    assert _audited(desk)[-1] == {"urgency": "high", FLAG: 1}
    assert frames(published, "task")[-1]["urgency"] == "high"
    # the stored value again changes nothing
    published.clear()
    assert _put(desk, task, {FLAG: True}).status_code == 200
    assert frames(published, "task") == []
    assert len(_audited(desk)) == 1


def test_a_move_to_another_topic_sets_what_the_field_says(desk: Desk, with_test_field: dict[str, TaskField]) -> None:
    task, topic, other = _capture(desk), _topic(desk), _topic(desk)
    assert _put(desk, task, {FLAG: True, "topic_id": topic}).status_code == 200
    # the request names the field itself: its value stays the request's, the field is not asked
    assert _flag_of(desk, task) is True
    assert [seen for seen in SEEN if seen[2] == "move"] == []
    # the same topic again is no move
    assert _put(desk, task, {"topic_id": topic}).status_code == 200
    assert [seen for seen in SEEN if seen[2] == "move"] == []
    # a move: the field takes the value of its entry, written and audited with the topic
    assert _put(desk, task, {"topic_id": other}).status_code == 200
    assert [seen for seen in SEEN if seen[2] == "move"] == [(task, UUID(other), "move")]
    assert _flag_of(desk, task) is False
    assert _audited(desk)[-1] == {"topic_id": other, FLAG: 0}
    # a move to no topic asks the field as well; its value is the stored one, so only the topic changes
    assert _put(desk, task, {"topic_id": None}).status_code == 200
    assert SEEN[-1] == (task, None, "move")
    assert _audited(desk)[-1] == {"topic_id": None}


def test_a_failing_check_refuses_the_request(desk: Desk) -> None:
    def never(connection: Any, task: TaskRow, value: Any, pointer: str) -> None:
        raise HubError("request_invalid", detail={"pointers": [pointer]})

    fields.configure({**fields.configure(), FLAG: TaskField(parse=_flag, types=(bool,), check=never)})
    task = _capture(desk)
    response = _put(desk, task, {FLAG: True, "urgency": "high"})
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": [f"/{FLAG}"]})
    assert desk.task(task)["urgency"] == "normal"
    assert _flag_of(desk, task) is False


@switched_off
def test_switched_off_the_field_is_refused_and_the_old_fields_work(
    desk: Desk, published: MemoryPublisher, with_test_field: dict[str, TaskField]
) -> None:
    """Off: the field of the feature is `400 request_invalid` at its pointer and nothing is written; the four ticket
    fields behave as before; what the hub keeps in step on a move is still kept (ADR-906 section 12, invariant 10)."""
    task, topic = _capture(desk), _topic(desk)
    desk.execute(f"UPDATE hub.task SET {FLAG} = true WHERE id = %s", task)
    refusal = _put(desk, task, {FLAG: False, "urgency": "high"})
    assert (refusal.status_code, refusal.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": [f"/{FLAG}"]}},
    )
    assert (_flag_of(desk, task), desk.task(task)["urgency"]) == (True, "normal")
    published.clear()
    body = {"urgency": "urgent", "assignee_id": desk.scene.admin.id, "status": "inProgress"}
    changed = desk.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json=body)
    assert changed.status_code == 200, changed.text
    assert set(changed.json()) == {"task"}
    assert audit_rows(desk, "task.fields")[-1][3] == body
    assert frames(published, "task")[-1]["urgency"] == "urgent"
    assert _put(desk, task, {"topic_id": topic}).status_code == 200
    assert _flag_of(desk, task) is False
    assert _audited(desk)[-1] == {"topic_id": topic, FLAG: 0}
