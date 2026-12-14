"""U-HUB-requests (R-9.1, R-5.3, R-5.1): `GET /v1/me/devices` (03-api.md section 4.1) and zero knowledge of the
credential and request flows (04-crypto.md section 7): a canary inside every plaintext never reaches hub storage."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest

from agent_hub.credentials.routes import RENEWABLE
from tests.platform.hub.central.test_renewals import WINDOW, online, polls
from tests.platform.hub.credentials.test_device import program_device
from tests.platform.hub.credentials.support import CANARY, Desk, database_dump


def test_my_devices_lists_eligible_devices_with_presence(desk: Desk) -> None:
    scene = desk.scene
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
            " VALUES (%s, 'test', %s, %s), (%s, 'test', %s, %s)",
            (
                scene.device.id,
                now,
                now - timedelta(seconds=5),
                scene.other_device.id,
                now - timedelta(minutes=5),
                now - timedelta(minutes=2),
            ),
        )
        # the GitHub ways the device announced on its live channel (KOR-65)
        connection.execute(
            "UPDATE hub.device SET features = %s WHERE id = %s",
            (["log.admit", "github.ways", "github.device_flow"], scene.device.id),
        )
        connection.execute("UPDATE hub.device SET features = '{}' WHERE id = %s", (scene.other_device.id,))
    body = scene.writer.browser.get("/v1/me/devices").json()
    by_id = {item["device_id"]: item for item in body["devices"]}
    assert sorted(by_id) == sorted([scene.device.id, scene.other_device.id])
    assert by_id[scene.device.id] == {
        "device_id": scene.device.id,
        "kind": "org",
        "org_id": scene.org,
        "wg_ids": [scene.wg],
        "online": True,
        "last_seen_at": "2026-11-21T11:59:55.123Z",
        "features": ["github.device_flow", "github.ways", "log.admit"],
        "can": ["github_sign_in"],
    }
    assert by_id[scene.other_device.id]["features"] == []
    assert by_id[scene.other_device.id]["online"] is False
    assert by_id[scene.other_device.id]["last_seen_at"] == "2026-11-21T11:58:00.123Z"
    assert [item["device_id"] for item in body["devices"]] == sorted(by_id, reverse=True)
    assert scene.stranger.browser.get("/v1/me/devices").json() == {"devices": []}


def test_a_device_without_presence_is_offline(desk: Desk) -> None:
    body = desk.scene.reader.browser.get("/v1/me/devices").json()
    assert {(item["online"], item["last_seen_at"]) for item in body["devices"]} == {(False, None)}


Program = tuple[str, str, dict[str, str], str]
"""The login request kind, the subscription record kind, its body of canaries and the API key record kind."""
PROGRAMS = [
    pytest.param(
        ("claude.login", "claude_subscription", {"token": CANARY, "kind": "setup_token"}, "anthropic_api_key"),
        id="first-program",
    ),
    pytest.param(
        (
            "program.login",
            "openai_subscription",
            {
                "token": CANARY,
                "refresh_token": CANARY,
                "account_id": "acc-1",
                "expires_at": "2026-12-31T12:00:00.000Z",
                "kind": "oauth_login",
            },
            "openai_api_key",
        ),
        id="second-program",
    ),
]
"""Each agent program's subscription login (its device request, the record kind and a body of canaries) and its API
key: the owner decision of 2026-12-14 gives the second program's credentials every protection of the first's."""


def _leaks(texts: list[str]) -> list[str]:
    return [text for text in texts if CANARY in text or CANARY.encode().hex() in text]


@pytest.mark.parametrize("program", PROGRAMS)
def test_canaries_never_reach_hub_storage(desk: Desk, caplog: pytest.LogCaptureFixture, program: Program) -> None:
    """The plaintext of a subscription login and of an API key - stored by the browser, written by a device while it
    answers the login request, and (the second program) renewed by the measuring device - reaches no table (audit,
    events, operations, requests, notices, history), no log line and no answer of the hub: only ciphertext."""
    login, kind, body, api_key = program
    caplog.set_level(logging.DEBUG)
    scene = desk.scene
    writer, device = scene.writer, scene.device
    assert desk.put(writer, desk.record(writer), 0).status_code == 200
    assert desk.put(writer, desk.record(writer, api_key, body={"key": CANARY}), 0).status_code == 200
    program_device(desk, device)  # it runs the second program's login too (`login.program`)
    envelope = desk.request(writer, device, login)
    assert desk.send(writer, envelope).status_code == 200
    request_id = envelope["header"]["id"]
    client = desk.client(device)
    assert client.get(f"/v1/device/requests/{request_id}").status_code == 200
    response = desk.response(device, writer, request_id, login, body={"step": "authorize", "url": CANARY})
    assert client.post(f"/v1/device/requests/{request_id}/responses", json={"envelope": response}).status_code == 200
    record = desk.record(writer, kind, author=device, body=body)
    put = client.put(
        f"/v1/device/credentials/{writer.id}/{kind}",
        json={"record": record, "expected_version": 0, "request_id": request_id},
    )
    assert put.status_code == 200, put.text
    if kind in RENEWABLE:
        # the renewal of the one measuring device (`renewal: true`) carries the rotated tokens as ciphertext too: the
        # real election names the device, the only one of the owner's eligible devices that is online
        online(desk, device)
        online(desk, scene.other_device, ago=WINDOW)
        assert polls(desk, device) == [writer.id]
        renewed = desk.record(
            writer, kind, author=device, version=2, record_id=record["header"]["id"], body={**body, "token": CANARY}
        )
        answer = client.put(
            f"/v1/device/credentials/{writer.id}/{kind}",
            json={"record": renewed, "expected_version": 1, "renewal": True},
        )
        assert answer.json() == {"version": 2}
    answers = [
        writer.browser.get("/v1/me/credentials").text,
        writer.browser.get(f"/v1/me/credentials/{kind}").text,
        writer.browser.get(f"/v1/me/credentials/{api_key}").text,
        client.get(f"/v1/device/credentials/{writer.id}/{kind}").text,
        client.get(f"/v1/device/credentials/{writer.id}/{api_key}").text,
        client.get("/v1/device/state").text,
        writer.browser.get(f"/v1/device-requests/{request_id}").text,
    ]
    assert _leaks(answers) == []
    desk.hub.flush_read_log()
    dump = database_dump(desk)
    assert dump
    assert _leaks(dump) == []
    assert _leaks([caplog.text]) == []
