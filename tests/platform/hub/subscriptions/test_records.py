"""U-HUB-subscriptions (ADR-090 sections 1 and 2, 03-api.md sections 4.8 and 6.1): several subscriptions of each agent
program per user, both by the same rules (owner orders of 2026-12-27, ADR-1882). Every record is written, read and
deleted through `/v1/subscriptions/{id}`, also the one a form without an ID means (no subscription is a primary one); a
device reads them when it is eligible for the owner's `CK` and writes them while answering the owner's `claude.login`,
to re-seal one under the owner's current epoch or to renew one (ADR-092 section 2: the device that measures the owner,
or the one that wrote the stored version)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.credentials import records
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.models import candidate_rows
from agent_hub.sessions import model_kinds, model_retry
from tests.platform.hub.conftest import SignedClient
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.walking import refused, walk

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
def test_every_record_is_an_equal_one_and_the_form_without_an_id_means_one_of_them(desk: Desk, kind: str) -> None:
    writer = desk.scene.writer
    legacy = desk.record(writer, kind)
    assert desk.put(writer, legacy, 0).status_code == 200
    first, second = _created(desk, writer, kind), _created(desk, writer, kind)
    # `primary` is what older clients read: the record a form without an ID means
    ids = [str(item["header"]["id"]) for item in (second, first, legacy)]
    listed = _held(desk.client(desk.scene.device), writer, kind)
    assert [(item["id"], item["primary"]) for item in listed] == list(zip(ids, (False, False, True), strict=True))
    shown = writer.browser.get("/v1/me/subscriptions?list=one").json()["subscriptions"]
    assert [(item["id"], item["primary"], item["own_use"], item["reading"]) for item in shown] == [
        (ids[0], False, False, None),
        (ids[1], False, False, None),
        (ids[2], True, True, None),
    ]
    assert (listed[0]["owner_id"], listed[0]["version"], listed[0]["epoch"]) == (writer.id, 1, 1)
    # every entry names its provider (ADR-1882 as amended on 2026-12-27)
    assert [item["provider"] for item in listed] == [PROVIDERS[kind]] * 3
    # the endpoints without an ID address the one record with the use for the owner's own sessions
    assert writer.browser.get(f"/v1/me/credentials/{kind}").json() == {"record": legacy}
    assert [item["kind"] for item in writer.browser.get("/v1/me/credentials").json()["credentials"]] == [kind]
    got = writer.browser.get(f"/v1/subscriptions/{first['header']['id']}")
    assert got.json() == {"owner_id": writer.id, "primary": False, "record": first}
    assert desk.audit("credential.put")[-1][5] == {"kind": kind, "version": 1, "owner_kind": "user"}
    # an update keeps the record, and the record of the form without an ID is written by its ID as well
    newer = _record(desk, writer, kind=kind, record_id=first["header"]["id"], version=2)
    assert _put(writer, newer, 1).json() == {"version": 2}
    again = _record(desk, writer, kind=kind, record_id=legacy["header"]["id"], version=2)
    assert _put(writer, again, 1).json() == {"version": 2}
    assert writer.browser.get(f"/v1/subscriptions/{legacy['header']['id']}").json()["primary"] is True
    assert writer.browser.get(f"/v1/me/credentials/{kind}").json() == {"record": again}


@both_programs
def test_the_form_without_an_id_creates_a_record_for_the_owners_own_sessions(desk: Desk, kind: str) -> None:
    writer = desk.scene.writer
    further = _created(desk, writer, kind)
    assert writer.browser.get(f"/v1/me/credentials/{kind}").status_code == 404
    legacy = desk.record(writer, kind)
    assert desk.put(writer, legacy, 0).status_code == 200
    rows = desk.world.rows(
        "SELECT credential_id::text, kind FROM hub.subscription_own_use WHERE owner_id = %s", writer.id
    )
    assert rows == [(legacy["header"]["id"], kind)]
    listed = writer.browser.get("/v1/me/subscriptions?list=one").json()["subscriptions"]
    assert {item["id"]: item["own_use"] for item in listed} == {
        further["header"]["id"]: False,
        legacy["header"]["id"]: True,
    }


def _use(owner: Actor, record: Json, expected: int, own: bool | None = None, **use: Any) -> Any:
    """`PUT /v1/subscriptions/{id}` with the use mirror of the record, `own` left out when None."""
    mirror: Json = {"pool": False, "orgs": [], **use}
    if own is not None:
        mirror["own"] = own
    return owner.browser.put(
        f"/v1/subscriptions/{record['header']['id']}",
        json={"record": record, "expected_version": expected, "use": mirror},
    )


def _own_use(owner: Actor) -> dict[str, tuple[bool, bool]]:
    """The records of the owner's list: whether each serves the owner's own sessions, and the field `primary`."""
    listed = owner.browser.get("/v1/me/subscriptions").json()["subscriptions"]
    return {item["id"]: (item["own_use"], item["primary"]) for item in listed}


def test_several_records_serve_the_owners_own_sessions_and_the_oldest_use_is_the_unnamed_one(desk: Desk) -> None:
    """`use.own` of a browser write begins and ends the use of a record for its owner's own sessions: several records
    may have it, a write that leaves it out changes nothing, and the forms without an ID mean the one that has it
    longest (then the lowest ID). A person without such a record has none there."""
    writer = desk.scene.writer
    first, second = _created(desk, writer), _created(desk, writer)
    one, two = str(first["header"]["id"]), str(second["header"]["id"])
    assert _own_use(writer) == {one: (False, False), two: (False, False)}
    assert _use(writer, _record(desk, writer, record_id=two, version=2), 1, own=True).json() == {"version": 2}
    assert _own_use(writer) == {one: (False, False), two: (True, True)}
    desk.hub.clock.advance(60)
    assert _use(writer, _record(desk, writer, record_id=one, version=2), 1, own=True).json() == {"version": 2}
    assert _own_use(writer) == {one: (True, False), two: (True, True)}
    unnamed = writer.browser.get(f"/v1/me/credentials/{KIND}").json()["record"]
    assert unnamed["header"]["id"] == two
    # an older client writes the use mirror without the field, and a write without a mirror changes no use either
    assert _use(writer, _record(desk, writer, record_id=two, version=3), 2).json() == {"version": 3}
    assert _put(writer, _record(desk, writer, record_id=one, version=3), 2).json() == {"version": 3}
    # the use given again keeps the time it is held since
    desk.hub.clock.advance(60)
    assert _use(writer, _record(desk, writer, record_id=two, version=4), 3, own=True).json() == {"version": 4}
    assert _own_use(writer) == {one: (True, False), two: (True, True)}
    # it ends: the forms without an ID mean the other record, and with the last one none
    assert _use(writer, _record(desk, writer, record_id=two, version=5), 4, own=False).json() == {"version": 5}
    assert _own_use(writer) == {one: (True, True), two: (False, False)}
    assert _use(writer, _record(desk, writer, record_id=one, version=4), 3, own=False).json() == {"version": 4}
    assert _own_use(writer) == {one: (False, False), two: (False, False)}
    assert writer.browser.get(f"/v1/me/credentials/{KIND}").status_code == 404


def test_the_removal_of_the_unnamed_record_leaves_the_next_one_with_the_use(desk: Desk) -> None:
    writer = desk.scene.writer
    legacy = desk.record(writer, KIND)
    assert desk.put(writer, legacy, 0).status_code == 200
    other = _created(desk, writer)
    other_id = str(other["header"]["id"])
    desk.hub.clock.advance(60)
    assert _use(writer, _record(desk, writer, record_id=other_id, version=2), 1, own=True).json() == {"version": 2}
    assert writer.browser.delete(f"/v1/subscriptions/{legacy['header']['id']}").json() == {"kind": KIND}
    assert _own_use(writer) == {other_id: (True, True)}
    # the removed record's use went with it
    assert desk.world.rows("SELECT credential_id::text FROM hub.subscription_own_use") == [(other_id,)]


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
def test_delete_removes_any_record_by_its_id_and_notices_the_devices(desk: Desk, kind: str) -> None:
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


def _continued(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The kinds of the writes that continue the owner's tasks without a model access from now on (ADR-079)."""
    found: list[str] = []
    monkeypatch.setattr(model_retry, "after_credential", lambda _c, _owner, kind, *_rest: found.append(kind))
    return found


@both_programs
def test_a_subscription_answers_a_failed_start_only_while_it_serves_the_owners_own_sessions(
    desk: Desk, kind: str
) -> None:
    writer = desk.scene.writer
    record = _created(desk, writer, kind)
    record_id = str(record["header"]["id"])

    def serves() -> bool:
        [(found,)] = desk.world.rows(f"SELECT {model_kinds.SERVES} FROM hub.credential c WHERE c.id = %s", record_id)
        return bool(found)

    def newer(version: int) -> Json:
        return _record(desk, writer, kind=kind, record_id=record_id, version=version)

    assert serves() is False  # stored for organizations or nobody yet
    assert _use(writer, newer(2), 1, own=True).json() == {"version": 2}
    assert serves() is True
    assert _use(writer, newer(3), 2, own=False).json() == {"version": 3}
    assert serves() is False
    key = desk.record(writer, "anthropic_api_key")
    assert desk.put(writer, key, 0).status_code == 200
    record_id = str(key["header"]["id"])
    assert serves() is True  # no subscription: it has no such use


@both_programs
def test_a_device_writes_while_answering_the_owners_login(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    client = desk.client(device)
    record = desk.record(writer, kind, record_id=uuid7(), author=device)
    request_id = _login(desk, writer, device, kind, record["header"]["id"])
    response = _device_put(client, writer, record, 0, request_id)
    assert response.json() == {"version": 1}
    stored = writer.browser.get(f"/v1/subscriptions/{record['header']['id']}").json()
    assert stored["primary"] is False
    assert desk.audit("credential.put")[-1][:3] == ("device", desk.uuid(device), desk.uuid(device))
    # not for another kind of request, not for an ineligible device
    other = _request(desk, writer, device, "github.connect")
    assert _device_put(client, writer, desk.record(writer, kind, author=device), 0, other).status_code == 403
    legacy = desk.record(writer, kind)
    assert desk.put(writer, legacy, 0).status_code == 200
    # the record a form without an ID means is logged in again by its ID like every other
    replaced = desk.record(writer, kind, record_id=legacy["header"]["id"], version=2, author=device)
    asked = _login(desk, writer, device, kind, legacy["header"]["id"])
    continued = _continued(monkeypatch)
    assert _device_put(client, writer, replaced, 1, asked).json() == {"version": 2}
    assert continued == [kind]  # a login: the owner's tasks that failed without a model access continue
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
    # renewal, ADR-092 section 2); an unknown record is never re-sealed
    later = desk.record(writer, kind, record_id=record["header"]["id"], version=3, epoch=2, author=device)
    assert _device_put(client, writer, later, 2, None).json() == {"version": 3}
    assert _device_put(client, writer, desk.record(writer, kind, epoch=2, author=device), 0, None).status_code == 403
    legacy = desk.record(writer, kind, epoch=2)
    assert desk.put(writer, legacy, 0).status_code == 200
    desk.ck(writer, 3)
    # the record a form without an ID means is re-sealed by the same rule
    again = desk.record(writer, kind, record_id=legacy["header"]["id"], version=2, epoch=3, author=device)
    assert _device_put(client, writer, again, 1, None).json() == {"version": 2}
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
def test_the_measuring_device_renews_a_further_subscription(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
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
    # a stale renewal loses against a newer version; the record a form without an ID means is renewed like every other
    assert _device_put(client, writer, renewed, 1, None).json() == {"version": 2}  # a repeated write: idempotent
    stale = desk.record(writer, kind, record_id=record_id, version=2, author=device)
    assert _device_put(client, writer, stale, 1, None).json()["error"] == "version_conflict"
    legacy = desk.record(writer, kind)
    assert desk.put(writer, legacy, 0).status_code == 200
    own = desk.record(writer, kind, record_id=legacy["header"]["id"], version=2, author=device)
    continued = _continued(monkeypatch)
    assert _device_put(client, writer, own, 1, None).json() == {"version": 2}
    assert continued == []  # a renewal is no login: no task that waits for an access gets an attempt for it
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


def test_the_own_subscriptions_are_read_by_pages(desk: Desk) -> None:
    writer, path = desk.scene.writer, "/v1/me/subscriptions"
    assert desk.put(writer, desk.record(writer, KIND), 0).status_code == 200
    for _ in range(3):
        _created(desk, writer)
    seen(desk.hub)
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
    """`need`, `state` and `sort` over every own record; the page names the addresses of its rows alone."""
    writer, path = desk.scene.writer, "/v1/me/subscriptions"
    for _ in range(4):
        _created(desk, writer)
    seen(desk.hub)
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
    assert len(cut["own_addresses"]) == 4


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
