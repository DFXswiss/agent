"""U-HUB-tasks (KONZEPT E-65, ADR-641 sections 1 and 2): the model of a task. `POST /v1/tasks` takes `model_id` (also
for a captured task and for a start without a first prompt), `PUT /v1/tasks/{task}/model` chooses or clears it, the
task row and the `task` frame carry it, and the device state names it as the required model of every session of the
task (`model_id_pref` with `model_required`), the owner's default otherwise."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.sessions.test_device_state import org_desk, state
from tests.platform.hub.tasks.support import Desk, audit_rows, frames

OPUS_48 = "claude-opus-4-8"
FABLE = "claude-fable-5-2"
NO_CONTRACT = {"extensions": {"contract": False}}


def _announce(desk: Desk, *devices: Actor) -> None:
    """The devices announce `task.model` (ADR-641 section 1); without arguments both devices of the desk."""
    for device in devices or (desk.scene.device, desk.scene.other_device):
        desk.execute("UPDATE hub.device SET features = '{task.model}' WHERE id = %s", device.id)


def _create(desk: Desk, actor: Actor, model: object, task: str | None = None, **more: Any) -> tuple[Any, Any]:
    task_id = task or new_id()
    body = {"task_id": task_id, "wg_id": desk.wg, "events": desk.task_events(actor, task_id), "model_id": model, **more}
    return actor.browser.post("/v1/tasks", json=body, **NO_CONTRACT), body


def _put(actor: Actor, task: str, model: object, **options: Any) -> Any:
    return actor.browser.put(f"/v1/tasks/{task}/model", json={"model_id": model}, **options)


def test_a_task_is_created_with_its_model_and_a_repeat_must_name_the_same(desk: Desk) -> None:
    writer = desk.scene.writer
    _announce(desk)
    response, body = _create(desk, writer, OPUS_48)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["model_id"] == OPUS_48
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", body["task_id"]) == [(OPUS_48,)]
    assert writer.browser.get(f"/v1/tasks/{body['task_id']}").json()["task"]["model_id"] == OPUS_48
    assert writer.browser.post("/v1/tasks", json=body).json()["replayed"] is True
    without = {key: value for key, value in body.items() if key != "model_id"}
    for changed in ({**body, "model_id": FABLE}, without):
        conflict = writer.browser.post("/v1/tasks", json=changed)
        assert (conflict.status_code, conflict.json()) == (409, {"error": "id_conflict"})
    assert desk.create(writer).json()["task"]["model_id"] is None  # without a choice: the owner's default


@pytest.mark.parametrize(
    ("model", "status", "error"),
    [
        ("claude-unknown-9", 400, "params_invalid"),  # the form of a model ID, unknown to the catalog
        ("claude-mythos-5-2", 400, "params_invalid"),  # withheld by the provider: never allowed
        (None, 400, "request_invalid"),  # null is no model ID
        ("-opus", 400, "request_invalid"),  # not the form of a model ID
    ],
)
def test_a_model_the_platform_cannot_run_is_refused_at_creation(
    desk: Desk, model: object, status: int, error: str
) -> None:
    _announce(desk)
    response, _body = _create(desk, desk.scene.writer, model)
    assert response.status_code == status
    assert response.json()["error"] == error
    if error == "params_invalid" or model is None:
        assert response.json()["detail"] == {"pointers": ["/model_id"]}
    assert desk.rows("SELECT count(*) FROM hub.task") == [(0,)]


def test_a_captured_task_and_a_start_without_a_prompt_keep_their_model(desk: Desk) -> None:
    writer = desk.scene.writer
    _announce(desk)
    for start in (False, True):
        task_id = new_id()
        meta = desk.task_events(writer, task_id)[:1]
        body: dict[str, Any] = {"task_id": task_id, "wg_id": desk.wg, "events": meta, "model_id": FABLE}
        if start:
            body["start"] = True
        response = writer.browser.post("/v1/tasks", json=body)
        assert response.status_code == 200, response.text
        assert (response.json()["task"]["model_id"], response.json()["session"] is not None) == (FABLE, start)


def test_a_writer_chooses_changes_and_clears_the_model(world: World, fleet: Fleet, published: MemoryPublisher) -> None:
    desk = org_desk(world)
    writer, device = desk.scene.writer, desk.scene.device
    desk.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at)"
        " VALUES (%s, 'subscription', 'claude-sonnet-5-5', 'de', now())",
        writer.id,
    )
    _announce(desk)
    task, session = desk.started()
    [entry] = state(fleet, device)["sessions"]
    assert (entry["model_access_pref"], entry["model_id_pref"]) == ("subscription", "claude-sonnet-5-5")
    assert "model_required" not in entry  # the owner's default is a preference
    published.clear()
    response = _put(writer, task, OPUS_48)
    assert (response.status_code, response.json()) == (200, {})
    assert [(kind, str(actor), target, detail) for kind, actor, target, detail in audit_rows(desk, "task.model")] == [
        ("user", writer.id, task, {"model_id": OPUS_48})
    ]
    assert [frame["model_id"] for frame in frames(published, "task")] == [OPUS_48]
    reconciles = [str(item.audience.id) for item in published.items() if item.frame == "reconcile"]
    assert reconciles == [device.id]
    [entry] = state(fleet, device)["sessions"]
    assert (entry["session_id"], entry["model_id_pref"], entry["model_required"]) == (session, OPUS_48, True)
    published.clear()
    assert _put(writer, task, OPUS_48).status_code == 200  # unchanged: nothing written, nothing sent
    assert len(audit_rows(desk, "task.model")) == 1
    assert list(published.items()) == []
    assert _put(writer, task, None).status_code == 200
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", task) == [(None,)]
    assert audit_rows(desk, "task.model")[-1][3] == {"model_id": None}
    [entry] = state(fleet, device)["sessions"]
    assert (entry["model_id_pref"], "model_required" in entry) == ("claude-sonnet-5-5", False)


def test_a_child_session_runs_on_the_task_model(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    _announce(desk)
    response, body = _create(desk, desk.scene.writer, FABLE)
    assert response.status_code == 200, response.text
    task, main = body["task_id"], response.json()["session"]["session_id"]
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'requested', now()"
        " FROM hub.session WHERE id = %s",
        child,
        main,
    )
    found = {item["session_id"]: item for item in state(fleet, desk.scene.device)["sessions"]}
    assert {sid: (found[sid]["model_id_pref"], found[sid]["model_required"]) for sid in (main, child)} == {
        main: (FABLE, True),
        child: (FABLE, True),
    }
    assert found[child]["task_id"] == task


def test_an_older_device_holds_a_chosen_model_back(desk: Desk) -> None:
    """The feature gate `task.model`: while an active device of the org has not announced it, a model is refused with
    `409 peer_outdated` naming it - at creation and as a change -; clearing always passes."""
    writer, other = desk.scene.writer, desk.scene.other_device
    _announce(desk, desk.scene.device)
    outdated = (409, {"error": "peer_outdated", "detail": {"devices": [other.id]}})
    response, _body = _create(desk, writer, OPUS_48)
    assert (response.status_code, response.json()) == outdated
    assert desk.rows("SELECT count(*) FROM hub.task") == [(0,)]
    task, _session = desk.started()
    response = _put(writer, task, OPUS_48)
    assert (response.status_code, response.json()) == outdated
    assert _put(writer, task, None).status_code == 200
    _announce(desk)
    assert _put(writer, task, OPUS_48).status_code == 200


@pytest.mark.parametrize("case", ["reader", "other_writer", "unknown", "bad_id", "bad_model", "withheld"])
def test_refused_model_writes(desk: Desk, case: str) -> None:
    writer, reader = desk.scene.writer, desk.scene.reader
    _announce(desk)
    task, _session = desk.started()
    caller, path, model = {
        "reader": (reader, task, OPUS_48),
        "other_writer": (desk.scene.admin, task, OPUS_48),  # may write the task, but it runs on its owner's accesses
        "unknown": (writer, new_id(), OPUS_48),
        "bad_id": (writer, "not-a-uuid", OPUS_48),
        "bad_model": (writer, task, "claude-unknown-9"),
        "withheld": (writer, task, "claude-opus-4-1-20250805"),
    }[case]
    response = _put(caller, path, model, **NO_CONTRACT)
    expected = {
        "reader": (403, {"error": "forbidden"}),
        "other_writer": (403, {"error": "forbidden"}),
        "unknown": (404, {"error": "not_found"}),
        "bad_id": (404, {"error": "not_found"}),
        "bad_model": (400, {"error": "params_invalid", "detail": {"pointers": ["/model_id"]}}),
        "withheld": (400, {"error": "params_invalid", "detail": {"pointers": ["/model_id"]}}),
    }[case]
    assert (response.status_code, response.json()) == expected
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", task) == [(None,)]
    assert audit_rows(desk, "task.model") == []


def test_a_malformed_body_is_refused(desk: Desk) -> None:
    task, _session = desk.started()
    for body in ({}, {"model_id": 4}, {"model_id": "-x"}, {"model_id": None, "more": 1}):
        response = desk.scene.writer.browser.put(f"/v1/tasks/{task}/model", json=body, **NO_CONTRACT)
        assert response.status_code == 400, body
        assert response.json()["error"] == "request_invalid"


def test_a_codex_task_takes_no_model_and_may_still_clear_one(desk: Desk) -> None:
    """ADR-431: a Codex task runs the OpenAI model of the catalog; `PUT /v1/tasks/{task}/model` refuses a model for it
    at `/model_id` and stores nothing, clearing stays allowed."""
    _announce(desk)
    task, session = desk.started()
    desk.execute("UPDATE hub.session SET agent_kind = 'codex-app-server' WHERE id = %s", session)
    response = _put(desk.scene.writer, task, OPUS_48)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/model_id"]}},
    )
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", task) == [(None,)]
    assert _put(desk.scene.writer, task, None).status_code == 200
