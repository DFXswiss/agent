"""U-HUB-device-pause: a platform operator closes a device for new sessions and opens it again
(`PUT /v1/platform/devices/{device}/pause`, 03-api.md sections 4.6.2 and 4.11, ADR-075 addendum 11).

Only the platform role `operator` may (not `inviter`, not an org admin); both directions are idempotent and audited
once; the platform overview shows the pause; the scheduler counts a closed device exactly as an offline one for every
new placement (a new task, a chosen device, every device closed, the move after a device failure) while what runs
there goes on; a new choice of a closed device is refused, a stored one waits; opening it re-runs the scheduler."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.failover import sweep
from agent_hub.scheduler import load
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.scheduler.core import NoPlacement, Placement
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin, grant, read
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import audit_rows

REASON = "Hardware maintenance until Friday"


def put(user: Actor, device: str, body: dict[str, Any], *, checked: bool = True) -> Any:
    options: dict[str, Any] = {} if checked else {"extensions": {"contract": False}}
    return user.browser.put(f"/v1/platform/devices/{device}/pause", json=body, **options)


def close(user: Actor, device: str, reason: str = REASON) -> dict[str, Any]:
    response = put(user, device, {"paused": True, "reason": reason})
    assert response.status_code == 200, response.text
    return dict(response.json())


def open_again(user: Actor, device: str) -> dict[str, Any]:
    response = put(user, device, {"paused": False})
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_only_platform_operators_close_a_device(watch: Watch) -> None:
    device = watch.desk.scene.device.id
    body = {"paused": True, "reason": REASON}
    assert watch.hub.anon.put(f"/v1/platform/devices/{device}/pause", json=body).status_code == 401
    for user in (watch.admin, admin(watch, "inviter")):  # an org admin, a platform admin who only invites
        response = put(user, device, body)
        assert (response.status_code, response.json()["error"]) == (403, "forbidden")
    operator = admin(watch, "operator")
    assert close(operator, device)["changed"] is True
    watch.fleet.platform.post({"type": "role_revoke", "subject": operator.id, "role": "operator"})
    assert put(operator, device, {"paused": False}).status_code == 403
    assert watch.desk.rows("SELECT placement_paused_by FROM hub.device WHERE id = %s", device) == [(UUID(operator.id),)]


def test_close_and_open_are_idempotent_audited_and_shown(watch: Watch) -> None:
    operator = admin(watch)
    device = watch.desk.scene.device.id
    first = close(operator, device)
    pause = first["pause"]
    assert first == {
        "device_id": device,
        "changed": True,
        "pause": {"at": pause["at"], "by": operator.id, "reason": REASON},
    }
    # closed already: the first time, operator and reason stay, nothing is written
    second = close(admin(watch), device, "another reason")
    assert second == {"device_id": device, "changed": False, "pause": pause}
    shown = {item["device_id"]: item for item in read(operator)["devices"]}
    assert shown[device]["pause"] == pause
    assert shown[watch.desk.scene.other_device.id]["pause"] is None
    assert shown[device]["online"] is True  # the presence stays the presence
    assert audit_rows(watch.desk, "device.pause") == [("user", UUID(operator.id), device, {})]
    assert open_again(operator, device) == {"device_id": device, "changed": True, "pause": None}
    assert open_again(operator, device) == {"device_id": device, "changed": False, "pause": None}
    assert audit_rows(watch.desk, "device.resume") == [("user", UUID(operator.id), device, {"since": pause["at"]})]
    assert len(audit_rows(watch.desk, "device.pause")) == 1
    assert watch.desk.rows(
        "SELECT placement_paused_at, placement_paused_by, placement_pause_reason FROM hub.device WHERE id = %s", device
    ) == [(None, None, None)]
    assert {item["device_id"]: item for item in read(operator)["devices"]}[device]["pause"] is None


@pytest.mark.parametrize(
    ("body", "status", "pointer"),
    [
        ({"paused": True}, 400, "/reason"),
        ({"paused": False, "reason": REASON}, 400, "/reason"),
        ({"paused": True, "reason": "x" * 201}, 400, "/reason"),
        ({"paused": True, "reason": "two\nlines"}, 400, "/reason"),
        ({"paused": True, "reason": "   "}, 400, "/reason"),
        ({"paused": "yes", "reason": REASON}, 400, "/paused"),
    ],
)
def test_a_reason_belongs_to_a_close(watch: Watch, body: dict[str, Any], status: int, pointer: str) -> None:
    response = put(admin(watch), watch.desk.scene.device.id, body, checked=False)
    assert (response.status_code, response.json()["error"]) == (status, "request_invalid")
    assert response.json()["detail"]["pointers"] == [pointer]


def test_a_reason_of_200_characters_in_any_script_is_kept(watch: Watch) -> None:
    reason = "Wartung über Nacht " + "ä" * 181
    assert close(admin(watch), watch.desk.scene.device.id, reason)["pause"]["reason"] == reason


def test_the_database_stores_a_pause_whole_or_not_at_all(watch: Watch) -> None:
    """Migration `0091_device_placement_pause`: time, operator and reason are set together or all three are NULL."""
    desk = watch.desk
    device = desk.scene.device.id
    at = desk.hub.clock()
    by = UUID(admin(watch).id)
    update = (
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_by = %s, placement_pause_reason = %s"
        " WHERE id = %s"
    )
    partial: tuple[tuple[Any, Any, Any], ...] = (
        (at, by, None),
        (at, None, REASON),
        (None, by, REASON),
        (None, None, REASON),
        (at, None, None),
        (None, by, None),
        (at, by, ""),
        (at, by, "x" * 201),
    )
    for stored in partial:
        with pytest.raises(psycopg.errors.CheckViolation):
            desk.execute(update, *stored, device)
    stored_now = "SELECT placement_paused_by, placement_pause_reason FROM hub.device WHERE id = %s"
    desk.execute(update, at, by, "x" * 200, device)
    assert desk.rows(stored_now, device) == [(by, "x" * 200)]
    desk.execute(update, None, None, None, device)
    assert desk.rows(stored_now, device) == [(None, None)]


def test_the_database_names_an_operator_or_a_release_request(watch: Watch) -> None:
    """Migration `20261224111851_device_release_pause`: a closed device names exactly one of the two."""
    desk = watch.desk
    device = desk.scene.device.id
    at = desk.hub.clock()
    by = UUID(admin(watch).id)
    request = "ab" * 32
    update = (
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_by = %s, placement_paused_release = %s,"
        " placement_pause_reason = %s WHERE id = %s"
    )
    refused: tuple[tuple[Any, Any, Any, Any], ...] = (
        (at, by, request, REASON),
        (None, None, request, None),
        (at, None, request, None),
        (at, None, request[1:], REASON),
        (at, None, request.upper(), REASON),
    )
    for stored in refused:
        with pytest.raises(psycopg.errors.CheckViolation):
            desk.execute(update, *stored, device)
    desk.execute(update, at, None, request, REASON, device)
    assert desk.rows("SELECT placement_paused_release FROM hub.device WHERE id = %s", device) == [(request,)]
    for commit in ("0a" * 19, "0A" * 20):
        with pytest.raises(psycopg.errors.CheckViolation):
            desk.execute("UPDATE hub.device SET runner_commit = %s WHERE id = %s", commit, device)


def test_an_unknown_or_removed_device_is_not_found(watch: Watch) -> None:
    operator = admin(watch)
    removed = watch.world.device().id
    watch.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", removed)
    for device in (new_id(), removed, "not-a-uuid"):
        response = put(operator, device, {"paused": True, "reason": REASON}, checked=False)
        assert (response.status_code, response.json()["error"]) == (404, "not_found")


def test_a_closed_device_counts_as_offline_for_every_new_placement(watch: Watch) -> None:
    operator = admin(watch)
    desk = watch.desk
    device, other = desk.scene.device, desk.scene.other_device
    close(operator, device.id)
    with desk.hub.pool.connection() as connection:
        found = {item.device_id: item.online for item in load.candidates(connection, desk.wg, desk.hub.clock(), 30)}
        assert found == {device.id: False, other.id: True}
        decided = load.decide(connection, desk.wg, desk.hub.clock(), 30)
        assert isinstance(decided, Placement)
        assert decided.device_id == other.id
        # a chosen device that is closed: as a chosen device that is offline, left for another (rule E-78)
        pin = load.Pin(device.id)
        moved = load.decide(connection, desk.wg, desk.hub.clock(), 30, pin=pin)
        assert isinstance(moved, Placement)
        assert moved.device_id == other.id
        assert f"preferred={device.id}:offline" in moved.detail
    close(operator, other.id)
    with desk.hub.pool.connection() as connection:
        # every device closed: as every device offline
        assert load.decide(connection, desk.wg, desk.hub.clock(), 30) == NoPlacement("device_offline")
    response = desk.create(desk.scene.writer)
    assert (response.json()["task"]["state"], response.json()["task"]["state_reason"]) == (
        "scheduling",
        "device_offline",
    )


def test_what_runs_on_a_closed_device_goes_on(watch: Watch) -> None:
    desk = watch.desk
    desk.offline(desk.scene.other_device)
    task, session = desk.started()
    before = desk.session(session)
    assert before["device_id"] == desk.scene.device.id
    transitions = desk.rows("SELECT count(*) FROM hub.task_transition WHERE task_id = %s", task)
    close(admin(watch), desk.scene.device.id)
    after = desk.session(session)
    assert (after["device_id"], after["state"]) == (before["device_id"], before["state"])
    assert desk.rows("SELECT count(*) FROM hub.task_transition WHERE task_id = %s", task) == transitions


def test_a_closed_device_is_no_target_of_a_move(watch: Watch) -> None:
    """ADR-087 section 3.1: the move off a failed device takes the scheduler's candidates."""
    desk = watch.desk
    device, other = desk.scene.device, desk.scene.other_device
    desk.offline(other)
    task, _session = desk.started()
    desk.online(other)
    operator = admin(watch)
    close(operator, other.id)
    # as a failed platform device: its tasks may move to any candidate (an org device's only within its org)
    failed = sweep.Failed(device.id, "platform", None, desk.hub.clock())
    with desk.hub.pool.connection() as connection, connection.transaction():
        row = sweep._task(connection, UUID(task))
        assert row is not None
        assert sweep.target(connection, row, failed, desk.hub.clock(), 30) is None
    open_again(operator, other.id)
    with desk.hub.pool.connection() as connection, connection.transaction():
        row = sweep._task(connection, UUID(task))
        assert row is not None
        placed = sweep.target(connection, row, failed, desk.hub.clock(), 30)
    assert placed is not None
    assert placed.device_id == other.id


def test_a_closed_device_cannot_be_chosen_and_a_stored_choice_goes_elsewhere(watch: Watch) -> None:
    """An operator cannot choose a closed device (`409 placement_invalid`); a task chosen onto a device that is closed
    afterwards starts on another device (rule E-78 point 6) and keeps its choice."""
    desk = watch.desk
    operator = desk.scene.writer
    grant(watch, operator, "operator")
    other = desk.scene.other_device.id
    writer = operator.browser
    task, _session = desk.started()
    assert writer.put(f"/v1/tasks/{task}/placement", json={"device_id": other, "vm_id": None}).status_code == 200
    close(operator, other)
    again = writer.put(
        f"/v1/tasks/{task}/placement", json={"device_id": other, "vm_id": None}, extensions={"contract": False}
    )
    assert (again.status_code, again.json()) == (
        409,
        {"error": "placement_invalid", "detail": {"pointers": ["/device_id"]}},
    )
    chosen = desk.scene.device.id

    def create(device: str) -> dict[str, Any]:
        task_id = new_id()
        body = {"task_id": task_id, "wg_id": desk.wg, "events": desk.task_events(operator, task_id)}
        response = writer.post("/v1/tasks", json={**body, "placement": {"device_id": device}})
        assert response.status_code == 200, response.text
        return dict(response.json())

    assert create(chosen)["session"]["device_id"] == chosen
    close(operator, chosen)
    open_again(operator, other)
    # the chosen device is closed after the choice of an earlier task: that task's next session goes elsewhere
    assert create(other)["session"]["device_id"] == other
    close(operator, other)
    open_again(operator, chosen)
    with desk.hub.pool.connection() as connection:
        decided = load.decide(connection, desk.wg, desk.hub.clock(), 30, pin=load.Pin(other))
    assert isinstance(decided, Placement)
    assert decided.device_id == chosen
    # a closed device named by a new task is refused as well
    task_id = new_id()
    body = {"task_id": task_id, "wg_id": desk.wg, "events": desk.task_events(operator, task_id)}
    refused = writer.post("/v1/tasks", json={**body, "placement": {"device_id": other}}, extensions={"contract": False})
    assert (refused.status_code, refused.json()["detail"]["pointers"]) == (409, ["/placement/device_id"])


def test_opening_a_device_places_the_waiting_sessions(watch: Watch) -> None:
    desk = watch.desk
    operator = admin(watch)
    close(operator, desk.scene.device.id)
    close(operator, desk.scene.other_device.id)
    task, session = desk.started()
    assert desk.task(task)["state_reason"] == "device_offline"
    scheduler_signals.bind(desk.hub.app.state.hub)
    open_again(operator, desk.scene.device.id)
    scheduler_signals.wait()
    assert desk.session(session)["device_id"] == desk.scene.device.id
    assert desk.task(task)["state"] == "starting"
