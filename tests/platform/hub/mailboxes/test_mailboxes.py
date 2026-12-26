"""U-HUB-mailboxes (ADR-099 sections 2 and 3, 03-api.md sections 4.8 and 6.1): several mailboxes per user, written,
read and deleted through `/v1/mailboxes/{id}` (a user's first mailbox becomes primary, the mailbox of the automatic
login the endpoints from before keep addressing), the plaintext mirror of the release (`use {wgs}`, only workgroups
the owner has access to) and the device's read of the mailboxes released to a workgroup (only owners whose `CK` it
holds)."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.central import store as central
from agent_hub.credentials import records
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.ids import uuid7
from agent_hub.mailboxes import store
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor

KIND = "mailbox"


def _put(
    desk: Desk, owner: Actor, *, version: int = 1, record_id: str | None = None, checked: bool = True, **body: Any
) -> Any:
    record = desk.record(owner, KIND, record_id=record_id or uuid7(), version=version)
    return owner.browser.put(
        f"/v1/mailboxes/{record['header']['id']}",
        json={"record": record, "expected_version": version - 1, **body},
        extensions={"contract": checked},
    )


def _created(desk: Desk, owner: Actor, **body: Any) -> str:
    response = _put(desk, owner, **body)
    assert response.status_code == 200, response.text
    assert response.json() == {"version": 1}
    return str(response.request.url.path.rsplit("/", 1)[1])


def _mirror(desk: Desk, record_id: str) -> list[tuple[Any, ...]]:
    return desk.world.rows("SELECT wgs FROM hub.mailbox_use WHERE credential_id = %s", record_id)


def test_the_first_mailbox_is_primary_and_the_legacy_endpoint_reads_it(desk: Desk) -> None:
    writer = desk.scene.writer
    first = _created(desk, writer)
    second = _created(desk, writer, use={"wgs": [desk.scene.wg]})
    listed = writer.browser.get("/v1/me/mailboxes").json()["mailboxes"]
    assert [(item["id"], item["primary"], item["use"]) for item in listed] == [
        (second, False, {"wgs": [desk.scene.wg]}),
        (first, True, None),
    ]
    assert (listed[0]["owner_id"], listed[0]["version"], listed[0]["epoch"]) == (writer.id, 1, 1)
    legacy = writer.browser.get(f"/v1/me/credentials/{KIND}").json()["record"]
    assert legacy["header"]["id"] == first
    got = writer.browser.get(f"/v1/mailboxes/{second}").json()
    assert (got["owner_id"], got["primary"], got["record"]["header"]["id"]) == (writer.id, False, second)
    # the primary record is changed here too, and the mirror stays without `use`
    assert _put(desk, writer, version=2, record_id=first).json() == {"version": 2}
    assert _put(desk, writer, version=2, record_id=second).json() == {"version": 2}
    assert _mirror(desk, second) == [([desk.scene.wg],)]
    assert desk.audit("credential.put")[-1][5] == {"kind": KIND, "version": 2, "owner_kind": "user"}


def test_the_release_mirror_names_only_workgroups_of_the_owner(desk: Desk) -> None:
    writer, wg = desk.scene.writer, desk.scene.wg
    record_id = _created(desk, writer, use={"wgs": [wg]})
    assert _mirror(desk, record_id) == [([wg],)]
    refused = _put(desk, writer, version=2, record_id=record_id, use={"wgs": [uuid7()]})
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    assert _mirror(desk, record_id) == [([wg],)]
    assert _put(desk, writer, version=2, record_id=record_id, use={"wgs": []}).status_code == 200
    assert _mirror(desk, record_id) == []
    assert _put(desk, writer, version=3, record_id=record_id, use={"wgs": ["eng"]}, checked=False).status_code == 400


def test_a_mailbox_with_the_provider_sign_in_never_becomes_the_login_mailbox(desk: Desk) -> None:
    """Review 2 of #997 (ADR-904 stage S2c): a mailbox written with `login: false` never becomes primary, so the user's
    first password mailbox does; the primary record is never stored with `login: false`."""
    writer = desk.scene.writer
    provider = _created(desk, writer, login=False)
    password = _created(desk, writer)
    listed = {item["id"]: item["primary"] for item in writer.browser.get("/v1/me/mailboxes").json()["mailboxes"]}
    assert listed == {provider: False, password: True}
    assert _put(desk, writer, version=2, record_id=provider, login=False).json() == {"version": 2}
    refused = _put(desk, writer, version=2, record_id=password, login=False)
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert _put(desk, writer, version=2, record_id=password, login=True).json() == {"version": 2}


def test_other_peoples_records_are_not_found_and_delete_removes_mirror_and_record(desk: Desk) -> None:
    writer, reader = desk.scene.writer, desk.scene.reader
    record_id = _created(desk, writer, use={"wgs": [desk.scene.wg]})
    path = f"/v1/mailboxes/{record_id}"
    assert reader.browser.get(path).status_code == 404
    assert reader.browser.delete(path).status_code == 404
    assert writer.browser.get("/v1/mailboxes/not-a-uuid").status_code == 404
    assert writer.browser.delete(path).json() == {}
    assert writer.browser.get("/v1/me/mailboxes").json() == {"mailboxes": []}
    assert _mirror(desk, record_id) == []
    assert [row[5]["kind"] for row in desk.audit("credential.delete")] == [KIND]
    # rule E-66: the release is kept in row_history (by its owner); the lists no longer name it
    [(op, key, old, kind, sel)] = history(desk.hub.pool, "mailbox_use", "delete")
    assert (op, key, old["wgs"], kind, sel) == (
        "delete",
        {"credential_id": record_id},
        [desk.scene.wg],
        "user",
        writer.id,
    )


def test_the_number_of_mailboxes_is_bounded(desk: Desk) -> None:
    """At most 200 mailboxes per user (2026-12-04; at least as many as subscriptions, ADR-100 section 1): the 200th is
    stored and listed, the 201st is `size_exceeded`."""
    assert records.MAX_MAILBOXES == 200 >= records.MAX_SUBSCRIPTIONS
    writer = desk.scene.writer
    with desk.hub.pool.connection() as connection, connection.transaction():
        for index in range(200 - 1):
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, now(), now(), %s)",
                (uuid7(), writer.id, KIND, bytes(28), bytes(64), index == 0),
            )
    assert _put(desk, writer).status_code == 200
    assert len(writer.browser.get("/v1/me/mailboxes").json()["mailboxes"]) == 200
    response = _put(desk, writer)
    assert (response.status_code, response.json()) == (400, {"error": "size_exceeded"})


def test_a_device_reads_the_mailboxes_released_to_a_workgroup(desk: Desk) -> None:
    writer, reader, device, wg = desk.scene.writer, desk.scene.reader, desk.scene.device, desk.scene.wg
    client = desk.client(device)
    assert client.get("/v1/device/mailboxes", params={"wg_id": wg}).json() == {"mailboxes": []}
    released = _created(desk, writer, use={"wgs": [wg]})
    _created(desk, writer)  # released nowhere
    theirs = _created(desk, reader, use={"wgs": [wg]})
    found = client.get("/v1/device/mailboxes", params={"wg_id": wg}).json()["mailboxes"]
    assert [(item["id"], item["owner_id"]) for item in found] == [(theirs, reader.id), (released, writer.id)]
    assert found[1]["primary"] is True  # the writer's first mailbox
    assert found[1]["record"] == writer.browser.get(f"/v1/mailboxes/{released}").json()["record"]
    # a device that cannot open the owners' keys reads nothing; the workgroup must be named
    stranger = desk.client(desk.stranger_device())
    assert stranger.get("/v1/device/mailboxes", params={"wg_id": wg}).json() == {"mailboxes": []}
    assert client.get("/v1/device/mailboxes", extensions={"contract": False}).status_code == 404
    assert client.get("/v1/device/mailboxes", params={"wg_id": uuid7()}).json() == {"mailboxes": []}


def _operation(desk: Desk, device: Actor, wg: str, **columns: Any) -> str:
    """An operation row of a session on `device` in `wg` (by default an executing `mail.find` nothing was routed)."""
    values = {"type": "mail.find", "state": "executing", "executor_id": None, **columns}
    operation = uuid7()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
            " created_at, executor_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now(), %s)",
            (
                operation,
                uuid7(),
                wg,
                uuid7(),
                uuid7(),
                device.id,
                desk.scene.writer.id,
                values["type"],
                values["state"],
                values["executor_id"],
            ),
        )
    return operation


def _device_put(desk: Desk, device: Actor, record_id: str, operation: str, *, version: int = 2, **body: Any) -> Any:
    owner = desk.scene.writer
    record = desk.record(owner, KIND, record_id=record_id, version=version, author=device)
    payload = {"owner_id": owner.id, "record": record, "expected_version": version - 1, "operation_id": operation}
    return desk.client(device).put(f"/v1/device/mailboxes/{record_id}", json={**payload, **body})


def _device_use(desk: Desk, device: Actor, record_id: str, operation: str) -> Any:
    body = {"owner_id": desk.scene.writer.id, "operation_id": operation}
    return desk.client(device).post(f"/v1/device/mailboxes/{record_id}/use", json=body)


def test_the_device_executing_a_mail_find_stores_the_rotated_sign_in(desk: Desk) -> None:
    """ADR-904 stage S2c (rule E-76): the hub decides a device's use of a mailbox's provider sign-in and its write of
    the next version - an open `mail.find` the device executes by rule E-62 (here the device of an organization that
    runs the session), of a workgroup the record's mirror names, a device eligible for the owner's `CK`."""
    writer, device, wg = desk.scene.writer, desk.scene.device, desk.scene.wg
    record_id = _created(desk, writer, use={"wgs": [wg]})
    operation = _operation(desk, device, wg)
    used = _device_use(desk, device, record_id, operation)
    assert (used.status_code, used.json()) == (200, {})
    stored = _device_put(desk, device, record_id, operation)
    assert (stored.status_code, stored.json()) == (200, {"version": 2})
    got = writer.browser.get(f"/v1/mailboxes/{record_id}").json()["record"]["header"]
    assert (got["version"], got["author"]) == (2, device.id)
    assert _mirror(desk, record_id) == [([wg],)]
    assert desk.audit("credential.put")[-1][5] == {"kind": KIND, "version": 2, "owner_kind": "user"}
    stale = _device_put(desk, device, record_id, operation)
    assert (stale.status_code, stale.json()["error"]) == (409, "version_conflict")
    # a session on a device of an organization is never routed: an operation with an executor is nobody's here
    routed = _operation(desk, device, wg, executor_id=desk.scene.other_device.id)
    assert _device_use(desk, device, record_id, routed).status_code == 403
    # every decision is audited, content-free: allowed `ok`, refused `denied` (Review 2 of #997)
    rows = desk.world.rows(
        "SELECT result, actor_kind, device_id::text, target_kind, target_id, detail FROM hub.audit"
        " WHERE action = 'mailbox.use' ORDER BY seq"
    )
    assert rows == [
        ("ok", "device", device.id, "credential", record_id, {"operation_id": operation}),
        ("denied", "device", device.id, "credential", record_id, {"operation_id": routed}),
    ]


def test_a_platform_runner_device_never_uses_or_stores_a_provider_sign_in(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rules E-62 and E-78 (the shape of `vault.store.session`): for a session on a platform device only the valid
    central executor the hub routed the `mail.find` to may use the provider sign-in and store a rotated token; the
    runner device the session runs on is refused, also when nothing was routed."""
    scene = desk.scene
    writer, device, other, wg = scene.writer, scene.device, scene.other_device, scene.wg
    record_id = _created(desk, writer, use={"wgs": [wg]})
    desk.fleet.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", other.id)
    executors = {device.id}
    monkeypatch.setattr(central, "is_executor", lambda _connection, found, _root: str(found) in executors)
    forbidden = (403, {"error": "forbidden"})
    unrouted = _operation(desk, other, wg)
    for operation in (unrouted, _operation(desk, other, wg, executor_id=device.id)):
        refused = _device_use(desk, other, record_id, operation)
        assert (refused.status_code, refused.json()) == forbidden
        refused = _device_put(desk, other, record_id, operation)
        assert (refused.status_code, refused.json()) == forbidden
    assert _device_use(desk, device, record_id, unrouted).status_code == 403
    routed = _operation(desk, other, wg, executor_id=device.id)
    assert _device_use(desk, device, record_id, routed).json() == {}
    assert _device_put(desk, device, record_id, routed).json() == {"version": 2}
    executors.clear()  # a device whose central certificate is no longer valid
    assert _device_use(desk, device, record_id, routed).status_code == 403
    assert _device_put(desk, device, record_id, routed, version=3).status_code == 403


@pytest.mark.parametrize(
    "case", ["finished", "other_type", "routed_elsewhere", "not_released_there", "other_owner", "unknown", "stranger"]
)
def test_every_other_device_write_of_a_mailbox_is_forbidden(desk: Desk, case: str) -> None:
    writer, reader, device, wg = desk.scene.writer, desk.scene.reader, desk.scene.device, desk.scene.wg
    record_id = _created(desk, writer, use={"wgs": [wg]})
    operation = _operation(desk, device, wg)
    writer_device = device
    if case == "finished":
        operation = _operation(desk, device, wg, state="succeeded")
    elif case == "other_type":
        operation = _operation(desk, device, wg, type="dfx.debug")
    elif case == "routed_elsewhere":
        operation = _operation(desk, device, wg, executor_id=uuid7())
    elif case == "not_released_there":
        operation = _operation(desk, device, uuid7())
    elif case == "other_owner":
        record_id = _created(desk, reader, use={"wgs": [wg]})
    elif case == "unknown":
        record_id = uuid7()
    else:
        writer_device = desk.stranger_device()
        operation = _operation(desk, writer_device, wg)
    refused = _device_put(desk, writer_device, record_id, operation)
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    refused = _device_use(desk, writer_device, record_id, operation)
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})


def test_a_device_write_names_a_record_id(desk: Desk) -> None:
    device = desk.scene.device
    response = desk.client(device).put(
        "/v1/device/mailboxes/not-a-uuid",
        json={"owner_id": uuid7(), "record": {}, "expected_version": 1, "operation_id": uuid7()},
        extensions={"contract": False},
    )
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    response = desk.client(device).post(
        "/v1/device/mailboxes/not-a-uuid/use",
        json={"owner_id": uuid7(), "operation_id": uuid7()},
        extensions={"contract": False},
    )
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})


def test_the_device_list_is_bounded(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    writer, device, wg = desk.scene.writer, desk.scene.device, desk.scene.wg
    for _ in range(2):
        _created(desk, writer, use={"wgs": [wg]})
    monkeypatch.setattr(store, "MAX_RELEASED", 1)
    found: Json = desk.client(device).get("/v1/device/mailboxes", params={"wg_id": wg}).json()
    assert len(found["mailboxes"]) == 1


def test_the_mailboxes_are_read_page_by_page_with_their_total(desk: Desk) -> None:
    """contracts/changes/LISTS-ACCOUNT.md: `before` or `limit` answers one page of the same rows and the total."""
    writer, wg = desk.scene.writer, desk.scene.wg
    ids = [_created(desk, writer), _created(desk, writer, use={"wgs": [wg]}), _created(desk, writer)]
    settings = writer.browser.put(f"/v1/mailboxes/{ids[1]}/write", json={"business": True, "confirm": False})
    assert settings.status_code == 200, settings.text
    _created(desk, desk.scene.reader)

    def page(**params: str) -> Any:
        response = writer.browser.get("/v1/me/mailboxes", params=params)
        assert response.status_code == 200, response.text
        return response.json()

    whole = page()
    assert set(whole) == {"mailboxes"}
    first = page(limit="2")
    assert ([item["id"] for item in first["mailboxes"]], first["total"]) == (ids[:0:-1], 3)
    second = page(limit="2", before=first["next_before"])
    assert (second["next_before"], second["total"]) == (None, 3)
    # the mirror and the writing settings of each row are those of the whole list
    assert first["mailboxes"] + second["mailboxes"] == whole["mailboxes"]
    assert first["mailboxes"][1]["use"] == {"wgs": [wg]}
    assert first["mailboxes"][1]["write"] == {"business": True, "confirm": False}
    empty = desk.scene.admin.browser.get("/v1/me/mailboxes", params={"limit": "10"}).json()
    assert empty == {"mailboxes": [], "next_before": None, "total": 0}
    limits = ("", "0", "201", "9" * 5000)
    # the last two are longer than the contract allows, one of them nested too deep to read
    cursors = ("", "x", "A" * 257, b64u_encode(b"[" * 15_000))
    for params in (*({"limit": limit} for limit in limits), *({"before": before} for before in cursors)):
        refused = writer.browser.get("/v1/me/mailboxes", params=params, extensions={"contract": False})
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), params
