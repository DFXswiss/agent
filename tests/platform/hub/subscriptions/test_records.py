"""U-HUB-subscriptions (ADR-090 sections 1 and 2, 03-api.md sections 4.8 and 6.1): several subscriptions of each agent
program per user, both by the same rules (owner order of 2026-12-27, ADR-1882). Further subscriptions are written
through `/v1/subscriptions/{id}` (never primary, never the primary record), read and deleted there like the primary
record; a device reads them when it is eligible for the owner's `CK` and writes them while answering the owner's
`claude.login`, to re-seal one under the owner's current epoch or to renew one (ADR-092 section 2: the device that
measures the owner, or the one that wrote the stored version)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.agents import programs
from agent_hub.credentials import records
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.models import candidate_rows
from agent_hub.scheduler import settings
from tests.platform.hub.conftest import SignedClient
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.models.test_program_limits import FAMILY
from tests.platform.hub.models.test_program_limits_timing import place
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.walking import INVALID, refused, walk

KIND, SECOND = "claude_subscription", "openai_subscription"
PROVIDERS = {KIND: "claude", SECOND: "openai"}
both_programs = pytest.mark.parametrize("kind", [KIND, SECOND])


def _record(desk: Desk, owner: Actor, *, kind: str = KIND, **options: Any) -> Json:
    return desk.record(owner, kind, record_id=options.pop("record_id", None) or uuid7(), **options)


def _put(owner: Actor, record: Json, expected: int, **options: Any) -> Any:
    return owner.browser.put(
        f"/v1/subscriptions/{record['header']['id']}",
        json={"record": record, "expected_version": expected},
        **options,
    )


def _created(desk: Desk, owner: Actor, kind: str = KIND) -> Json:
    record = _record(desk, owner, kind=kind)
    response = _put(owner, record, 0)
    assert response.status_code == 200, response.text
    assert response.json() == {"version": 1}
    return record


def _request(desk: Desk, user: Actor, device: Actor, kind: str = "claude.login") -> str:
    envelope = desk.request(user, device, kind)
    response = desk.send(user, envelope)
    assert response.status_code == 200, response.text
    return str(envelope["header"]["id"])


def _login(desk: Desk, user: Actor, device: Actor, kind: str, slot: str) -> str:
    """The owner's login of the record `slot` of the program `kind` on the device, whose runner keeps the records of
    both programs by their ID; the request's ID. The first program's request names no record."""
    if kind == KIND:
        return _request(desk, user, device)
    desk.world.rows(
        "UPDATE hub.device SET features = features || %s::text[] WHERE id = %s RETURNING id",
        ["login.program", PROGRAM_RECORDS, PROGRAM_PERSONAL],
        device.id,
    )
    envelope = desk.request(user, device, "program.login", body={"kind": kind, "subscription_id": slot})
    response = user.browser.post("/v1/device-requests", json={"envelope": envelope, "slot": slot})
    assert response.status_code == 200, response.text
    return str(envelope["header"]["id"])


def _held(client: SignedClient, owner: Actor, kind: str) -> list[Json]:
    """The owner's records of `kind` as a device of its key lists them."""
    listed = client.get("/v1/device/subscriptions", params={"owner_id": owner.id, "kind": kind})
    assert listed.status_code == 200, listed.text
    return list(listed.json()["subscriptions"])


def _device_put(client: SignedClient, owner: Actor, record: Json, expected: int, request_id: str | None) -> Any:
    body: Json = {"owner_id": owner.id, "record": record, "expected_version": expected}
    if request_id is not None:
        body["request_id"] = request_id
    return client.put(f"/v1/device/subscriptions/{record['header']['id']}", json=body)


def _changed(client: SignedClient) -> list[str]:
    return list(client.get("/v1/device/state").json()["credentials_changed"])


@both_programs
def test_further_subscriptions_are_never_primary_and_the_legacy_record_stays(desk: Desk, kind: str) -> None:
    writer = desk.scene.writer
    legacy = desk.record(writer, kind)
    assert desk.put(writer, legacy, 0).status_code == 200
    first, second = _created(desk, writer, kind), _created(desk, writer, kind)
    listed = _held(desk.client(desk.scene.device), writer, kind)
    assert [(item["id"], item["primary"]) for item in listed] == [
        (second["header"]["id"], False),
        (first["header"]["id"], False),
        (legacy["header"]["id"], True),
    ]
    assert (listed[0]["owner_id"], listed[0]["version"], listed[0]["epoch"]) == (writer.id, 1, 1)
    # every entry names its provider, the primary one too (ADR-1882 as amended on 2026-12-27)
    assert [item["provider"] for item in listed] == [PROVIDERS[kind]] * 3
    # the owner's own list of both providers names the same ones in the same order, once each has its first outcome
    seen(desk.hub)
    mine = writer.browser.get("/v1/me/subscriptions?list=one").json()["subscriptions"]
    fields = ("id", "kind", "provider", "primary", "version")
    assert [tuple(row[name] for name in fields) for row in mine] == [
        (item["id"], kind, PROVIDERS[kind], item["primary"], 1) for item in listed
    ]
    # the endpoints from before still address the primary record only
    assert writer.browser.get(f"/v1/me/credentials/{kind}").json() == {"record": legacy}
    assert [item["kind"] for item in writer.browser.get("/v1/me/credentials").json()["credentials"]] == [kind]
    got = writer.browser.get(f"/v1/subscriptions/{first['header']['id']}")
    assert got.json() == {"owner_id": writer.id, "primary": False, "record": first}
    assert desk.audit("credential.put")[-1][5] == {"kind": kind, "version": 1, "owner_kind": "user"}
    # an update keeps the record; the legacy record without a use through its own endpoint only
    newer = _record(desk, writer, kind=kind, record_id=first["header"]["id"], version=2)
    assert _put(writer, newer, 1).json() == {"version": 2}
    again = _record(desk, writer, kind=kind, record_id=legacy["header"]["id"], version=2)
    assert _put(writer, again, 1).status_code == 403
    assert writer.browser.get(f"/v1/subscriptions/{legacy['header']['id']}").json()["primary"] is True


@both_programs
def test_a_user_without_a_primary_record_gets_one_through_the_legacy_endpoint(desk: Desk, kind: str) -> None:
    writer = desk.scene.writer
    further = _created(desk, writer, kind)
    assert writer.browser.get(f"/v1/me/credentials/{kind}").status_code == 404
    legacy = desk.record(writer, kind)
    assert desk.put(writer, legacy, 0).status_code == 200
    rows = desk.world.rows(
        "SELECT id::text, is_primary FROM hub.credential WHERE owner_id = %s ORDER BY is_primary", writer.id
    )
    assert rows == [(further["header"]["id"], False), (legacy["header"]["id"], True)]


@both_programs
def test_other_peoples_and_other_kinds_records_are_not_found(desk: Desk, kind: str) -> None:
    writer, reader = desk.scene.writer, desk.scene.reader
    record = _created(desk, writer, kind)
    path = f"/v1/subscriptions/{record['header']['id']}"
    assert reader.browser.get(path).status_code == 404
    assert reader.browser.delete(path).status_code == 404
    assert writer.browser.get("/v1/subscriptions/not-a-uuid").status_code == 404
    github = desk.record(writer, "github", record_id=uuid7())
    assert (
        writer.browser.put(
            f"/v1/github-identities/{github['header']['id']}",
            json={"owner_id": writer.id, "record": github, "expected_version": 0},
        ).status_code
        == 200
    )
    assert writer.browser.get(f"/v1/subscriptions/{github['header']['id']}").status_code == 404
    # a subscription under the ID of another kind's record is an ID conflict
    clash = _record(desk, writer, kind=kind, record_id=github["header"]["id"])
    assert _put(writer, clash, 0).status_code == 409
    # a record of another owner, signed by that owner, is refused
    assert _put(writer, _record(desk, reader, kind=kind), 0).status_code == 401


@both_programs
def test_the_number_of_subscriptions_is_bounded(desk: Desk, kind: str) -> None:
    writer = desk.scene.writer
    with storing(desk.hub.pool) as connection:
        for _ in range(records.MAX_SUBSCRIPTIONS):
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, now(), now(), false)",
                (uuid7(), writer.id, kind, bytes(28), bytes(64)),
            )
    response = _put(writer, _record(desk, writer, kind=kind), 0)
    assert (response.status_code, response.json()) == (400, FULL[kind])
    # the limit is per program: the other one's next record is stored
    other = SECOND if kind == KIND else KIND
    assert _put(writer, _record(desk, writer, kind=other), 0).status_code == 200


FULL = {
    kind: {"error": "size_exceeded", "detail": {"reason": f"{program}_program_full"}}
    for kind, program in ((KIND, "first"), (SECOND, "second"))
}
"""The refusal names the program whose limit is reached."""
LIMIT = 200
"""The number of subscriptions a user may hold since 2026-12-04 (written out, so the test fails against the 40 of
before)."""
WEEK = "2026-12-08T09:00:00.000Z"
WINDOWS = [
    {"window": "five_hour", "used_percent": 12.5, "resets_at": "2026-12-04T15:00:00.000Z", "severity": None},
    {"window": "seven_day", "used_percent": 40.0, "resets_at": WEEK, "severity": None},
    {"window": "weekly:opus", "used_percent": 3.0, "resets_at": WEEK, "severity": None},
    {"window": "weekly:claude-fable-5-2", "used_percent": 61.0, "resets_at": WEEK, "severity": None},
]


def _bulk(desk: Desk, owner: Actor, count: int) -> None:
    """`count` further records of `owner` stored directly, an hour before the hub's time (the write path is the one of
    the record after them)."""
    earlier = desk.hub.clock() - timedelta(hours=1)
    with storing(desk.hub.pool) as connection:
        for _ in range(count):
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, %s, false)",
                (uuid7(), owner.id, KIND, bytes(28), bytes(64), earlier, earlier),
            )
    seen(desk.hub)


def test_a_user_holds_two_hundred_subscriptions_and_the_next_one_is_refused(desk: Desk) -> None:
    """2026-12-04: up to 200 subscriptions per user, end to end - added (the 200th through the write path), listed to
    the owner and to an eligible device, measured (each with its reading and state) and in the usage overview; the
    201st is `size_exceeded`. The answers are checked against their contracts (`maxItems`)."""
    writer, device = desk.scene.writer, desk.scene.device
    _bulk(desk, writer, LIMIT - 1)
    last = _record(desk, writer)
    response = _put(writer, last, 0)
    assert response.status_code == 200, response.text
    seen(desk.hub)
    listed = writer.browser.get("/v1/me/subscriptions").json()["subscriptions"]
    assert len(listed) == LIMIT
    assert listed[0]["id"] == last["header"]["id"]  # newest change first
    devices = desk.client(device).get("/v1/device/subscriptions", params={"owner_id": writer.id})
    assert devices.status_code == 200, devices.text
    assert len(devices.json()["subscriptions"]) == LIMIT
    signed = {item["id"]: item["sig"] for item in devices.json()["subscriptions"]}
    assert signed[last["header"]["id"]] == last["sig"]
    # every one measured: its reading and the hub's state in the list, each one in the usage overview
    at = desk.hub.clock()
    with storing(desk.hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
            " SELECT id, owner_id, %s, false, %s, %s FROM hub.credential WHERE owner_id = %s AND kind = %s",
            (Jsonb(WINDOWS), at, device.id, writer.id, KIND),
        )
    measured = writer.browser.get("/v1/me/subscriptions").json()["subscriptions"]
    assert [item["reading"]["windows"] for item in measured] == [WINDOWS] * LIMIT
    assert all(item["state"]["usable"] is True for item in measured)
    usage = writer.browser.get("/v1/me/subscriptions/usage", params={"period": "week"})
    assert usage.status_code == 200, usage.text
    assert {item["subscription_id"] for item in usage.json()["subscriptions"]} == {item["id"] for item in listed}
    # the 201st is refused, and nothing of it is stored
    refused = _put(writer, _record(desk, writer), 0)
    assert (refused.status_code, refused.json()) == (400, FULL[KIND])
    assert desk.world.rows("SELECT count(*) FROM hub.credential WHERE owner_id = %s", writer.id) == [(LIMIT,)]
    # another user's limit is their own
    assert _put(desk.scene.reader, _record(desk, desk.scene.reader), 0).status_code == 200


@both_programs
def test_delete_removes_a_further_or_the_primary_record_and_notices_the_devices(desk: Desk, kind: str) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    legacy = desk.record(writer, kind)
    assert desk.put(writer, legacy, 0).status_code == 200
    further = _created(desk, writer, kind)
    client = desk.client(device)
    assert len(_held(client, writer, kind)) == 2
    assert _changed(client) == []
    assert writer.browser.delete(f"/v1/subscriptions/{further['header']['id']}").json() == {"kind": kind}
    assert _changed(client) == [writer.id]
    assert writer.browser.delete(f"/v1/subscriptions/{legacy['header']['id']}").status_code == 200
    assert writer.browser.get(f"/v1/me/credentials/{kind}").status_code == 404
    # no record left, so no address of one either (ADR-1892 section 6c)
    empty: dict[str, list[object]] = {"subscriptions": [], "shared": [], "own_addresses": []}
    assert writer.browser.get("/v1/me/subscriptions").json() == empty
    assert [row[5]["kind"] for row in desk.audit("credential.delete")] == [kind, kind]


@both_programs
def test_an_eligible_device_lists_and_reads_and_clears_its_notice(desk: Desk, kind: str) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    record = _created(desk, writer, kind)
    client = desk.client(device)
    assert _changed(client) == [writer.id]
    got = client.get(f"/v1/device/subscriptions/{record['header']['id']}")
    assert got.json() == {"owner_id": writer.id, "primary": False, "record": record}
    assert _changed(client) == [writer.id]  # one record read leaves the notice
    listed = _held(client, writer, kind)
    assert [(item["id"], item["provider"]) for item in listed] == [(record["header"]["id"], PROVIDERS[kind])]
    assert _changed(client) == []
    stranger = desk.client(desk.stranger_device())
    assert stranger.get(f"/v1/device/subscriptions/{record['header']['id']}").status_code == 404
    assert stranger.get("/v1/device/subscriptions", params={"owner_id": writer.id}).status_code == 404
    assert client.get(f"/v1/device/subscriptions/{uuid7()}").status_code == 404


@both_programs
def test_a_device_writes_while_answering_the_owners_login(desk: Desk, kind: str) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    client = desk.client(device)
    record = desk.record(writer, kind, record_id=uuid7(), author=device)
    request_id = _login(desk, writer, device, kind, record["header"]["id"])
    response = _device_put(client, writer, record, 0, request_id)
    assert response.json() == {"version": 1}
    stored = writer.browser.get(f"/v1/subscriptions/{record['header']['id']}").json()
    assert stored["primary"] is False
    assert desk.audit("credential.put")[-1][:3] == ("device", desk.uuid(device), desk.uuid(device))
    # not for another kind of request, not for the primary record, not for an ineligible device
    other = _request(desk, writer, device, "github.connect")
    assert _device_put(client, writer, desk.record(writer, kind, author=device), 0, other).status_code == 403
    legacy = desk.record(writer, kind)
    assert desk.put(writer, legacy, 0).status_code == 200
    replaced = desk.record(writer, kind, record_id=legacy["header"]["id"], version=2, author=device)
    asked = _login(desk, writer, device, kind, legacy["header"]["id"])
    assert _device_put(client, writer, replaced, 1, asked).status_code == 403
    stranger = desk.stranger_device()
    foreign = desk.record(writer, kind, author=stranger)
    login = _login(desk, writer, device, kind, foreign["header"]["id"])
    assert _device_put(desk.client(stranger), writer, foreign, 0, login).status_code == 403
    assert (
        client.put(
            "/v1/device/subscriptions/x", json={"owner_id": writer.id, "record": record, "expected_version": 1}
        ).status_code
        == 403
    )


@both_programs
def test_a_login_never_brings_back_a_removed_record(desk: Desk, kind: str) -> None:
    """The owner removes a further record while a login of it is open: the device's write of that login stores nothing,
    whatever version it names, and a login of an ID nobody used still creates its record."""
    writer, device = desk.scene.writer, desk.scene.device
    record_id = _created(desk, writer, kind)["header"]["id"]
    request_id = _login(desk, writer, device, kind, record_id)
    client = desk.client(device)
    assert writer.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 200
    for version in (1, 2):
        late = _record(desk, writer, kind=kind, record_id=record_id, version=version, author=device)
        refused = _device_put(client, writer, late, version - 1, request_id)
        assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    assert _held(client, writer, kind) == []
    other = str(uuid7())
    fresh = _record(desk, writer, kind=kind, record_id=other, author=device)
    stored = _device_put(client, writer, fresh, 0, _login(desk, writer, device, kind, other))
    assert stored.status_code == 200, stored.text
    assert [item["id"] for item in _held(client, writer, kind)] == [other]


@both_programs
def test_a_device_reseals_a_record_under_an_older_epoch_only(desk: Desk, kind: str) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    client = desk.client(device)
    record = _created(desk, writer, kind)
    resealed = desk.record(writer, kind, record_id=record["header"]["id"], version=2, epoch=1, author=device)
    # the stored record is under the current epoch: nothing to re-seal
    assert _device_put(client, writer, resealed, 1, None).status_code == 403
    desk.ck(writer, 2)
    stale = _device_put(client, writer, resealed, 1, None)  # still under epoch 1
    assert (stale.status_code, stale.json()) == (400, {"error": "epoch_stale"})
    current = desk.record(writer, kind, record_id=record["header"]["id"], version=2, epoch=2, author=device)
    assert _device_put(client, writer, current, 1, None).json() == {"version": 2}
    # now it is under the current epoch and written by the device itself, which may write it again (it finishes its
    # renewal, ADR-092 section 2); an unknown or primary record is never re-sealed
    later = desk.record(writer, kind, record_id=record["header"]["id"], version=3, epoch=2, author=device)
    assert _device_put(client, writer, later, 2, None).json() == {"version": 3}
    assert _device_put(client, writer, desk.record(writer, kind, epoch=2, author=device), 0, None).status_code == 403
    legacy = desk.record(writer, kind, epoch=2)
    assert desk.put(writer, legacy, 0).status_code == 200
    desk.ck(writer, 3)
    primary = desk.record(writer, kind, record_id=legacy["header"]["id"], version=2, epoch=3, author=device)
    assert _device_put(client, writer, primary, 1, None).status_code == 403
    # a reseal names the record's owner
    assert _device_put(client, desk.scene.reader, current, 2, None).status_code == 403


def _online(desk: Desk, device: Actor) -> None:
    now = desk.hub.clock()
    desk.world.rows(
        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
        " VALUES (%s, 'test', %s, %s) ON CONFLICT (device_id) DO UPDATE SET connected_at = EXCLUDED.connected_at,"
        " last_heartbeat_at = EXCLUDED.last_heartbeat_at, disconnected_at = NULL RETURNING device_id",
        device.id,
        now,
        now,
    )


def _offline(desk: Desk, device: Actor) -> None:
    """The device's connection ends: the hub keeps the row with its last contact time (agent_hub.stream.presence)."""
    desk.world.rows(
        "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s RETURNING device_id",
        desk.hub.clock(),
        device.id,
    )


@both_programs
def test_the_measuring_device_renews_a_further_subscription(desk: Desk, kind: str) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    client = desk.client(device)
    record = _created(desk, writer, kind)  # written by the owner, under the current epoch
    record_id = record["header"]["id"]
    renewed = desk.record(writer, kind, record_id=record_id, version=2, author=device)
    # not while the device does not measure the owner (it is offline)
    assert _device_put(client, writer, renewed, 1, None).status_code == 403
    _online(desk, device)
    response = _device_put(client, writer, renewed, 1, None)
    assert response.json() == {"version": 2}, response.text
    assert _changed(client) == [writer.id]
    # a stale renewal loses against a newer version; the primary record is never renewed
    assert _device_put(client, writer, renewed, 1, None).json() == {"version": 2}  # a repeated write: idempotent
    stale = desk.record(writer, kind, record_id=record_id, version=2, author=device)
    assert _device_put(client, writer, stale, 1, None).json()["error"] == "version_conflict"
    legacy = desk.record(writer, kind)
    assert desk.put(writer, legacy, 0).status_code == 200
    primary = desk.record(writer, kind, record_id=legacy["header"]["id"], version=2, author=device)
    assert _device_put(client, writer, primary, 1, None).status_code == 403
    # once the owner wrote the newest version, a device that no longer measures the owner may not write it; the
    # device that wrote the stored version may (it finishes its renewal)
    by_owner = desk.record(writer, kind, record_id=record_id, version=3)
    assert _put(writer, by_owner, 2).json() == {"version": 3}
    _offline(desk, device)
    late = desk.record(writer, kind, record_id=record_id, version=4, author=device)
    assert _device_put(client, writer, late, 3, None).status_code == 403
    _online(desk, device)
    assert _device_put(client, writer, late, 3, None).json() == {"version": 4}
    _offline(desk, device)
    again = desk.record(writer, kind, record_id=record_id, version=5, author=device)
    assert _device_put(client, writer, again, 4, None).json() == {"version": 5}


@both_programs
def test_a_committed_record_write_announces_its_candidate_lists_and_a_refused_one_nothing(
    desk: Desk, monkeypatch: Any, kind: str
) -> None:
    """ADR-1963 section 2 (option (b) of the coordinating session, 2026-12-22): `PUT /v1/subscriptions/{id}` of a
    user's record, `PUT /v1/device/subscriptions/{id}` and `DELETE /v1/subscriptions/{id}` announce, after their
    commit, the prepared candidate lists that hold the record (`candidate_rows.moved`, `record`), which the worker
    builds after the answer; a refused write announces nothing. A user's record moves no other record's list (no
    `owner`)."""
    moved: list[dict[str, Any]] = []
    monkeypatch.setattr(candidate_rows, "moved", lambda **ids: moved.append(ids))
    writer, device = desk.scene.writer, desk.scene.device
    record = _created(desk, writer, kind)
    record_id = UUID(str(record["header"]["id"]))
    assert moved == [{"record": record_id}]
    # a version that is stored already: refused, nothing announced
    assert _put(writer, _record(desk, writer, kind=kind, record_id=str(record_id), version=1), 0).status_code == 409
    assert moved == [{"record": record_id}]
    # a new version from a device (a renewal of its token)
    request = _login(desk, writer, device, kind, str(record_id))
    newer = _record(desk, writer, kind=kind, record_id=str(record_id), version=2, author=device)
    assert _device_put(desk.client(device), writer, newer, 1, request).status_code == 200
    assert moved == [{"record": record_id}] * 2
    # an unknown record cannot be removed: nothing announced
    assert writer.browser.delete(f"/v1/subscriptions/{uuid7()}").status_code == 404
    assert moved == [{"record": record_id}] * 2
    assert writer.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 200
    assert moved == [{"record": record_id}] * 3


@both_programs
def test_a_removal_and_a_write_of_one_state_alone_leave_every_other_state(desk: Desk, kind: str) -> None:
    """`version` and `sig` of the removal and `expected_sig` of the write: a login written since the caller read the
    record, and one created again under its ID with the same version, stay as they are."""
    writer = desk.scene.writer
    first = _created(desk, writer, kind)
    record_id = str(first["header"]["id"])
    path = f"/v1/subscriptions/{record_id}"
    newer = _record(desk, writer, kind=kind, record_id=record_id, version=2)
    assert _put(writer, newer, 1).json() == {"version": 2}

    def removal(version: object, sig: str) -> Any:
        return writer.browser.delete(path, params={"version": str(version), "sig": sig})

    conflict = {"error": "version_conflict", "detail": {"expected": 2}}
    for refusal in (removal(1, first["sig"]), removal(2, first["sig"]), removal(1, newer["sig"])):
        assert (refusal.status_code, refusal.json()) == (409, conflict)
    third = _record(desk, writer, kind=kind, record_id=record_id, version=3)

    def written(sig: str) -> Any:
        return writer.browser.put(path, json={"record": third, "expected_version": 2, "expected_sig": sig})

    late = written(first["sig"])
    assert (late.status_code, late.json()) == (409, conflict)
    assert writer.browser.get(path).json()["record"] == newer
    # half of a state, and one out of form
    halves: list[tuple[dict[str, str], str]] = [
        ({"version": "2"}, "/sig"),
        ({"sig": newer["sig"]}, "/version"),
        ({"version": "x", "sig": newer["sig"]}, "/version"),
    ]
    for wrong, pointer in halves:
        refusal = writer.browser.delete(path, params=wrong, extensions=INVALID)
        assert (refusal.status_code, refusal.json()["detail"]["pointers"]) == (400, [pointer])
    assert written(newer["sig"]).json() == {"version": 3}
    assert removal(3, third["sig"]).json() == {"kind": kind}
    assert removal(3, third["sig"]).status_code == 404


@both_programs
def test_a_signature_without_a_stored_record_is_a_conflict(desk: Desk, kind: str) -> None:
    """The record the caller opened is gone: `expected_sig` at version 0 creates nothing in its place, at the endpoint
    of every record and at the one of the primary record."""
    writer = desk.scene.writer
    gone = _record(desk, writer, kind=kind)
    record = _record(desk, writer, kind=kind)
    for path in (f"/v1/subscriptions/{record['header']['id']}", f"/v1/me/credentials/{kind}"):
        sent = {"record": record, "expected_version": 0, "expected_sig": gone["sig"]}
        late = writer.browser.put(path, json=sent)
        assert (late.status_code, late.json()) == (409, {"error": "version_conflict", "detail": {"expected": 0}})
        assert writer.browser.get(path).status_code == 404


@both_programs
def test_a_write_of_the_primary_record_replaces_only_the_one_it_read(desk: Desk, kind: str) -> None:
    """`PUT /v1/me/credentials/{kind}`: the record deleted and created again under its ID and version stays."""
    writer = desk.scene.writer
    former, stored = desk.record(writer, kind), desk.record(writer, kind)
    path = f"/v1/me/credentials/{kind}"
    assert writer.browser.put(path, json={"record": stored, "expected_version": 0}).status_code == 200
    newer = _record(desk, writer, kind=kind, record_id=stored["header"]["id"], version=2)

    def written(sig: str) -> Any:
        return writer.browser.put(path, json={"record": newer, "expected_version": 1, "expected_sig": sig})

    late = written(former["sig"])
    assert (late.status_code, late.json()) == (409, {"error": "version_conflict", "detail": {"expected": 1}})
    assert writer.browser.get(path).json() == {"record": stored}
    assert written(stored["sig"]).json() == {"version": 2}


@both_programs
@pytest.mark.parametrize("primary", [False, True])
def test_a_login_of_a_device_replaces_only_the_record_it_began_with(desk: Desk, kind: str, primary: bool) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    former = _record(desk, writer, kind=kind)
    if primary:
        stored = desk.record(writer, kind)
        assert desk.put(writer, stored, 0).status_code == 200
    else:
        stored = _created(desk, writer, kind)
    record_id = str(stored["header"]["id"])
    request = _login(desk, writer, device, kind, record_id)
    newer = _record(desk, writer, kind=kind, record_id=record_id, version=2, author=device)

    def written(sig: str) -> Any:
        body: Json = {"record": newer, "expected_version": 1, "expected_sig": sig, "request_id": request}
        if primary:
            return desk.client(device).put(f"/v1/device/credentials/{writer.id}/{kind}", json=body)
        return desk.client(device).put(f"/v1/device/subscriptions/{record_id}", json={**body, "owner_id": writer.id})

    late = written(former["sig"])
    assert (late.status_code, late.json()) == (409, {"error": "version_conflict", "detail": {"expected": 1}})
    assert writer.browser.get(f"/v1/subscriptions/{record_id}").json()["record"] == stored
    assert written(stored["sig"]).json() == {"version": 2}


@both_programs
def test_a_write_and_a_removal_hold_only_while_the_compared_record_is_the_same(desk: Desk, kind: str) -> None:
    """One account, one record: the record this one was compared with changed, went or is another owner's, so neither
    the write nor the removal happens."""
    writer = desk.scene.writer
    ours, other = _created(desk, writer, kind), _created(desk, writer, kind)
    foreign = _created(desk, desk.scene.admin, kind)
    path = f"/v1/subscriptions/{ours['header']['id']}"
    newer = _record(desk, writer, kind=kind, record_id=ours["header"]["id"], version=2)

    def state(record: Json) -> Json:
        return {"id": record["header"]["id"], "version": record["header"]["version"], "sig": record["sig"]}

    def written(compared: Json) -> Any:
        sent = {"record": newer, "expected_version": 1, "expected_sig": ours["sig"], "compared": compared}
        return writer.browser.put(path, json=sent)

    def removal(record: Json, compared: Json) -> Any:
        own = {name: str(value) for name, value in state(record).items() if name != "id"}
        named = {f"compared_{name}": str(value) for name, value in compared.items()}
        return writer.browser.delete(path, params={**own, **named})

    wrong = [{**state(other), "version": 2}, {**state(other), "sig": ours["sig"]}]
    for compared in (*wrong, {**state(other), "id": str(uuid7())}, state(foreign)):
        conflict = {"error": "version_conflict", "detail": {"compared": compared["id"]}}
        for refusal in (written(compared), removal(ours, compared)):
            assert (refusal.status_code, refusal.json()) == (409, conflict)
    assert writer.browser.get(path).json()["record"] == ours
    # a part of the state, and one without the state of the record itself
    whole = {f"compared_{name}": str(value) for name, value in state(other).items()}
    own = {"version": "1", "sig": ours["sig"]}
    for params in (whole, {**own, "compared_id": whole["compared_id"]}):
        refusal = writer.browser.delete(path, params=params)
        assert (refusal.status_code, refusal.json()["detail"]["pointers"]) == (400, ["/compared_id"])
    assert written(state(other)).json() == {"version": 2}
    assert removal(newer, state(other)).json() == {"kind": kind}


def _hidden(desk: Desk, owner: Actor) -> None:
    """Two records no list shows, beside the ones stored so far: one whose login never completed and one without an
    outcome of its first measurement; the ones from before get an outcome (`seen`)."""
    broken, now = _created(desk, owner), desk.hub.clock()
    seen(desk.hub)
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, record_version, since, fetched_at,"
            " device_id) VALUES (%s, %s, 'login_incomplete', 1, %s, %s, %s)",
            (broken["header"]["id"], owner.id, now, now, desk.scene.device.id),
        )
    _created(desk, owner)


def test_the_own_subscriptions_are_read_by_pages(desk: Desk) -> None:
    """No page holds or counts a record no list shows (`_hidden`)."""
    writer, path = desk.scene.writer, "/v1/me/subscriptions"
    assert desk.put(writer, desk.record(writer, KIND), 0).status_code == 200
    for _ in range(3):
        _created(desk, writer)
    _hidden(desk, writer)
    whole = writer.browser.get(path).json()
    listed = whole["subscriptions"]
    assert (len(listed), "subscriptions_total" in whole) == (4, False)
    cut = writer.browser.get(path, params={"limit": "2"}).json()
    assert cut == {**whole, "subscriptions": listed[:2], "subscriptions_total": 4, "shared_total": 0, "groups": []}
    for limit in (1, 3, 4):
        assert walk(writer.browser, path, "subscriptions", limit=limit, part="subscriptions") == (listed, {4})
    assert refused(writer.browser, path, part="usage") == ["/part"]
    assert refused(writer.browser, path, before="x") == ["/before"]


def test_the_own_subscriptions_are_chosen_and_ordered(desk: Desk) -> None:
    """`need`, `state` and `sort` over every own record a list shows (`_hidden`); the page names the addresses of its
    rows alone, an answer with `limit` those of every own record."""
    writer, path = desk.scene.writer, "/v1/me/subscriptions"
    for _ in range(4):
        _created(desk, writer)
    _hidden(desk, writer)
    made = [str(row["id"]) for row in writer.browser.get(path).json()["subscriptions"]]  # newest change first
    newest, idle, renewing, waiting = made
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        for record, blocker in ((waiting, "manual"), (renewing, None)):
            connection.execute(
                "INSERT INTO hub.subscription_need"
                " (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
                " VALUES (%s, %s, 'token_expired', %s, %s, %s, %s)",
                (record, writer.id, blocker, now, now, desk.scene.device.id),
            )
    part = {"part": "subscriptions"}

    def listed(limit: int, **asked: str) -> list[str]:
        rows, totals = walk(writer.browser, path, "subscriptions", limit=limit, **part, **asked)
        assert totals == {len(rows)}
        return [str(row["id"]) for row in rows]

    for limit in (1, 3, 4):
        assert listed(limit, sort="attention") == [waiting, renewing, newest, idle]
        assert listed(limit, sort="created") == made
        assert listed(limit, need="1") == [renewing, waiting]
        assert listed(limit, state="unknown") == made
        assert listed(limit, state="usable") == listed(limit, provider="openai") == []
    page = writer.browser.get(path, params={**part, "limit": "1", "sort": "attention"}).json()
    assert [row["id"] for row in page["own_addresses"]] == [waiting]
    cut = writer.browser.get(path, params={"limit": "1", "need": "1"}).json()
    assert ([row["id"] for row in cut["subscriptions"]], cut["subscriptions_total"]) == ([renewing], 2)
    assert len(cut["own_addresses"]) == 6


def test_a_choice_of_own_subscriptions_names_its_wrong_parameter(desk: Desk) -> None:
    browser, path = desk.scene.writer.browser, "/v1/me/subscriptions"
    assert refused(browser, path, need="1") == ["/need"]
    assert refused(browser, path, sort="created") == ["/sort"]
    assert refused(browser, path, provider="claude") == ["/provider"]
    assert refused(browser, path, via="pool") == ["/via"]
    assert refused(browser, path, limit="1", need="0") == ["/need"]
    assert refused(browser, path, limit="1", state="blocked") == ["/state"]
    assert refused(browser, path, limit="1", sort="waiting") == ["/sort"]
    assert refused(browser, path, limit="1", via="everybody") == ["/via"]
    assert refused(browser, path, part="shared", need="1") == ["/part"]
    assert refused(browser, path, part="subscriptions", via="pool") == ["/via"]


@pytest.fixture
def bound(desk: Desk) -> Iterator[None]:
    """The configuration a placed session's access decision needs, bound."""
    settings.bind(desk.hub.config)
    yield
    settings.unbind()


def test_a_session_pinned_to_the_second_program_keeps_its_order_through_every_occasion(desk: Desk, bound: None) -> None:
    """After each of these writes the hub decides the access of the owner's live sessions again: the owner's settings,
    the task's consent and model, and a further subscription of the first program stored by the owner, stored by a
    device and removed. A session pinned to the second program's family stays live on the owner's own subscription of
    that family, on the order its runner carried out, through all of them."""
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, desk.record(writer, f"{FAMILY}_subscription"), 0).status_code == 200
    session = place(desk.hub, desk.scene, "subscription")
    [(task,)] = desk.world.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)

    def order() -> list[tuple[Any, ...]]:
        return desk.world.rows(
            "SELECT a.seq, a.kind, a.source, a.applied FROM hub.session s JOIN hub.session_access a"
            " ON a.session_id = s.id WHERE s.id = %s AND s.state NOT IN ('stopped', 'failed')",
            session,
        )

    placed = order()
    assert [row[1:] for row in placed] == [("subscription", "own", True)]
    request_id = _request(desk, writer, device)
    further = _created(desk, writer)
    key = further["header"]["id"]
    assert order() == placed
    chosen = {
        "model_access": "auto",
        "model_id": None,
        "locale": "en",
        "fallback": {"own_to_dfx": True, "operator_to_platform": False},
    }
    model = {"model_id": programs.FAMILY_DEFAULTS[FAMILY]}
    by_owner = _record(desk, writer, record_id=key, version=2)
    by_device = _record(desk, writer, record_id=key, version=3, author=device)
    occasions: dict[str, Callable[[], Any]] = {
        "the settings": lambda: writer.browser.put("/v1/me/settings", json=chosen),
        "the consent": lambda: writer.browser.post(f"/v1/tasks/{task}/model-consent", json={}),
        "the model": lambda: writer.browser.put(f"/v1/tasks/{task}/model", json=model),
        "stored by the owner": lambda: _put(writer, by_owner, 1),
        "stored by a device": lambda: _device_put(desk.client(device), writer, by_device, 2, request_id),
        "removed": lambda: writer.browser.delete(f"/v1/subscriptions/{key}"),
    }
    for name, occasion in occasions.items():
        response = occasion()
        assert response.status_code == 200, (name, response.text)
        assert order() == placed, name
