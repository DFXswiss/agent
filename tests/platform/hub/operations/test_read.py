"""U-HUB-operations: the browser reads `GET /v1/tasks/{task}/operations` and `GET /v1/operations/{id}` (03-api.md
section 4.7): order, pages, rights (404 for foreign and unknown IDs), the read log and the contracts."""

from __future__ import annotations

import pytest

from agent_hub.operations import read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.orgs.support import new_id


def test_list_newest_first_with_pages(ops: Ops) -> None:
    task, session = ops.session()
    created = []
    for _ in range(3):
        ops.hub.clock.advance(1)
        created.append(ops.decide(session)[0])
    _other_task, other = ops.session()
    ops.decide(other)
    reader = ops.scene.reader.browser
    first = reader.get(f"/v1/tasks/{task}/operations", params={"limit": "2"})
    assert first.status_code == 200, first.text
    body = first.json()
    assert [row["operation_id"] for row in body["operations"]] == created[::-1][:2]
    assert body["next_before"] is not None
    assert body["total"] == 3  # of this task alone, the same on every page
    rest = reader.get(f"/v1/tasks/{task}/operations", params={"limit": "2", "before": body["next_before"]}).json()
    assert [row["operation_id"] for row in rest["operations"]] == [created[0]]
    assert (rest["next_before"], rest["total"]) == (None, 3)
    assert len(reader.get(f"/v1/tasks/{task}/operations").json()["operations"]) == 3
    ops.hub.flush_read_log()
    assert ops.desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'read.task.operations'") == [(3,)]


def test_the_total_ends_at_its_cap(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    task, session = ops.session()
    assert ops.scene.reader.browser.get(f"/v1/tasks/{task}/operations").json()["total"] == 0
    for _ in range(3):
        ops.decide(session)
    monkeypatch.setattr(read, "TOTAL_MAX", 2)
    body = ops.scene.reader.browser.get(f"/v1/tasks/{task}/operations").json()
    assert (len(body["operations"]), body["total"]) == (3, 2)


def test_list_refusals(ops: Ops) -> None:
    task, _session = ops.session()
    reader = ops.scene.reader.browser
    assert reader.get(f"/v1/tasks/{new_id()}/operations").json() == {"error": "not_found"}
    assert reader.get("/v1/tasks/not-an-id/operations").json() == {"error": "not_found"}
    assert ops.scene.stranger.browser.get(f"/v1/tasks/{task}/operations").json() == {"error": "not_found"}
    response = reader.get(f"/v1/tasks/{task}/operations", params={"limit": "0"}, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    response = reader.get(f"/v1/tasks/{task}/operations", params={"before": "nope"})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_get_operation_with_transitions(ops: Ops) -> None:
    _task, session = ops.session()
    operation, _answer = ops.decide(session, dedupe="g")
    result = ops.finish(operation)
    response = ops.scene.reader.browser.get(f"/v1/operations/{operation}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["operation"]["operation_id"] == operation
    assert body["operation"]["state"] == "succeeded"
    assert body["operation"]["result_event_id"] == result
    assert body["operation"]["params_event_id"] is not None
    # not routed to a central executor (ADR-538 step P1): the session's device executes it
    assert body["operation"]["executor_id"] is None
    assert [(row["seq"], row["state"], row["by_id"]) for row in body["transitions"]] == [
        (1, "received", ops.device.id),
        (2, "accepted", None),
        (3, "executing", ops.device.id),
        (4, "succeeded", ops.device.id),
    ]
    ops.hub.flush_read_log()
    assert ops.desk.rows("SELECT target_id FROM hub.audit WHERE action = 'read.operation'") != []


def test_the_answers_name_the_contents_that_were_removed(ops: Ops, migrated_db: HubDatabase) -> None:
    """ADR-3022 point 7: a page that finds no parameters or result can say why."""
    task, session = ops.session()
    reader = ops.scene.reader.browser
    for op_type in ("github.comment", "github.get_pull_request"):
        ops.finish(ops.decide(session, op_type, dedupe=op_type)[0])
    body = reader.get(f"/v1/tasks/{task}/operations").json()
    assert [row["expired_contents"] for row in body["operations"]] == [None, None]
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute("ALTER TABLE hub.event DISABLE TRIGGER event_no_change")
        owner.execute("DELETE FROM hub.event WHERE kind IN ('operation.params', 'operation.result')")
        owner.execute("ALTER TABLE hub.event ENABLE TRIGGER event_no_change")
        # what is missing says nothing: another cleanup may have taken it. Only the record of the removal counts
        body = reader.get(f"/v1/tasks/{task}/operations").json()
        assert [row["expired_contents"] for row in body["operations"]] == [None, None]
        owner.execute(
            "INSERT INTO hub.contents_removed (id, org_id, wg_id, parts, at) SELECT id, org_id, wg_id,"
            " ARRAY['params', 'result'], '2026-11-07T12:00:00Z' FROM hub.operation WHERE type <> 'github.comment'"
        )
    body = reader.get(f"/v1/tasks/{task}/operations").json()
    assert {row["type"]: row["expired_contents"] for row in body["operations"]} == {
        "github.comment": None,
        "github.get_pull_request": {"removed_at": "2026-11-07T12:00:00.000Z", "parts": ["params", "result"]},
    }
    for row in body["operations"]:
        one = reader.get(f"/v1/operations/{row['operation_id']}").json()["operation"]
        assert one["expired_contents"] == row["expired_contents"]


def test_a_task_and_a_session_name_how_far_their_records_were_removed(ops: Ops, migrated_db: HubDatabase) -> None:
    """ADR-3022: the chat of a task without any operation says it too; one that lost nothing says nothing."""
    task, session = ops.session()
    reader = ops.scene.reader.browser
    paths = (f"/v1/tasks/{task}", f"/v1/sessions/{session}")
    assert [reader.get(path).json()["contents_expired_before"] for path in paths] == [None, None]
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute(
            "INSERT INTO hub.contents_removed (id, org_id, wg_id, parts, at)"
            " SELECT id, org_id, wg_id, ARRAY['tool'], '2026-11-07T12:00:00Z' FROM hub.task WHERE id = %s",
            (task,),
        )
    assert [reader.get(path).json()["contents_expired_before"] for path in paths] == ["2026-11-07T12:00:00.000Z", None]


def test_get_operation_refusals(ops: Ops) -> None:
    _task, session = ops.session()
    operation, _answer = ops.decide(session)
    assert ops.scene.reader.browser.get(f"/v1/operations/{new_id()}").json() == {"error": "not_found"}
    assert ops.scene.reader.browser.get("/v1/operations/x").json() == {"error": "not_found"}
    assert ops.scene.stranger.browser.get(f"/v1/operations/{operation}").json() == {"error": "not_found"}
