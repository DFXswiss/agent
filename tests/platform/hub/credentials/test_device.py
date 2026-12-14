"""U-HUB-credentials (R-4.2, R-9.1, R-5.3): device access to credential records (03-api.md section 6.1) and the
`credentials_changed` section of `GET /v1/device/state` (ADR-035).

- `GET /v1/device/credentials/{owner}/{kind}` only for devices eligible for the owner's CK; the read clears the
  device's change notice of the owner (also on `404` after a deletion);
- `PUT` only while answering an active device request of the owner whose kind produces the credential;
- the notices are listed while the device is eligible and pruned by the job when it is not.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.credentials import jobs, notices, renewal
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import SignedClient
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, new_id

NO_CONTRACT = {"contract": False}


def _request(desk: Desk, user: Actor, device: Actor, kind: str = "github.connect", **options: Any) -> str:
    envelope = desk.request(user, device, kind, **options)
    response = desk.send(user, envelope)
    assert response.status_code == 200, response.text
    return str(envelope["header"]["id"])


def _device_put(client: SignedClient, owner: Actor, record: Json, expected: int, request_id: str) -> Any:
    return client.put(
        f"/v1/device/credentials/{owner.id}/{record['header']['kind']}",
        json={"record": record, "expected_version": expected, "request_id": request_id},
    )


def _changed(client: SignedClient) -> list[str]:
    body = client.get("/v1/device/state").json()
    return list(body["credentials_changed"])


def test_an_eligible_device_reads_and_clears_its_notice(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    record = desk.record(writer)
    assert desk.put(writer, record, 0).status_code == 200
    client = desk.client(device)
    assert _changed(client) == [writer.id]
    response = client.get(f"/v1/device/credentials/{writer.id}/github")
    assert response.status_code == 200
    assert response.json() == {"record": record}
    assert _changed(client) == []
    assert _changed(desk.client(desk.scene.other_device)) == [writer.id]


def test_a_deleted_record_is_404_and_still_clears_the_notice(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, desk.record(writer), 0).status_code == 200
    assert writer.browser.delete("/v1/me/credentials/github").status_code == 200
    client = desk.client(device)
    assert _changed(client) == [writer.id]
    response = client.get(f"/v1/device/credentials/{writer.id}/github")
    assert response.status_code == 404
    assert _changed(client) == []


def test_a_notice_newer_than_the_read_stays(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, desk.record(writer), 0).status_code == 200
    earlier = desk.hub.clock()
    desk.hub.clock.advance(3)
    assert writer.browser.delete("/v1/me/credentials/github").status_code == 200
    with desk.hub.pool.connection() as connection, connection.transaction():
        notices.clear(connection, desk.uuid(device), desk.uuid(writer), "github", earlier)
    assert _changed(desk.client(device)) == [writer.id]


@pytest.mark.parametrize("case", ["stranger", "foreign_owner_device", "unknown_owner", "bad_owner", "unknown_kind"])
def test_reads_refused_as_not_found(desk: Desk, case: str) -> None:
    writer, stranger = desk.scene.writer, desk.scene.stranger
    assert desk.put(writer, desk.record(writer), 0).status_code == 200
    assert desk.put(stranger, desk.record(stranger), 0).status_code == 200
    client = desk.client(desk.scene.device)
    url = {
        "stranger": f"/v1/device/credentials/{stranger.id}/github",
        "foreign_owner_device": f"/v1/device/credentials/{writer.id}/github",
        "unknown_owner": f"/v1/device/credentials/{new_id()}/github",
        "bad_owner": "/v1/device/credentials/not-a-uuid/github",
        "unknown_kind": f"/v1/device/credentials/{writer.id}/ssh",
    }[case]
    if case == "foreign_owner_device":
        client = desk.client(desk.stranger_device())
    response = client.get(url, extensions=NO_CONTRACT)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})


def test_a_device_writes_while_answering_a_request(desk: Desk, published: MemoryPublisher) -> None:
    writer, device, other = desk.scene.writer, desk.scene.device, desk.scene.other_device
    request_id = _request(desk, writer, device)
    published.clear()
    record = desk.record(writer, author=device)
    response = _device_put(desk.client(device), writer, record, 0, request_id)
    assert response.status_code == 200, response.text
    assert response.json() == {"version": 1}
    assert writer.browser.get("/v1/me/credentials/github").json() == {"record": record}
    [(actor_kind, actor_id, device_id, *_rest)] = desk.audit("credential.put")
    assert (actor_kind, str(actor_id), str(device_id)) == ("device", device.id, device.id)
    hints = [(item.frame, str(item.audience.id), dict(item.data)) for item in published.items()]
    assert hints == [("credentials", other.id, {"owner_id": writer.id})]
    assert _changed(desk.client(device)) == []
    assert _changed(desk.client(other)) == [writer.id]


def test_claude_login_follow_up_authorizes_the_subscription_write(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    root = _request(desk, writer, device, "claude.login")
    follow_up = _request(desk, writer, device, "claude.login", follows=root)
    record = desk.record(writer, "claude_subscription", author=device)
    assert _device_put(desk.client(device), writer, record, 0, follow_up).json() == {"version": 1}


PROGRAM_LOGIN = {"token": "t", "refresh_token": "r", "account_id": "acc-1", "kind": "oauth_login"}
"""The body of the second agent program's device-code login (contracts/credentials/openai_subscription.json)."""


def _renew(client: SignedClient, owner: Actor, record: Json, expected: int, **extra: Any) -> Any:
    return client.put(
        f"/v1/device/credentials/{owner.id}/{record['header']['kind']}",
        json={"record": record, "expected_version": expected, "renewal": True, **extra},
        extensions=NO_CONTRACT,
    )


def test_the_second_programs_login_goes_to_a_runner_device_like_the_first_programs(desk: Desk) -> None:
    """The owner decision of 2026-12-14: `model.login` is routed like `claude.login` - to the device the client chose,
    also a runner device (no central executor exists here) - and the device stores its result as the owner's
    `openai_subscription` record under `CK` while answering it; the hub never refuses it with `owner_decision_open`."""
    writer, device = desk.scene.writer, desk.scene.device
    request_id = _request(desk, writer, device, "model.login")
    record = desk.record(writer, "openai_subscription", author=device, body=PROGRAM_LOGIN)
    assert _device_put(desk.client(device), writer, record, 0, request_id).json() == {"version": 1}
    assert writer.browser.get("/v1/me/credentials/openai_subscription").json() == {"record": record}
    # the same request never writes the second program's API key, nor a record of the central store
    key = desk.record(writer, "openai_api_key", author=device, body={"key": "k"})
    assert _device_put(desk.client(device), writer, key, 0, request_id).status_code == 403


def test_the_second_programs_subscription_is_renewed_without_a_request_like_the_first_programs(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`renewal: true` instead of a `request_id` (`agent_hub.credentials.renewal.may_renew`, the rule of `PUT
    /v1/device/subscriptions/{id}`): the device that wrote the stored version renews it while the owner is not measured
    centrally, and so does the device that measures the owner; another device that does neither is refused; a record
    under an older `CK` epoch is re-sealed by any eligible device. Only for `openai_subscription`, only with a stored
    record, and never with a request as well."""
    writer, device, other = desk.scene.writer, desk.scene.device, desk.scene.other_device
    measuring: list[str] = []  # the device that measures the writer (`polling.polls_for`), none at first
    monkeypatch.setattr(renewal, "polls_for", lambda _c, found, *_args, **_kw: str(found) in measuring)
    first = desk.record(writer, "openai_subscription", author=device, body=PROGRAM_LOGIN)
    # nothing stored yet: nothing to renew
    assert _renew(desk.client(device), writer, first, 0).status_code == 404
    request_id = _request(desk, writer, device, "model.login")
    assert _device_put(desk.client(device), writer, first, 0, request_id).json() == {"version": 1}
    record_id = first["header"]["id"]
    renewed = {**PROGRAM_LOGIN, "token": "t2", "refresh_token": "r2"}
    # exactly one of `request_id` and `renewal`
    both = desk.record(writer, "openai_subscription", author=device, version=2, record_id=record_id, body=renewed)
    answer = _renew(desk.client(device), writer, both, 1, request_id=request_id)
    assert (answer.status_code, answer.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/renewal"]}},
    )
    # another device that neither measures the owner nor wrote the stored version
    by_other = desk.record(writer, "openai_subscription", author=other, version=2, record_id=record_id, body=renewed)
    assert _renew(desk.client(other), writer, by_other, 1).json() == {"error": "forbidden"}
    # the device that wrote the stored version renews it: the next version under the same ID
    assert _renew(desk.client(device), writer, both, 1).json() == {"version": 2}
    [*_earlier, (actor_kind, actor_id, *_rest)] = desk.audit("credential.put")
    assert (actor_kind, str(actor_id)) == ("device", device.id)
    # the device that measures the owner renews it although it did not write the stored version
    measuring.append(other.id)
    by_measuring = desk.record(
        writer, "openai_subscription", author=other, version=3, record_id=record_id, body=PROGRAM_LOGIN
    )
    assert _renew(desk.client(other), writer, by_measuring, 2).json() == {"version": 3}
    measuring.clear()
    # another kind is never renewed without a request
    key = desk.record(writer, "openai_api_key", author=device, body={"key": "k"})
    assert _renew(desk.client(device), writer, key, 0).json() == {"error": "forbidden"}
    # a record under an older epoch than the owner's current CK: any eligible device re-seals it
    desk.ck(writer, 2)
    resealed = desk.record(
        writer, "openai_subscription", author=device, version=4, epoch=2, record_id=record_id, body=renewed
    )
    assert _renew(desk.client(device), writer, resealed, 3).json() == {"version": 4}
    # a device that is not eligible for the owner's CK writes nothing
    outsider = desk.stranger_device()
    late = desk.record(writer, "openai_subscription", author=outsider, version=5, epoch=2, record_id=record_id)
    assert _renew(desk.client(outsider), writer, late, 4).json() == {"error": "forbidden"}


@pytest.mark.parametrize(
    "case",
    [
        "no_request",
        "other_users_request",
        "other_devices_request",
        "kind_not_produced",
        "check_request",
        "answered",
        "expired",
        "ineligible",
        "unknown_kind",
        "bad_owner",
    ],
)
def test_device_writes_refused(desk: Desk, case: str) -> None:
    writer, reader, device = desk.scene.writer, desk.scene.reader, desk.scene.device
    client = desk.client(device)
    record = desk.record(writer, author=device)
    request_id = new_id()
    owner: Actor | str = writer
    if case == "other_users_request":
        request_id = _request(desk, reader, device)
    elif case == "other_devices_request":
        request_id = _request(desk, writer, desk.scene.other_device)
    elif case == "kind_not_produced":
        request_id = _request(desk, writer, device, "claude.login")
    elif case == "check_request":
        request_id = _request(desk, writer, device, "credential.check")
    elif case == "answered":
        request_id = _request(desk, writer, device)
        answer = desk.response(device, writer, request_id, final=True)
        assert client.post(f"/v1/device/requests/{request_id}/responses", json={"envelope": answer}).status_code == 200
    elif case == "expired":
        request_id = _request(desk, writer, device)
        desk.hub.clock.advance(15 * 60)
        record = desk.record(writer, author=device)
    elif case == "ineligible":
        request_id = _request(desk, writer, device)
        client = desk.client(desk.stranger_device())
    elif case == "unknown_kind":
        request_id = _request(desk, writer, device)
        record = {**record, "header": {**record["header"], "kind": "ssh"}}
    else:
        owner = "not-a-uuid"
    owner_text = owner if isinstance(owner, str) else owner.id
    response = client.put(
        f"/v1/device/credentials/{owner_text}/{record['header']['kind']}",
        json={"record": record, "expected_version": 0, "request_id": request_id},
        extensions=NO_CONTRACT,
    )
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    assert desk.stored(writer) == []


def test_a_device_record_must_be_signed_and_authored_by_the_device(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    request_id = _request(desk, writer, device)
    client = desk.client(device)
    by_owner = desk.record(writer)
    assert _device_put(client, writer, by_owner, 0, request_id).status_code == 401
    named_owner = desk.record(writer, author=device, header={"author": writer.id})
    assert _device_put(client, writer, named_owner, 0, request_id).json() == {"error": "header_invalid"}


def test_notices_of_ineligible_devices_are_hidden_and_pruned(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, desk.record(writer), 0).status_code == 200
    client = desk.client(device)
    assert _changed(client) == [writer.id]
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.wg_access SET revoked_seq = 999 WHERE user_id = %s", (writer.id,))
    assert _changed(client) == []
    reader = desk.scene.reader
    assert desk.put(reader, desk.record(reader), 0).status_code == 200
    assert len(desk.world.rows("SELECT 1 FROM hub.credential_notice")) == 4
    assert jobs.prune_notices(desk.hub.app.state.hub) == 2
    assert desk.world.rows("SELECT owner_id::text FROM hub.credential_notice") == [(reader.id,), (reader.id,)]
    assert jobs.prune_notices(desk.hub.app.state.hub) == 0
    # rule E-66: the pruned notices are kept in row_history (selected by their owner); the device still sees none
    kept = history(desk.hub.pool, "credential_notice", "delete")
    assert [(row[1]["owner_id"], row[3], row[4]) for row in kept] == [(writer.id, "user", writer.id)] * 2
    assert writer.id not in _changed(client)
    assert [job.name for job in jobs.JOBS] == ["credentials.prune_notices"]


def test_a_re_read_of_one_kind_never_hides_the_change_of_another(desk: Desk) -> None:
    """Review M4: notices are kept per kind."""
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, desk.record(writer, "github"), 0).status_code == 200
    assert desk.put(writer, desk.record(writer, "claude_subscription"), 0).status_code == 200
    client = desk.client(device)
    assert client.get(f"/v1/device/credentials/{writer.id}/github").status_code == 200
    assert _changed(client) == [writer.id]
    assert writer.browser.delete("/v1/me/credentials/claude_subscription").status_code == 200
    assert client.get(f"/v1/device/credentials/{writer.id}/github").status_code == 200
    assert _changed(client) == [writer.id]
    assert client.get(f"/v1/device/credentials/{writer.id}/claude_subscription").status_code == 404
    assert _changed(client) == []


def test_a_rotation_notices_every_rotated_kind(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    github = desk.record(writer, "github")
    assert desk.put(writer, github, 0).status_code == 200
    with desk.hub.pool.connection() as connection:
        connection.execute("DELETE FROM hub.credential_notice")
    rotated = desk.record(
        writer, "github", version=2, epoch=2, record_id=github["header"]["id"], key=desk.key_only(writer, 2)
    )
    wraps = [desk.wrap(writer, writer, 2, writer)]
    body = {"epoch": 2, "wraps": wraps, "records": [rotated]}
    assert writer.browser.post("/v1/me/credentials/rotate", json=body).status_code == 200
    kinds = desk.world.rows("SELECT DISTINCT kind FROM hub.credential_notice WHERE device_id = %s", device.id)
    assert kinds == [("github",)]


def test_records_larger_than_the_contract_are_refused(desk: Desk) -> None:
    """Review M3: `ct` at most 87382 characters (64 KiB)."""
    writer = desk.scene.writer
    record = desk.record(writer, body={"token": "x" * 70000})
    response = desk.put(writer, record, 0, extensions=NO_CONTRACT)
    assert (response.status_code, response.json()) == (400, {"error": "size_exceeded"})
    assert desk.stored(writer) == []
