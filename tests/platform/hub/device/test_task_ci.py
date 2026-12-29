"""U-HUB-device-api (CI of a task): `GET /v1/device/tasks/{task}/ci`, the task's `ci.check` events newest first for
the runner of a session that reads them with `get_task` and `ci` (`agent_hub.device.ci`; ADR-080 clarification of
2026-12-16). The device pull still never returns them."""

from __future__ import annotations

from typing import Any

from agent_hub.device import ci
from agent_hub.events.store import CI_CHECK
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import World, new_id

NOT_CONTRACT = {"contract": False}


def _checks(scene: Scene, task: str, session: str, run: str, count: int) -> list[str]:
    ids = []
    for _ in range(count):
        event = scene.wg_event(scene.device, CI_CHECK, task=task, session=session, ref=run)
        scene.append(scene.device, event)
        ids.append(str(event["header"]["id"]))
    return ids


def _ids(answer: dict[str, Any]) -> list[str]:
    return [item["event"]["header"]["id"] for item in answer["events"]]


def test_the_task_s_checks_come_newest_first_page_by_page(world: World, fleet: Fleet) -> None:
    scene = org_device_scene(world)
    task, session = scene.start_session()
    other_task, other_session = scene.start_session()
    written = _checks(scene, task, session, new_id(), 3)
    _checks(scene, other_task, other_session, new_id(), 1)  # another task's check is never in the answer
    title = scene.wg_event(scene.writer, "task.meta", task=task)
    assert scene.post(scene.writer, title).status_code == 200  # nor another kind of the task
    client = fleet.client(scene.device)
    answer = client.get(f"/v1/device/tasks/{task}/ci").json()
    assert _ids(answer) == written[::-1]
    assert (answer["more"], answer["next_before"]) == (False, None)
    assert {item["scope_id"] for item in answer["events"]} == {scene.wg}
    first = client.get(f"/v1/device/tasks/{task}/ci", params={"limit": "2"}).json()
    assert _ids(first) == written[:0:-1]
    assert first["more"] is True
    rest = client.get(f"/v1/device/tasks/{task}/ci", params={"before": str(first["next_before"])}).json()
    assert _ids(rest) == written[:1]
    assert rest["more"] is False
    assert ci.KIND == CI_CHECK


def test_a_named_run_is_answered_alone_however_many_newer_events_follow(world: World, fleet: Fleet) -> None:
    scene = org_device_scene(world)
    task, session = scene.start_session()
    other_task, other_session = scene.start_session()
    run = new_id()
    written = _checks(scene, task, session, run, 2)
    _checks(scene, task, session, new_id(), 3)
    foreign = new_id()
    _checks(scene, other_task, other_session, foreign, 1)  # a run of another task: never in this task's answer
    client = fleet.client(scene.device)
    answer = client.get(f"/v1/device/tasks/{task}/ci", params={"ref": run, "limit": "2"}).json()
    assert _ids(answer) == written[::-1]
    assert (answer["more"], answer["next_before"]) == (False, None)
    first = client.get(f"/v1/device/tasks/{task}/ci", params={"ref": run, "limit": "1"}).json()
    rest = client.get(f"/v1/device/tasks/{task}/ci", params={"ref": run, "before": str(first["next_before"])}).json()
    assert (_ids(first), _ids(rest)) == (written[1:], written[:1])
    assert _ids(client.get(f"/v1/device/tasks/{task}/ci", params={"ref": foreign}).json()) == []


def test_a_task_the_device_does_not_read_and_wrong_parameters_are_refused(world: World, fleet: Fleet) -> None:
    scene = org_device_scene(world)
    task, _session = scene.start_session()
    client = fleet.client(scene.device)
    for unknown in (new_id(), "not-an-id"):
        response = client.get(f"/v1/device/tasks/{unknown}/ci", extensions=NOT_CONTRACT)
        assert (response.status_code, response.json()["error"]) == (404, "not_found")
    for params, pointer in (
        ({"limit": "201"}, "/limit"),
        ({"before": "-1"}, "/before"),
        ({"before": "x"}, "/before"),
        ({"ref": "x"}, "/ref"),
    ):
        response = client.get(f"/v1/device/tasks/{task}/ci", params=params, extensions=NOT_CONTRACT)
        assert response.json() == {"error": "request_invalid", "detail": {"pointers": [pointer]}}, params
    assert client.get(f"/v1/device/tasks/{task}/ci").json() == {"events": [], "more": False, "next_before": None}
