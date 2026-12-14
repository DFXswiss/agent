"""U-HUB-credentials (personal rules per workgroup, ADR-478 section 3; 03-api.md sections 4.8 and 6.1): a user's
`personal_rules` records of one workgroup, written, read and deleted through `/v1/personal-rules/{id}` with the
plaintext workgroup mirror (only a workgroup with explicit access, one record per workgroup, never the general record),
listed with the general record by `GET /v1/me/personal-rules`, at most 200 records per user, audited with `wg_id`,
and the device's read of the owner's record of a workgroup (only for a device that holds the owner's `CK`)."""

from __future__ import annotations

from typing import Any

from agent_hub.credentials import records
from agent_hub.crypto.ids import uuid7
from agent_hub.orgs.rights import wg_access
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, new_id

KIND = "personal_rules"


def _record(desk: Desk, owner: Actor, *, version: int, record_id: str, wg: str | None) -> Any:
    body = {"text": "Answer in German."} if wg is None else {"text": "", "wg": wg}
    return desk.record(owner, KIND, record_id=record_id, version=version, body=body)


def _put(
    desk: Desk,
    owner: Actor,
    wg: str,
    *,
    version: int = 1,
    record_id: str | None = None,
    checked: bool = True,
    **body: Any,
) -> Any:
    record_id = record_id or uuid7()
    record = _record(desk, owner, version=version, record_id=record_id, wg=wg)
    return owner.browser.put(
        f"/v1/personal-rules/{record_id}",
        json={"record": record, "expected_version": version - 1, "wg": wg, **body},
        extensions={"contract": checked},
    )


def _created(desk: Desk, owner: Actor, wg: str) -> str:
    response = _put(desk, owner, wg)
    assert response.status_code == 200, response.text
    assert response.json() == {"version": 1}
    return str(response.request.url.path.rsplit("/", 1)[1])


def _general(desk: Desk, owner: Actor) -> str:
    record_id = uuid7()
    record = _record(desk, owner, version=1, record_id=record_id, wg=None)
    response = owner.browser.put(f"/v1/me/credentials/{KIND}", json={"record": record, "expected_version": 0})
    assert response.status_code == 200, response.text
    return record_id


def _mirror(desk: Desk, record_id: str) -> list[tuple[Any, ...]]:
    return desk.world.rows("SELECT wg_id::text FROM hub.personal_rules_use WHERE credential_id = %s", record_id)


def _second_wg(desk: Desk, user: Actor) -> str:
    """A further workgroup in which `user` has explicit write access."""
    draft, admin, wg = desk.scene.draft, desk.scene.admin, new_id()
    draft.add("wg_create", admin, wg=wg, epoch=1)
    draft.add("grant", admin, subject=user.id, wg=wg, access="write")
    response = draft.post(admin, draft.wraps(admin, "wg", wg, 1, [admin, user]))
    assert response.status_code == 200, response.text
    return wg


def test_records_of_workgroups_are_listed_with_the_general_record(desk: Desk) -> None:
    writer, wg = desk.scene.writer, desk.scene.wg
    general = _general(desk, writer)
    own = _created(desk, writer, wg)
    listed = writer.browser.get("/v1/me/personal-rules").json()["personal_rules"]
    assert [(item["id"], item["primary"], item["wg"]) for item in listed] == [(own, False, wg), (general, True, None)]
    assert (listed[0]["owner_id"], listed[0]["version"], listed[0]["epoch"]) == (writer.id, 1, 1)
    # the general record stays the one of the endpoints from before
    assert writer.browser.get(f"/v1/me/credentials/{KIND}").json()["record"]["header"]["id"] == general
    got = writer.browser.get(f"/v1/personal-rules/{own}").json()
    assert (got["owner_id"], got["wg"], got["record"]["header"]["id"]) == (writer.id, wg, own)
    desk.hub.clock.advance(5)
    assert _put(desk, writer, wg, version=2, record_id=own).json() == {"version": 2}
    assert _mirror(desk, own) == [(wg,)]
    # the upsert of the mirror set the same workgroup again with a new time only: `set_at` is a bump column
    # (20261212095639_row_history_bumps, task 01a2699c), so row_history keeps no version; the new record version is in
    # the credential's own history and the audit below
    assert history(desk.hub.pool, "personal_rules_use") == []
    assert desk.audit("credential.put")[-1][5] == {"kind": KIND, "version": 2, "owner_kind": "user", "wg_id": wg}
    assert desk.audit("credential.put")[0][5] == {"kind": KIND, "version": 1, "owner_kind": "user"}


def test_the_workgroup_needs_explicit_access(desk: Desk) -> None:
    writer, reader, wg = desk.scene.writer, desk.scene.reader, desk.scene.wg
    refused = _put(desk, writer, uuid7())
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    stranger = _put(desk, desk.scene.stranger, wg)
    assert (stranger.status_code, stranger.json()) == (403, {"error": "forbidden"})
    # read access is explicit access: the person's own rules there
    assert _put(desk, reader, wg).status_code == 200
    assert desk.world.rows("SELECT count(*) FROM hub.personal_rules_use") == [(1,)]
    assert _put(desk, writer, "eng", checked=False).status_code == 400
    # the read an org admin inherits is no explicit access (ADR-478 section 3)
    admin = desk.world.user()
    desk.world.join(desk.scene.draft, admin, role="admin")
    desk.ck(admin, 1)
    with desk.hub.pool.connection() as connection:
        assert wg_access(connection, wg, admin.id) == "read"
    inherited = _put(desk, admin, wg)
    assert (inherited.status_code, inherited.json()) == (403, {"error": "forbidden"})
    assert desk.world.rows("SELECT count(*) FROM hub.personal_rules_use") == [(1,)]


def test_a_repeat_of_the_stored_record_never_moves_the_mirror(desk: Desk) -> None:
    writer, wg = desk.scene.writer, desk.scene.wg
    other = _second_wg(desk, writer)
    record_id = uuid7()
    record = _record(desk, writer, version=1, record_id=record_id, wg=wg)
    path = f"/v1/personal-rules/{record_id}"
    assert writer.browser.put(path, json={"record": record, "expected_version": 0, "wg": wg}).json() == {"version": 1}
    puts = len(desk.audit("credential.put"))
    # the repeat under the same workgroup is answered unchanged
    assert writer.browser.put(path, json={"record": record, "expected_version": 0, "wg": wg}).json() == {"version": 1}
    # under another workgroup it is refused: the stored bytes still name the first one
    moved = writer.browser.put(path, json={"record": record, "expected_version": 0, "wg": other})
    assert (moved.status_code, moved.json()) == (409, {"error": "id_conflict"})
    assert _mirror(desk, record_id) == [(wg,)]
    assert len(desk.audit("credential.put")) == puts


def test_one_record_per_workgroup_and_never_the_general_record(desk: Desk) -> None:
    writer, wg = desk.scene.writer, desk.scene.wg
    first = _created(desk, writer, wg)
    second = _put(desk, writer, wg)
    assert (second.status_code, second.json()) == (409, {"error": "id_conflict"})
    general = _general(desk, writer)
    over_general = _put(desk, writer, wg, version=2, record_id=general)
    assert (over_general.status_code, over_general.json()) == (409, {"error": "id_conflict"})
    # a record moves to another workgroup of the owner; the mirror follows
    other = _second_wg(desk, writer)
    assert _put(desk, writer, other, version=2, record_id=first).status_code == 200
    assert _mirror(desk, first) == [(other,)]
    assert _put(desk, writer, wg).status_code == 200


def test_other_peoples_records_are_not_found_and_delete_removes_mirror_and_record(desk: Desk) -> None:
    writer, reader, wg = desk.scene.writer, desk.scene.reader, desk.scene.wg
    record_id = _created(desk, writer, wg)
    general = _general(desk, writer)
    path = f"/v1/personal-rules/{record_id}"
    assert reader.browser.get(path).status_code == 404
    assert reader.browser.delete(path).status_code == 404
    assert writer.browser.get(f"/v1/personal-rules/{general}").status_code == 404
    assert writer.browser.delete(f"/v1/personal-rules/{general}").status_code == 404
    assert writer.browser.get(f"/v1/personal-rules/{uuid7()}").status_code == 404
    assert writer.browser.get("/v1/personal-rules/not-a-uuid", extensions={"contract": False}).status_code == 404
    assert writer.browser.delete(path).json() == {}
    assert [item["id"] for item in writer.browser.get("/v1/me/personal-rules").json()["personal_rules"]] == [general]
    assert _mirror(desk, record_id) == []
    assert [row[5] for row in desk.audit("credential.delete")] == [
        {"kind": KIND, "version": 1, "owner_kind": "user", "wg_id": wg}
    ]


def test_the_number_of_records_is_bounded(desk: Desk) -> None:
    writer = desk.scene.writer
    with desk.hub.pool.connection() as connection, connection.transaction():
        for index in range(records.MAX_PERSONAL_RULES):
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, now(), now(), %s)",
                (uuid7(), writer.id, KIND, bytes(28), bytes(64), index == 0),
            )
    response = _put(desk, writer, desk.scene.wg)
    assert (response.status_code, response.json()) == (400, {"error": "size_exceeded"})


def test_a_device_reads_the_owners_record_of_a_workgroup(desk: Desk) -> None:
    writer, reader, device, wg = desk.scene.writer, desk.scene.reader, desk.scene.device, desk.scene.wg
    client = desk.client(device)
    path = f"/v1/device/personal-rules/{writer.id}"
    assert client.get(path, params={"wg_id": wg}).status_code == 404
    _general(desk, writer)
    assert client.get(path, params={"wg_id": wg}).status_code == 404  # the general record is not one of a workgroup
    own = _created(desk, writer, wg)
    _created(desk, reader, wg)
    found = client.get(path, params={"wg_id": wg}).json()
    assert (found["id"], found["owner_id"], found["wg"]) == (own, writer.id, wg)
    assert found["record"] == writer.browser.get(f"/v1/personal-rules/{own}").json()["record"]
    assert client.get(path, params={"wg_id": uuid7()}).status_code == 404
    # a device that cannot open the owner's key reads nothing; the workgroup must be named
    stranger = desk.client(desk.stranger_device())
    assert stranger.get(path, params={"wg_id": wg}).status_code == 404
    assert client.get(path, extensions={"contract": False}).status_code == 404
    assert client.get("/v1/device/personal-rules/x", params={"wg_id": wg}, extensions={"contract": False}).json() == {
        "error": "not_found"
    }
