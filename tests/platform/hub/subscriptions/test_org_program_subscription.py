"""The organization's subscription of the second agent program (ADR-1882 as amended on 2026-12-21, ADR-1892).

An admin logs it in on a central executor that holds the organization's credential key (`program.login` naming the
organization; KONZEPT E-95: among devices only central executors read the key of an organization's subscriptions); the
executor stores it as the organization's primary `openai_subscription` record under that key
(`PUT /v1/device/credentials/{org}/openai_subscription` answering the request), reads it back, and renews it without a
request as the elected device. Every admin's list carries it, and the rotation of the organization's key seals it again
with the organization's other records. A member that is no admin, a device without the key, a key holder that is no
central executor and a request without an admin get nothing; its change notice and hint go to the central executors
alone (decision 4). The central certificate of the scene's device is
simulated (`_executor`, as `test_relay` does); everything else is the hub's code.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.central import store as central
from agent_hub.credentials import eligibility, notices
from tests.platform.hub.credentials.test_device import LOGIN_BODY, PROGRAM_LOGIN, program_device
from tests.platform.hub.github.support import Studio
from tests.platform.hub.subscriptions.test_org_owned import (
    _first_key,
    _key_epoch,
    _login_devices,
    _online,
    _without_own_access,
)

KIND = "openai_subscription"
Json = dict[str, Any]


def _executor(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    """The scene's device is the one valid central executor (`central.is_executor`, `central.executors`); the other
    device of the scene holds the organization's key as well, but is no central executor."""
    executor = UUID(studio.scene.device.id)
    monkeypatch.setattr(central, "is_executor", lambda _connection, device, _root: UUID(str(device)) == executor)
    monkeypatch.setattr(central, "executors", lambda _connection, _root: [executor])


def _record(studio: Studio, author: Any, *, version: int = 1, record_id: str | None = None, epoch: int = 1) -> Json:
    return studio.desk.record(
        studio.org_actor,
        KIND,
        version=version,
        epoch=epoch,
        author=author,
        key=studio.org_key(epoch),
        body=PROGRAM_LOGIN,
        record_id=record_id,
    )


def _login(studio: Studio, sender: Any) -> str:
    """An admin's `program.login` of the organization's subscription to the scene's device."""
    device = studio.scene.device
    envelope = studio.desk.request(sender, device, "program.login", body={**LOGIN_BODY, "owner": studio.org})
    sent = sender.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert sent.status_code == 200, sent.text
    return str(envelope["header"]["id"])


def _store(studio: Studio, record: Json, expected: int, **extra: Any) -> Any:
    client = studio.desk.client(studio.scene.device)
    body = {"record": record, "expected_version": expected, **extra}
    return client.put(f"/v1/device/credentials/{studio.org}/{KIND}", json=body)


def test_an_admin_logs_the_organizations_subscription_in_and_its_device_stores_it(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    studio = Studio(desk)
    scene = studio.scene
    _executor(studio, monkeypatch)
    _first_key(studio)
    program_device(desk, scene.device)
    request_id = _login(studio, scene.admin)
    record = _record(studio, scene.device)
    written = _store(studio, record, 0, request_id=request_id)
    assert (written.status_code, written.json()) == (200, {"version": 1})
    assert studio.rows(
        "SELECT owner_kind, is_primary FROM hub.credential WHERE owner_id = %s AND kind = %s", studio.org, KIND
    ) == [("org", True)]
    # a device that holds the organization's key reads it; one that does not, gets `404`
    read = desk.client(scene.device).get(f"/v1/device/credentials/{studio.org}/{KIND}")
    assert (read.status_code, read.json()) == (200, {"record": record})
    stranger = desk.client(desk.stranger_device()).get(f"/v1/device/credentials/{studio.org}/{KIND}")
    assert stranger.status_code == 404
    # E-95: a device that holds the organization's key but is no central executor neither reads nor writes it, and
    # gets no login of it
    holder = desk.client(scene.other_device)
    assert holder.get(f"/v1/device/credentials/{studio.org}/{KIND}").status_code == 404
    again = holder.put(
        f"/v1/device/credentials/{studio.org}/{KIND}",
        json={
            "record": _record(studio, scene.other_device, version=2, record_id=record["header"]["id"]),
            "expected_version": 1,
            "request_id": request_id,
        },
    )
    assert again.status_code == 403
    envelope = desk.request(scene.admin, scene.other_device, "program.login", body={**LOGIN_BODY, "owner": studio.org})
    refused = scene.admin.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert (refused.status_code, refused.json()["error"]) == (403, "device_not_assigned")
    # and a device without the organization's key gets none either
    outsider = desk.stranger_device()
    envelope = desk.request(scene.admin, outsider, "program.login", body={**LOGIN_BODY, "owner": studio.org})
    refused = scene.admin.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert (refused.status_code, refused.json()["error"]) == (403, "device_not_assigned")
    # every admin's list carries it, the sealed record itself
    listed = scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()
    assert listed["program_records"] == [{"kind": KIND, "record": record}]
    # the same request never writes another kind of the organization, and nobody writes it without a request
    key = studio.desk.record(
        studio.org_actor, "openai_api_key", epoch=1, author=scene.device, key=studio.org_key(1), body={"key": "k"}
    )
    other = desk.client(scene.device).put(
        f"/v1/device/credentials/{studio.org}/openai_api_key",
        json={"record": key, "expected_version": 0, "request_id": request_id},
    )
    assert other.status_code == 403


def test_the_login_of_the_organizations_subscription_gets_the_devices_of_its_key(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`agent-platform program login --org` asks `GET /v1/me/devices?purpose=program_login&org=` (`devicereq.
    org_serving_device`): an active admin - one admitted without consent and one without own access to the
    organization's workgroups - gets the central executors among the devices that hold the organization's key
    (`purposes.ORG_KEY_PURPOSES`, `eligibility.org_key_holders`, KONZEPT E-95: never another key holder) with the device
    that runs the program's login preferred, and its `program.login` to that device is admitted; the admitted admin's
    own `CK` names no device of the organization."""
    studio = Studio(desk)
    scene, device = studio.scene, studio.scene.device
    _executor(studio, monkeypatch)
    admitted = studio.promote(scene.writer)
    _first_key(studio, admitted)
    studio.execute(  # admitted, never accepted (ADR-060): the projection of an `admit` entry
        "UPDATE hub.org_member SET consented = false WHERE org_id = %s AND principal_id = %s", studio.org, admitted.id
    )
    program_device(desk, device)
    _online(studio, device)
    _without_own_access(studio, scene.admin)
    with studio.hub.pool.connection() as connection:
        assert UUID(studio.org) not in {item.org_id for item in eligibility.eligible_devices(connection, admitted.id)}
    for admin in (admitted, scene.admin):
        found = _login_devices(admin, studio.org, "program_login")
        assert found["preferred"] == device.id
        assert {row["device_id"] for row in found["devices"]} == {device.id}  # not the other key holder
        assert {row["org_id"] for row in found["devices"]} == {studio.org}
        [row] = [row for row in found["devices"] if row["device_id"] == device.id]
        assert "program_login" in row["can"]
        assert _login(studio, admin)
    plain = admitted.browser.get("/v1/me/devices").json()["devices"]
    assert [row for row in plain if row["org_id"] == studio.org] == []
    # a former admin gets nothing for the organization
    studio.execute(
        "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", studio.org, admitted.id
    )
    assert _login_devices(admitted, studio.org, "program_login") == {"devices": [], "preferred": None}


def test_a_member_that_is_no_admin_cannot_log_the_organizations_subscription_in(desk: Any) -> None:
    studio = Studio(desk)
    scene = studio.scene
    _first_key(studio)
    program_device(desk, scene.device)
    envelope = desk.request(scene.writer, scene.device, "program.login", body={**LOGIN_BODY, "owner": studio.org})
    refused = scene.writer.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert refused.status_code in (403, 404), refused.text
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE owner_id = %s", studio.org) == [(0,)]


def test_the_elected_device_renews_the_organizations_subscription_without_a_request(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    studio = Studio(desk)
    scene = studio.scene
    _executor(studio, monkeypatch)
    _first_key(studio)
    program_device(desk, scene.device)
    first = _record(studio, scene.device)
    assert _store(studio, first, 0, request_id=_login(studio, scene.admin)).status_code == 200
    record_id = first["header"]["id"]
    _online(studio, scene.device)
    renewed = _record(studio, scene.device, version=2, record_id=record_id)
    answer = _store(studio, renewed, 1, renewal=True)
    assert (answer.status_code, answer.json()) == (200, {"version": 2})


def test_the_rotation_of_the_organizations_key_takes_its_subscription_of_the_second_program(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`rotate_org` is all or nothing over every record of the organization: the record must come with the next
    version under the new epoch, and a rotation without it is `409 version_conflict`."""
    studio = Studio(desk)
    scene = studio.scene
    _executor(studio, monkeypatch)
    _first_key(studio)
    program_device(desk, scene.device)
    first = _record(studio, scene.device)
    assert _store(studio, first, 0, request_id=_login(studio, scene.admin)).status_code == 200
    readers = [scene.device, scene.other_device, scene.admin]
    without = _key_epoch(studio, 2, readers)
    assert (without.status_code, without.json()["error"]) == (409, "version_conflict")
    resealed = studio.desk.record(
        studio.org_actor,
        KIND,
        record_id=first["header"]["id"],
        version=2,
        epoch=2,
        author=scene.admin,
        key=studio.org_key(2),
        body=PROGRAM_LOGIN,
    )
    rotated = _key_epoch(studio, 2, readers, [resealed])
    assert rotated.status_code == 200, rotated.text
    assert studio.rows("SELECT version, epoch FROM hub.credential WHERE owner_id = %s", studio.org) == [(2, 2)]


def _hints(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """The `credentials` hints the hub sends, as (device, owner)."""
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        notices, "hint", lambda device, _kind, payload: sent.append((str(device), str(payload["owner_id"])))
    )
    return sent


def _noticed(studio: Studio, device: Any) -> list[tuple[str]]:
    return studio.rows(
        "SELECT kind FROM hub.credential_notice WHERE device_id = %s AND owner_id = %s ORDER BY kind",
        device.id,
        studio.org,
    )


def _changed(studio: Studio, device: Any) -> list[str]:
    return list(studio.desk.client(device).get("/v1/device/state").json()["credentials_changed"])


def test_a_key_holder_that_is_no_central_executor_gets_no_notice_of_the_organizations_subscription(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882 amendment, decision 4: only a central executor reads the record, so only it gets its change notice and
    hint - at the login, the renewal and the rotation of the organization's key. Another holder of the organization's
    key would keep a notice it can never clear and repeat its refresh at every reconcile."""
    studio = Studio(desk)
    scene = studio.scene
    _executor(studio, monkeypatch)
    _first_key(studio)
    program_device(desk, scene.device)
    sent = _hints(monkeypatch)
    first = _record(studio, scene.device)
    assert _store(studio, first, 0, request_id=_login(studio, scene.admin)).status_code == 200
    _online(studio, scene.device)
    renewed = _record(studio, scene.device, version=2, record_id=first["header"]["id"])
    assert _store(studio, renewed, 1, renewal=True).status_code == 200
    # the writing executor itself is never noticed, and the other key holder neither
    assert (_noticed(studio, scene.other_device), _noticed(studio, scene.device), sent) == ([], [], [])
    resealed = studio.desk.record(
        studio.org_actor,
        KIND,
        record_id=first["header"]["id"],
        version=3,
        epoch=2,
        author=scene.admin,
        key=studio.org_key(2),
        body=PROGRAM_LOGIN,
    )
    rotated = _key_epoch(studio, 2, [scene.device, scene.other_device, scene.admin], [resealed])
    assert rotated.status_code == 200, rotated.text
    # the rotation notices the central executor alone
    assert _noticed(studio, scene.other_device) == []
    assert _noticed(studio, scene.device) == [(KIND,)]
    assert sent == [(scene.device.id, studio.org)]
    assert studio.org not in _changed(studio, scene.other_device)
    assert studio.org in _changed(studio, scene.device)


def test_another_central_executor_gets_the_notice_of_the_organizations_subscription(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second valid central executor that holds the organization's key is noticed of the login like before."""
    studio = Studio(desk)
    scene = studio.scene
    _executor(studio, monkeypatch)
    executors = [UUID(scene.device.id), UUID(scene.other_device.id)]
    monkeypatch.setattr(central, "executors", lambda _connection, _root: executors)
    _first_key(studio)
    program_device(desk, scene.device)
    sent = _hints(monkeypatch)
    assert _store(studio, _record(studio, scene.device), 0, request_id=_login(studio, scene.admin)).status_code == 200
    assert _noticed(studio, scene.other_device) == [(KIND,)]
    assert _noticed(studio, scene.device) == []
    assert sent == [(scene.other_device.id, studio.org)]
    assert studio.org in _changed(studio, scene.other_device)
