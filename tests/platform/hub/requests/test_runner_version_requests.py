"""U-HUB-requests (KONZEPT E-88, ADR-1299): no new device request goes to a device whose runner is below the minimum
runner version - `GET /v1/me/devices` names no purpose for it, so no client prefers it for a login, and the store
refuses a new request to it `409 peer_outdated` with the device; a step of a chain that runs there already
(`follows`) is running work and is not refused for it."""

from __future__ import annotations

from agent_hub.device import runner_version
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.requests.test_lifecycle import _send
from tests.platform.hub.requests.test_purposes import _presence


def _old(desk: Desk, device: str) -> None:
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.device SET runner_version = NULL WHERE id = %s", (device,))


def test_a_device_below_the_minimum_serves_no_purpose(desk: Desk) -> None:
    scene = desk.scene
    _presence(desk)
    _old(desk, scene.device.id)
    plain = scene.writer.browser.get("/v1/me/devices").json()
    assert {item["device_id"]: item["can"] for item in plain["devices"]} == {
        scene.device.id: [],
        scene.other_device.id: ["github_sign_in"],
    }
    answer = scene.writer.browser.get("/v1/me/devices", params={"purpose": "subscription_login", "wg": scene.wg})
    assert answer.json()["preferred"] is None
    with desk.hub.pool.connection() as connection:
        assert runner_version.device_below(connection, scene.device.id)
        assert not runner_version.device_below(connection, scene.other_device.id)


def test_a_new_request_to_a_device_below_the_minimum_is_refused(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    _send(desk, writer, device)  # a device that meets the minimum takes it
    _old(desk, device.id)
    refused = desk.send(writer, desk.request(writer, device, "github.connect"))
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"] == "peer_outdated"
    assert refused.json()["detail"]["devices"] == [device.id]


def test_a_step_of_a_running_request_to_an_old_device_still_goes_through(desk: Desk) -> None:
    """A `follows` step of a chain that runs on the device already is running work: it is not refused for the version
    (`requests.store._require_device`)."""
    writer, device = desk.scene.writer, desk.scene.device
    root = _send(desk, writer, device)
    _old(desk, device.id)
    step = _send(desk, writer, device, follows=root)
    assert desk.state(step) == "pending"
