"""U-HUB-credentials (R-4.2, R-4.3, R-9.1): the browser's own credential records (03-api.md section 4.8).

Create, read, update with versions and conflicts, idempotent retries, header and signature checks, the epoch rule,
hard deletion with notices and `credentials` hints to every eligible device.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

from agent_hub.crypto.encoding import b64u_decode
from agent_hub.requests.store import CREDENTIAL_KINDS
from agent_hub.sessions import model_retry
from agent_hub.stream.publish import Audience, MemoryPublisher
from agent_hub.subscription_kinds import API_KEY_KINDS, SUBSCRIPTION_KINDS, SUBSCRIPTIONS
from agent_hub.subscriptions.reported import by_owner
from tests.platform.hub.credentials.support import Desk, database_dump
from tests.platform.hub.credentials.test_device import _device_put, _request, program_device
from tests.platform.kind_cases import body_of, each_kind

NO_CONTRACT = {"contract": False}


def _hints(published: MemoryPublisher, frame: str = "credentials") -> list[tuple[str, dict[str, Any]]]:
    return [(str(item.audience.id), dict(item.data)) for item in published.items() if item.frame == frame]


AUDITED_KINDS = ("github", *sorted(API_KEY_KINDS), *sorted(SUBSCRIPTION_KINDS))
"""Kinds whose write and delete are checked for the audit detail (kind, version and owner only - never the record) and
for a hard delete: the model-access records of every registered provider (ADR-3383), which have the same protection."""


@pytest.mark.parametrize("kind", AUDITED_KINDS)
def test_create_read_list_and_audit(desk: Desk, published: MemoryPublisher, kind: str) -> None:
    writer = desk.scene.writer
    record = desk.record(writer, kind)
    response = desk.put(writer, record, 0)
    assert response.status_code == 200, response.text
    assert response.json() == {"version": 1}
    got = writer.browser.get(f"/v1/me/credentials/{kind}")
    assert got.status_code == 200
    assert got.json() == {"record": record}
    listed = writer.browser.get("/v1/me/credentials").json()
    assert listed == {
        "credentials": [{"kind": kind, "version": 1, "epoch": 1, "updated_at": "2026-11-21T12:00:00.123Z"}]
    }
    [(actor_kind, actor_id, device_id, target_kind, target_id, detail)] = desk.audit("credential.put")
    assert (actor_kind, str(actor_id), device_id, target_kind) == ("user", writer.id, None, "credential")
    assert target_id == record["header"]["id"]
    assert detail == {"kind": kind, "version": 1, "owner_kind": "user"}
    devices = sorted([desk.scene.device.id, desk.scene.other_device.id])
    assert sorted(_hints(published)) == [(device, {"owner_id": writer.id}) for device in devices]
    notices = desk.world.rows("SELECT device_id::text, owner_id::text FROM hub.credential_notice ORDER BY device_id")
    assert notices == [(device, writer.id) for device in devices]
    assert all(item.audience == Audience("device", item.audience.id) for item in published.items())


def test_update_needs_the_expected_version_and_keeps_the_id(desk: Desk) -> None:
    writer = desk.scene.writer
    first = desk.record(writer)
    assert desk.put(writer, first, 0).status_code == 200
    second = desk.record(writer, version=2, record_id=first["header"]["id"])
    assert desk.put(writer, second, 1).json() == {"version": 2}
    [(record_id, version, epoch, header_text, ct, sig)] = desk.stored(writer)
    assert (str(record_id), version, epoch) == (first["header"]["id"], 2, 1)
    assert json.loads(header_text) == second["header"]
    assert bytes(ct) == b64u_decode(second["ct"])
    assert bytes(sig) == b64u_decode(second["sig"])
    third = desk.record(writer, version=3)
    refused = desk.put(writer, third, 2)
    assert refused.status_code == 400
    assert refused.json() == {"error": "request_invalid", "detail": {"pointers": ["/record/header/id"]}}


def test_version_conflicts(desk: Desk) -> None:
    """Another version of the stored record is `409`; another record than the stored one is `400` at its ID whatever
    version the write expects, so no client asks again for it."""
    writer = desk.scene.writer
    first = desk.record(writer)
    assert desk.put(writer, first, 0).status_code == 200
    behind = desk.put(writer, desk.record(writer, record_id=first["header"]["id"], body={"changed": True}), 0)
    assert behind.status_code == 409
    assert behind.json() == {"error": "version_conflict", "detail": {"expected": 1}}
    for expected in (0, 1, 5):
        another = desk.put(writer, desk.record(writer, version=expected + 1), expected)
        assert another.status_code == 400
        assert another.json() == {"error": "request_invalid", "detail": {"pointers": ["/record/header/id"]}}
    ahead = desk.put(writer, desk.record(writer, version=6, record_id=first["header"]["id"]), 5)
    assert ahead.json() == {"error": "version_conflict", "detail": {"expected": 1}}
    missing = desk.put(desk.scene.reader, desk.record(desk.scene.reader, version=2), 1)
    assert missing.json() == {"error": "version_conflict", "detail": {"expected": 0}}


def test_an_identical_retry_returns_the_stored_version(desk: Desk) -> None:
    writer = desk.scene.writer
    record = desk.record(writer)
    assert desk.put(writer, record, 0).json() == {"version": 1}
    assert desk.put(writer, record, 0).json() == {"version": 1}
    assert len(desk.audit("credential.put")) == 1


@each_kind()
def test_only_a_stored_login_continues_the_waiting_tasks(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """A login the owner's device stores, and one the owner stores, continue the tasks that wait for an access once per
    version (ADR-079): a repeat of the stored bytes is answered with its version and continues nothing."""
    writer, device = desk.scene.writer, desk.scene.device
    continued: list[str] = []
    monkeypatch.setattr(model_retry, "after_credential", lambda _c, _owner, kind, *_rest: continued.append(kind))
    program_device(desk, device)
    [login] = [request for request, kinds in CREDENTIAL_KINDS.items() if subscription_kind in kinds]
    request_id = _request(desk, writer, device, login)
    body = body_of(subscription_kind)
    first = desk.record(writer, subscription_kind, author=device, body=body)
    for _ in range(2):
        assert _device_put(desk.client(device), writer, first, 0, request_id).json() == {"version": 1}
        assert continued == [subscription_kind]
    # the same content sealed again is a new version: a login stored again on purpose counts
    second = desk.record(writer, subscription_kind, version=2, record_id=first["header"]["id"], body=body)
    for _ in range(2):
        assert desk.put(writer, second, 1).json() == {"version": 2}
        assert continued == [subscription_kind, subscription_kind]


def test_the_version_must_follow_the_expected_version(desk: Desk) -> None:
    writer = desk.scene.writer
    response = desk.put(writer, desk.record(writer, version=2), 0)
    assert response.status_code == 400
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": ["/record/header/version"]}}


def test_header_must_name_owner_kind_and_author(desk: Desk) -> None:
    writer, reader = desk.scene.writer, desk.scene.reader
    foreign_owner = desk.record(writer, header={"owner": reader.id})
    assert desk.put(writer, foreign_owner, 0).json() == {"error": "header_invalid"}
    other_kind = desk.record(writer, "mailbox")
    assert desk.put(writer, other_kind, 0, kind="github").json() == {"error": "header_invalid"}
    other_author = desk.record(writer, author=reader)
    assert desk.put(writer, other_author, 0).status_code == 401
    named_other = desk.record(writer, header={"author": reader.id})
    assert desk.put(writer, named_other, 0).json() == {"error": "header_invalid"}
    assert desk.stored(writer) == []


def test_form_and_signature_refusals(desk: Desk) -> None:
    writer = desk.scene.writer
    record = desk.record(writer)
    broken = {"header": record["header"], "ct": record["ct"]}
    response = desk.put(writer, broken, 0, kind="github", extensions=NO_CONTRACT)
    assert response.status_code == 400
    assert response.json() == {"error": "header_invalid"}
    forged = dict(record, sig=desk.record(writer)["sig"])
    response = desk.put(writer, forged, 0)
    assert response.status_code == 401
    assert response.json() == {"error": "signature_invalid"}
    extra = writer.browser.put(
        "/v1/me/credentials/github",
        json={"record": record, "expected_version": 0, "extra": 1},
        extensions=NO_CONTRACT,
    )
    assert extra.status_code == 400
    negative = writer.browser.put(
        "/v1/me/credentials/github", json={"record": record, "expected_version": -1}, extensions=NO_CONTRACT
    )
    assert negative.status_code == 400


def test_the_epoch_must_be_the_current_ck_epoch(desk: Desk) -> None:
    writer = desk.scene.writer
    response = desk.put(writer, desk.record(writer, epoch=2), 0)
    assert response.status_code == 400
    assert response.json() == {"error": "epoch_stale"}
    newcomer = desk.world.user()
    no_ck = newcomer.browser.put(
        "/v1/me/credentials/github", json={"record": desk.record(newcomer), "expected_version": 0}
    )
    assert no_ck.json() == {"error": "epoch_stale"}


def test_a_new_record_with_a_used_id_is_an_id_conflict(desk: Desk) -> None:
    writer, reader = desk.scene.writer, desk.scene.reader
    first = desk.record(writer)
    assert desk.put(writer, first, 0).status_code == 200
    copy = desk.record(reader, record_id=first["header"]["id"])
    response = desk.put(reader, copy, 0)
    assert response.status_code == 409
    assert response.json() == {"error": "id_conflict"}


def test_unknown_kinds_and_missing_records(desk: Desk) -> None:
    writer = desk.scene.writer
    assert writer.browser.get("/v1/me/credentials/github").status_code == 404
    unknown = writer.browser.get("/v1/me/credentials/ssh", extensions=NO_CONTRACT)
    assert unknown.json() == {"error": "not_found"}
    assert writer.browser.get("/v1/me/credentials").json() == {"credentials": []}
    put = desk.put(writer, desk.record(writer), 0, kind="ssh", extensions=NO_CONTRACT)
    assert put.json() == {"error": "not_found"}
    assert writer.browser.delete("/v1/me/credentials/github").json() == {"error": "not_found"}


def test_an_unregistered_user_cannot_write(desk: Desk) -> None:
    user = desk.world.user(registered=False)
    response = user.browser.put("/v1/me/credentials/github", json={"record": desk.record(user), "expected_version": 0})
    assert response.status_code == 403
    assert user.browser.post(
        "/v1/me/credentials/rotate",
        json={"epoch": 1, "wraps": [desk.wrap(user, user, 1, user)], "records": []},
    ).json() == {"error": "forbidden"}


def test_list_is_newest_first(desk: Desk) -> None:
    writer = desk.scene.writer
    assert desk.put(writer, desk.record(writer, "github"), 0).status_code == 200
    desk.hub.clock.advance(1)
    assert desk.put(writer, desk.record(writer, "anthropic_api_key", body={"key": "k"}), 0).status_code == 200
    desk.hub.clock.advance(1)
    assert desk.put(writer, desk.record(writer, "mailbox"), 0).status_code == 200
    kinds = [item["kind"] for item in writer.browser.get("/v1/me/credentials").json()["credentials"]]
    assert kinds == ["mailbox", "anthropic_api_key", "github"]


@pytest.mark.parametrize("kind", AUDITED_KINDS)
def test_delete_is_hard_and_notifies_every_eligible_device(desk: Desk, published: MemoryPublisher, kind: str) -> None:
    writer = desk.scene.writer
    record = desk.record(writer, kind)
    assert desk.put(writer, record, 0).status_code == 200
    with desk.hub.pool.connection() as connection:
        connection.execute("DELETE FROM hub.credential_notice")
    published.clear()
    desk.hub.clock.advance(5)
    response = writer.browser.delete(f"/v1/me/credentials/{kind}")
    assert response.status_code == 200
    assert response.json() == {}
    assert desk.stored(writer, kind) == []
    assert writer.browser.get(f"/v1/me/credentials/{kind}").status_code == 404
    [(actor_kind, actor_id, _device, target_kind, target_id, detail)] = desk.audit("credential.delete")
    assert (actor_kind, str(actor_id), target_kind) == ("user", writer.id, "credential")
    assert target_id == record["header"]["id"]
    assert detail == {"kind": kind, "version": 1, "owner_kind": "user"}
    devices = sorted([desk.scene.device.id, desk.scene.other_device.id])
    assert sorted(_hints(published)) == [(device, {"owner_id": writer.id}) for device in devices]
    assert len(desk.world.rows("SELECT 1 FROM hub.credential_notice WHERE owner_id = %s", writer.id)) == 2
    # the sealed secret is gone from every table; rule E-66 keeps the rest of the record (its header and signature)
    # in `row_history` only, where no reader looks
    dump = "\n".join(database_dump(desk))
    assert b64u_decode(record["ct"]).hex() not in dump
    with desk.hub.pool.connection() as connection:
        [(kept, sel_kind, sel)] = connection.execute(
            "SELECT old_values, sel_kind, sel_id::text FROM hub.row_history WHERE table_name = 'credential'"
            " AND op = 'delete'"
        ).fetchall()
        live = "\n".join(str(row) for row in connection.execute("SELECT c::text FROM hub.credential c").fetchall())
    assert (kept["id"], kept["kind"], "ct" in kept, sel_kind, sel) == (target_id, kind, False, "user", writer.id)
    assert b64u_decode(record["sig"]).hex() in kept["sig"]
    assert b64u_decode(record["sig"]).hex() not in live
    assert writer.browser.delete(f"/v1/me/credentials/{kind}").status_code == 404


_FIRST, *_OTHERS = SUBSCRIPTIONS
PARITY: tuple[tuple[tuple[str, dict[str, Any]], tuple[str, dict[str, Any]]], ...] = tuple(
    pair
    for other in _OTHERS
    for pair in (
        ((_FIRST.api_key_kind, {"key": "k"}), (other.api_key_kind, {"key": "k"})),
        ((_FIRST.kind, body_of(_FIRST.kind)), (other.kind, body_of(other.kind))),
    )
)
"""The record kinds of the registry's first provider and of every other one of the same access kind (ADR-3383)."""


def _readers(desk: Desk, published: MemoryPublisher, kind: str, body: dict[str, Any], outsider: Any) -> tuple[Any, ...]:
    """Store the writer's record of `kind` and answer who learns of it and who reads it: the devices with a change
    notice and a `credentials` hint, each device's answer to `GET /v1/device/credentials` (the scene's two devices,
    eligible for the writer's `CK`, and `outsider`, a device of another organization) and whether the list names it."""
    writer = desk.scene.writer
    with desk.hub.pool.connection() as connection:
        connection.execute("DELETE FROM hub.credential_notice")
    published.clear()
    record = desk.record(writer, kind, body=body)
    assert desk.put(writer, record, 0).json() == {"version": 1}
    noticed = [
        str(row[0])
        for row in desk.world.rows(
            "SELECT device_id::text FROM hub.credential_notice WHERE owner_id = %s AND kind = %s ORDER BY device_id",
            writer.id,
            kind,
        )
    ]
    hinted = sorted(device for device, _data in _hints(published))
    devices = (desk.scene.device, desk.scene.other_device, outsider)
    reads = [desk.client(device).get(f"/v1/device/credentials/{writer.id}/{kind}").status_code for device in devices]
    listed = [item["kind"] for item in writer.browser.get("/v1/me/credentials").json()["credentials"]]
    return noticed, hinted, reads, kind in listed


def test_the_second_programs_records_have_exactly_the_first_programs_readers(
    desk: Desk, published: MemoryPublisher
) -> None:
    """The owner decision of 2026-12-14: the second agent program's API key and subscription login are records under
    the owner's `CK` like the first program's. The same devices get the change notice and the hint and read the record;
    every other device reads nothing - the reader set neither narrows nor widens."""
    outsider = desk.stranger_device()
    eligible = sorted([desk.scene.device.id, desk.scene.other_device.id])
    for first, second in PARITY:
        found = _readers(desk, published, *first, outsider)
        assert _readers(desk, published, *second, outsider) == found
        noticed, hinted, reads, listed = found
        assert noticed == hinted == eligible
        assert reads == [200, 200, 404]
        assert listed
    # a delete of the second program's record notices the same devices, as for every record
    published.clear()
    assert desk.scene.writer.browser.delete("/v1/me/credentials/openai_api_key").json() == {}
    assert sorted(device for device, _data in _hints(published)) == sorted(
        [desk.scene.device.id, desk.scene.other_device.id]
    )


def test_writes_of_a_user_without_eligible_devices_notify_nobody(desk: Desk, published: MemoryPublisher) -> None:
    stranger = desk.scene.stranger
    assert desk.put(stranger, desk.record(stranger), 0).status_code == 200
    assert _hints(published) == []
    assert desk.world.rows("SELECT 1 FROM hub.credential_notice WHERE owner_id = %s", stranger.id) == []
    assert uuid.UUID(stranger.id).version == 7


def test_an_organization_holds_a_primary_record_of_the_second_programs_subscription_only(desk: Desk) -> None:
    """`records.put_record` with `owner_kind` `org` (ADR-1882 as amended): only a kind of `ORG_PRIMARY_KINDS` - a
    first-program subscription of the organization is `403 forbidden` there, before anything is read or written (the
    device route checks the writer first; the guard stays as defence in depth)."""
    from agent_hub.credentials import records  # noqa: PLC0415
    from agent_hub.errors import HubError  # noqa: PLC0415

    org = uuid.UUID(desk.scene.org)
    author = records.Author(id=org, kind="device", sig_public=bytes(32))
    with desk.hub.pool.connection() as connection, connection.transaction():
        for kind in ("claude_subscription", "github", "anthropic_api_key"):
            with pytest.raises(HubError) as refused:
                records.put_record(
                    connection,
                    owner=org,
                    kind=kind,
                    record={},
                    expected_version=0,
                    author=author,
                    now=desk.hub.clock(),
                    root_key=desk.hub.config.platform_root_key,
                    owner_kind=records.ORG,
                )
            assert refused.value.code == "forbidden"
        assert records.primary_kind(records.ORG, "openai_subscription")
        assert records.primary_kind(records.USER, "claude_subscription")
        rows = connection.execute("SELECT count(*) FROM hub.credential WHERE owner_id = %s", (org,)).fetchone()
        assert rows == (0,)


@pytest.mark.parametrize("kind", sorted(SUBSCRIPTION_KINDS))
@pytest.mark.parametrize("refused", [False, True])
def test_a_new_primary_subscription_inherits_no_outcome(desk: Desk, kind: str, refused: bool) -> None:
    """ADR-1892 section 6d: the reading or the refusal its owner keeps is of the record before. A new version of the
    same record keeps it, and a program whose readings are kept with their records leaves it alone."""
    writer, device = desk.scene.writer, desk.scene.device
    first = desk.record(writer, kind)
    assert desk.put(writer, first, 0).status_code == 200
    with desk.hub.pool.connection() as connection, connection.transaction():
        now = desk.hub.clock()
        if refused:
            connection.execute(
                "INSERT INTO hub.quota_unreadable (owner_id, since, device_id) VALUES (%s, %s, %s)",
                (writer.id, now, device.id),
            )
        else:
            connection.execute(
                'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, fetched_at, device_id)'
                " VALUES (%s, 'seven_day', 12, %s, %s, %s)",
                (writer.id, now, now, device.id),
            )
    kept = f"SELECT count(*) FROM hub.{'quota_unreadable' if refused else 'quota_snapshot'}"
    second = desk.record(writer, kind, version=2, record_id=first["header"]["id"])
    assert desk.put(writer, second, 1).status_code == 200
    assert desk.world.rows(kept) == [(1,)]
    assert writer.browser.delete(f"/v1/me/credentials/{kind}").status_code == 200
    assert desk.put(writer, desk.record(writer, kind), 0).status_code == 200
    assert desk.world.rows(kept) == [(0 if by_owner(kind, True) else 1,)]
