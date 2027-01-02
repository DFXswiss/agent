"""U-HUB-credentials (R-4.2, R-9.1, R-5.3): device access to credential records (03-api.md section 6.1) and the
`credentials_changed` section of `GET /v1/device/state` (ADR-035).

- `GET /v1/device/credentials/{owner}/{kind}` only for devices eligible for the owner's CK; the read clears the
  device's change notice of the owner (also on `404` after a deletion);
- `PUT` only while answering an active device request of the owner whose kind produces the credential, or as the
  renewal (`renewal: true`) of a primary subscription login by the rule `renewal.may_renew`: the elected measuring
  device, or the device that wrote the stored version;
- the notices are listed while the device is eligible and pruned by the job when it is not.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from agent_hub.credentials import jobs, notices, records
from agent_hub.credentials.given import Given
from agent_hub.crypto.credential import ORCHESTRATOR_KINDS
from agent_hub.requests.store import CREDENTIAL_KINDS
from agent_hub.sessions import model_retry
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.central.test_renewals import WINDOW, online, polls
from tests.platform.hub.conftest import SignedClient, switched_off
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.images.occupancy_switch import counts_the_occupancy
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.scheduler import access_cases
from tests.platform.hub.scheduler.test_capacity_refusal import mains
from tests.platform.hub.subscription_addresses import SEALED, own_address
from tests.platform.hub.tasks.support import Desk as Tasks
from tests.platform.kind_cases import KINDS, body_of, each_kind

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


@pytest.mark.usefixtures("bound")
def test_a_login_a_device_stores_continues_the_owners_failed_task(desk: Desk) -> None:
    """The device's answer to `claude.login` starts the next attempt of the owner's task that failed for want of model
    access, as the owner's own write does (`agent_hub.sessions.model_retry.after_credential`): the scheduler's worker
    places it right after the answer, by the occupancy of the devices."""
    writer, device = desk.scene.writer, desk.scene.device
    tasks = Tasks(desk.scene)
    tasks.online(device)
    tasks.online(desk.scene.other_device)
    task, first = access_cases.started(tasks, access_cases.FIRST_SUBSCRIPTION)
    access_cases.fail_again(tasks, access_cases.FIRST_SUBSCRIPTION, task, first)
    request_id = _request(desk, writer, device, "claude.login")
    desk.hub.clock.advance(1)
    record = desk.record(writer, "claude_subscription", author=device)
    with counts_the_occupancy():
        assert _device_put(desk.client(device), writer, record, 0, request_id).json() == {"version": 1}
    [(lost, state, *_rest), (_attempt, _state, placed, reason)] = mains(tasks, task)
    assert (lost, state, reason) == (first, "failed", model_retry.REASON)
    assert placed in {device.id, desk.scene.other_device.id}


PROGRAM_LOGIN = {"token": "t", "refresh_token": "r", "account_id": "acc-1", "kind": "oauth_login"}
"""The body of the second agent program's device-code login (contracts/credentials/openai_subscription.json)."""


def _renew(client: SignedClient, owner: Actor, record: Json, expected: int, **extra: Any) -> Any:
    return client.put(
        f"/v1/device/credentials/{owner.id}/{record['header']['kind']}",
        json={"record": record, "expected_version": expected, "renewal": True, **extra},
        extensions=NO_CONTRACT,
    )


LOGIN_BODY = {"kind": "openai_subscription"}
"""The body of `program.login` (contracts/requests/program.login.request.json)."""


def program_device(desk: Desk, device: Actor) -> None:
    """The device's runner announced `login.program`: it runs the second program's login and stores the address of its
    account with it; its heartbeat names its work VMs, where the login runs (`purposes.HOSTS_LOGINS_SQL`)."""
    desk.addressing(device)
    desk.world.rows(
        "UPDATE hub.device SET features = array_append(features, 'login.program'),"
        " capacity = capacity || '{\"workvm_disk_base_mib\": 15360}' WHERE id = %s RETURNING id",
        device.id,
    )


def test_the_second_programs_login_goes_to_a_runner_device_like_the_first_programs(desk: Desk) -> None:
    """The owner decision of 2026-12-14: the second program's login is the request kind `program.login`, routed like
    `claude.login` - stored and delivered to the device the client chose, also a runner device (no central executor
    exists here), once that device announced `login.program` (`409 peer_outdated` before) - and the device stores its
    result as the owner's `openai_subscription` record under `CK` while answering it. A `model.login` (the held
    family's login) is refused at its creation with `owner_decision_open`; neither request lets the device write
    another kind."""
    writer, device = desk.scene.writer, desk.scene.device
    # a device whose runner does not run the second program's login gets none: nothing is stored
    outdated = desk.send(writer, desk.request(writer, device, "program.login", body=LOGIN_BODY))
    assert (outdated.status_code, outdated.json()) == (
        409,
        {"error": "peer_outdated", "detail": {"devices": [device.id]}},
    )
    assert desk.world.rows("SELECT count(*) FROM hub.device_request WHERE user_id = %s", writer.id) == [(0,)]
    program_device(desk, device)
    request_id = _request(desk, writer, device, "program.login", body=LOGIN_BODY)
    assert desk.state(request_id) == "pending"
    fetched = desk.client(device).get(f"/v1/device/requests/{request_id}")
    assert fetched.status_code == 200, fetched.text
    assert desk.state(request_id) == "delivered"
    record = desk.record(writer, "openai_subscription", author=device, body=PROGRAM_LOGIN)
    assert _device_put(desk.client(device), writer, record, 0, request_id).json() == {"version": 1}
    assert writer.browser.get("/v1/me/credentials/openai_subscription").json() == {"record": record}
    # the same request never writes the second program's API key, nor the first program's subscription
    key = desk.record(writer, "openai_api_key", author=device, body={"key": "k"})
    assert _device_put(desk.client(device), writer, key, 0, request_id).status_code == 403
    claude = desk.record(writer, "claude_subscription", author=device)
    assert _device_put(desk.client(device), writer, claude, 0, request_id).status_code == 403
    # the held family's login request is refused before anything is stored, and authorizes no write
    held = desk.request(writer, device, "model.login", body=LOGIN_BODY)
    refused = desk.send(writer, held)
    assert (refused.status_code, refused.json()) == (
        409,
        {"error": "combination_unavailable", "detail": {"reason": "owner_decision_open"}},
    )
    assert desk.world.rows("SELECT count(*) FROM hub.device_request WHERE id = %s", held["header"]["id"]) == [(0,)]
    again = desk.record(writer, "openai_subscription", author=device, version=2, record_id=record["header"]["id"])
    assert _device_put(desk.client(device), writer, again, 1, str(held["header"]["id"])).status_code == 403


@switched_off
def test_with_multi_agent_off_the_second_programs_credentials_are_unknown(desk: Desk) -> None:
    """Condition 3 of the owner decision of 2026-12-14: while the switch `multi_agent` is off the second program's
    kinds are answered like an unknown kind - the owner's read and write `404 not_found`, the device's read `404`, its
    write and its renewal without a request `403 forbidden` - and its login request `program.login` like an unknown
    request kind (`400 header_invalid`): nothing is stored. The first program's records and login work as before."""
    writer, device = desk.scene.writer, desk.scene.device
    key = desk.record(writer, "openai_api_key", body={"key": "k"})
    login = desk.record(writer, "openai_subscription", body=PROGRAM_LOGIN)
    for kind, record in (("openai_api_key", key), ("openai_subscription", login)):
        assert desk.put(writer, record, 0, extensions=NO_CONTRACT).status_code == 404
        assert writer.browser.get(f"/v1/me/credentials/{kind}", extensions=NO_CONTRACT).status_code == 404
        assert writer.browser.delete(f"/v1/me/credentials/{kind}", extensions=NO_CONTRACT).status_code == 404
        read = desk.client(device).get(f"/v1/device/credentials/{writer.id}/{kind}", extensions=NO_CONTRACT)
        assert read.status_code == 404
    renewed = desk.record(writer, "openai_subscription", author=device, body=PROGRAM_LOGIN)
    assert _renew(desk.client(device), writer, renewed, 0).json() == {"error": "forbidden"}
    refused = desk.send(writer, desk.request(writer, device, "program.login", body=LOGIN_BODY))
    assert (refused.status_code, refused.json()["error"]) == (400, "header_invalid")
    assert desk.world.rows("SELECT count(*) FROM hub.credential WHERE owner_id = %s", writer.id) == [(0,)]
    assert desk.world.rows("SELECT count(*) FROM hub.device_request WHERE user_id = %s", writer.id) == [(0,)]
    # the first program's subscription login: its request and the device's write answering it, as before
    request_id = _request(desk, writer, device, "claude.login")
    claude = desk.record(writer, "claude_subscription", author=device)
    assert _device_put(desk.client(device), writer, claude, 0, request_id).json() == {"version": 1}


@switched_off
def test_with_multi_agent_off_a_rotated_record_of_the_second_program_leaves_the_notices(desk: Desk) -> None:
    """A record of the second program stored while the switch was on is rotated with the owner's `CK` while it is off
    (`records.rotate` notes every rotated kind): the device's read of that kind answers `404` like an unknown kind and
    clears its notice, so the owner leaves `credentials_changed` - the content stays unread."""
    writer, device = desk.scene.writer, desk.scene.device
    owner = desk.uuid(writer)
    login = desk.record(writer, "openai_subscription", body=PROGRAM_LOGIN)
    with desk.hub.pool.connection() as connection, connection.transaction():
        # stored while the switch was on (the routes take no write of it now)
        identity = records.identity_key(connection, owner)
        assert identity is not None
        author = records.Author(id=owner, kind="user", sig_public=identity)
        root = desk.hub.config.platform_root_key
        records.put_record(
            connection,
            owner=owner,
            kind="openai_subscription",
            record=login,
            expected_version=0,
            author=author,
            now=desk.hub.clock(),
            root_key=root,
            given=Given(address=(1, SEALED)),
        )
        connection.execute("DELETE FROM hub.credential_notice")
    rotated = desk.record(
        writer,
        "openai_subscription",
        version=2,
        epoch=2,
        record_id=login["header"]["id"],
        key=desk.key_only(writer, 2),
        body=PROGRAM_LOGIN,
    )
    body = {"epoch": 2, "wraps": [desk.wrap(writer, writer, 2, writer)], "records": [rotated]}
    assert writer.browser.post("/v1/me/credentials/rotate", json=body).status_code == 200
    client = desk.client(device)
    assert _changed(client) == [writer.id]
    read = client.get(f"/v1/device/credentials/{writer.id}/openai_subscription", extensions=NO_CONTRACT)
    assert (read.status_code, read.json()) == (404, {"error": "not_found"})
    assert _changed(client) == []
    # a device that does not hold the owner's `CK` clears nothing and learns nothing
    other = desk.client(desk.scene.other_device)
    assert _changed(other) == [writer.id]
    stranger = desk.client(desk.stranger_device())
    refused = stranger.get(f"/v1/device/credentials/{writer.id}/openai_subscription", extensions=NO_CONTRACT)
    assert refused.status_code == 404
    assert _changed(other) == [writer.id]


@each_kind()
def test_a_primary_subscription_is_renewed_without_a_request_for_both_programs(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """`renewal: true` instead of a `request_id` (`subscriptions.api` 7, `subscriptions.primary_renewal`;
    `agent_hub.credentials.renewal.may_renew`): the device the hub names for the owner in `quota_poll_owners` - the
    one renewing party, as for the further subscriptions, by the real election among the owner's online eligible
    devices - renews the stored record; a device that is not elected and did not write the stored version is refused.
    Only for the subscription kinds, only with a stored record, never with a request as well; the record checks
    and `expected_version` hold as for every device write."""
    writer, device, other = desk.scene.writer, desk.scene.device, desk.scene.other_device
    # no device of the writer is online: the election names none
    online(desk, device, ago=WINDOW)
    online(desk, other, ago=WINDOW)
    body = body_of(subscription_kind)
    first = desk.record(writer, subscription_kind, author=device, body=body)
    program_device(desk, device)
    [login] = [request for request, stored in CREDENTIAL_KINDS.items() if subscription_kind in stored]
    root = _request(desk, writer, device, login)
    request_id = _request(desk, writer, device, login, follows=root)
    assert _device_put(desk.client(device), writer, first, 0, request_id).json() == {"version": 1}
    record_id = first["header"]["id"]
    renewed = {**body, "token": "t2", "refresh_token": "r2"}
    # exactly one of `request_id` and `renewal`
    both = desk.record(writer, subscription_kind, author=device, version=2, record_id=record_id, body=renewed)
    answer = _renew(desk.client(device), writer, both, 1, request_id=request_id)
    assert (answer.status_code, answer.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/renewal"]}},
    )
    # no device measures the owner: a device that did not write the stored version does not renew
    assert (polls(desk, device), polls(desk, other)) == ([], [])
    by_other = desk.record(writer, subscription_kind, author=other, version=2, record_id=record_id, body=renewed)
    assert _renew(desk.client(other), writer, by_other, 1).json() == {"error": "forbidden"}
    # the other device comes online and is the only candidate: it measures the owner and renews - the next version
    # under the same ID, authored by it
    online(desk, other)
    assert (polls(desk, device), polls(desk, other)) == ([], [writer.id])
    continued: list[str] = []
    monkeypatch.setattr(model_retry, "after_credential", lambda _c, _owner, stored, *_rest: continued.append(stored))
    assert _renew(desk.client(other), writer, by_other, 1).json() == {"version": 2}
    assert continued == []  # a renewal is no login: no task that waits for an access gets an attempt for it
    [*_earlier, (actor_kind, actor_id, *_rest)] = desk.audit("credential.put")
    assert (actor_kind, str(actor_id)) == ("device", other.id)
    # the device that wrote only an older version is neither elected nor the author of the stored one
    mine = desk.record(writer, subscription_kind, author=device, version=3, record_id=record_id, body=renewed)
    assert _renew(desk.client(device), writer, mine, 2).json() == {"error": "forbidden"}
    # the usual checks: a stale `expected_version` is `409 version_conflict`, the author must be the writing device
    stale = desk.record(writer, subscription_kind, author=other, version=2, record_id=record_id, body=body)
    assert _renew(desk.client(other), writer, stale, 1).json() == {
        "error": "version_conflict",
        "detail": {"expected": 2},
    }
    foreign = desk.record(writer, subscription_kind, author=device, version=3, record_id=record_id)
    assert _renew(desk.client(other), writer, foreign, 2).status_code in (400, 401)
    # another kind is never renewed without a request, also by the measuring device
    key = desk.record(writer, "openai_api_key", author=other, body={"key": "k"})
    assert _renew(desk.client(other), writer, key, 0).json() == {"error": "forbidden"}
    # the measuring device of an owner without a primary record of the kind: nothing to renew, neither beside a further
    # subscription of the kind nor beside the primary one of any other kind
    reader, further = desk.scene.reader, new_id()
    beside = {"record": desk.record(reader, subscription_kind, record_id=further, body=body), "expected_version": 0}
    assert reader.browser.put(f"/v1/subscriptions/{further}", json=beside).status_code == 200
    assert polls(desk, other) == sorted([writer.id, reader.id])
    alone = desk.record(reader, subscription_kind, author=other, body=body)
    assert _renew(desk.client(other), reader, alone, 0).status_code == 404
    for another in KINDS:
        if another != subscription_kind:
            assert desk.put(reader, desk.record(reader, another), 0).status_code == 200
            assert _renew(desk.client(other), reader, alone, 0).status_code == 404
    # a device that is not eligible for the owner's CK is never elected, online or not, and writes nothing
    outsider = desk.stranger_device()
    online(desk, outsider)
    assert writer.id not in polls(desk, outsider)
    late = desk.record(writer, subscription_kind, author=outsider, version=3, record_id=record_id)
    assert _renew(desk.client(outsider), writer, late, 2).json() == {"error": "forbidden"}


@each_kind()
def test_a_login_the_platform_made_itself_continues_the_owners_tasks(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """The measuring device's write without a request that names the account's address is a login, the one without an
    address a renewal; a repeat of the stored bytes is no new login."""
    writer, device = desk.scene.writer, desk.scene.device
    online(desk, device)
    online(desk, desk.scene.other_device, ago=WINDOW)
    first = desk.record(writer, subscription_kind, body=body_of(subscription_kind))
    assert desk.put(writer, first, 0).status_code == 200
    continued: list[str] = []
    monkeypatch.setattr(model_retry, "after_credential", lambda _c, _owner, stored, *_rest: continued.append(stored))

    def write(version: int, **said: Any) -> None:
        body = {**body_of(subscription_kind), "token": f"t{version}", "refresh_token": f"r{version}"}
        options: Json = {"version": version, "record_id": first["header"]["id"], "body": body}
        record = desk.record(writer, subscription_kind, author=device, **options)
        for _ in range(2):
            assert _renew(desk.client(device), writer, record, version - 1, **said).json() == {"version": version}

    write(2)
    assert continued == []
    write(3, address=own_address())
    assert continued == [subscription_kind]


@each_kind()
def test_the_author_of_the_stored_version_finishes_its_renewal_after_the_election_moved(
    desk: Desk, subscription_kind: str
) -> None:
    """The provider rotated the refresh token, and the election moved before the former device wrote it: its write is
    stored, as for the first program's further subscriptions (`renewal.may_renew`, rule 4). Written late, after the
    elected device's own version, it is a `409 version_conflict` or refused, never a silent overwrite."""
    writer, former, elected = desk.scene.writer, desk.scene.device, desk.scene.other_device
    online(desk, former)
    online(desk, elected, ago=WINDOW)
    first = desk.record(writer, subscription_kind, body=body_of(subscription_kind))
    assert desk.put(writer, first, 0).status_code == 200

    def renewal(author: Any, version: int) -> Any:
        body = {**body_of(subscription_kind), "token": f"t{version}", "refresh_token": f"r{version}"}
        record_id = first["header"]["id"]
        record = desk.record(writer, subscription_kind, author=author, version=version, record_id=record_id, body=body)
        return _renew(desk.client(author), writer, record, version - 1)

    assert polls(desk, former) == [writer.id]
    assert renewal(former, 2).json() == {"version": 2}
    online(desk, former, ago=WINDOW)
    online(desk, elected)
    assert (polls(desk, former), polls(desk, elected)) == ([], [writer.id])
    assert renewal(former, 3).json() == {"version": 3}
    assert renewal(former, 3).json() == {"error": "version_conflict", "detail": {"expected": 3}}
    assert renewal(elected, 4).json() == {"version": 4}
    assert renewal(former, 5).json() == {"error": "forbidden"}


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


@each_kind()
def test_a_re_read_of_one_kind_never_hides_the_change_of_another(desk: Desk, subscription_kind: str) -> None:
    """Review M4: notices are kept per kind."""
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, desk.record(writer, "github"), 0).status_code == 200
    assert desk.put(writer, desk.record(writer, subscription_kind), 0).status_code == 200
    client = desk.client(device)
    assert client.get(f"/v1/device/credentials/{writer.id}/github").status_code == 200
    assert _changed(client) == [writer.id]
    assert writer.browser.delete(f"/v1/me/credentials/{subscription_kind}").status_code == 200
    assert client.get(f"/v1/device/credentials/{writer.id}/github").status_code == 200
    assert _changed(client) == [writer.id]
    assert client.get(f"/v1/device/credentials/{writer.id}/{subscription_kind}").status_code == 404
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


class Counted:
    """A connection that counts the statements it is given; everything else goes to the real connection."""

    def __init__(self, real: Any) -> None:
        self.real, self.statements = real, 0

    def execute(self, query: Any, params: Any = None, **kwargs: Any) -> Any:
        self.statements += 1
        return self.real.execute(query, params, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)


def test_the_notices_of_a_change_are_one_statement_whatever_the_holders_and_kinds(
    hub_pool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`notices.note_change` writes every notice of one change - each noticed device times each changed kind - with the
    one statement `NOTE` (ADR-1191 section 4); the read of the holders is `holder_ids`' own and is stubbed here. The
    device that made the change gets none, and a change of only the orchestrator's kinds runs no statement."""
    owner, devices = uuid.uuid4(), sorted((uuid.uuid4() for _ in range(5)), key=str)
    monkeypatch.setattr(notices, "holder_ids", lambda connection, owner_id, root_key: set(devices))
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    with hub_pool.connection() as real, real.transaction():
        connection: Any = Counted(real)  # `note_change` is typed for a real connection
        noticed = notices.note_change(
            connection, owner, ["github", "mailbox"], now, root_key=b"", except_device=devices[0]
        )
        assert noticed == devices[1:]
        assert connection.statements == 1
        rows = real.execute(
            "SELECT device_id, kind FROM hub.credential_notice WHERE owner_id = %s ORDER BY device_id, kind", (owner,)
        ).fetchall()
        assert rows == [(device, kind) for device in devices[1:] for kind in ("github", "mailbox")]
        unchanged: Any = Counted(real)
        assert notices.note_change(unchanged, owner, sorted(ORCHESTRATOR_KINDS), now, root_key=b"") == []
        assert unchanged.statements == 0
        raise psycopg.Rollback()  # the test's notices go with its transaction


def test_records_larger_than_the_contract_are_refused(desk: Desk) -> None:
    """Review M3: `ct` at most 87382 characters (64 KiB)."""
    writer = desk.scene.writer
    record = desk.record(writer, body={"token": "x" * 70000})
    response = desk.put(writer, record, 0, extensions=NO_CONTRACT)
    assert (response.status_code, response.json()) == (400, {"error": "size_exceeded"})
    assert desk.stored(writer) == []
