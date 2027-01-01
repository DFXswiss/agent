"""U-HUB-vault (ADR-101 decisions 1, 2, 4 and 6; ADR-904 decisions 2 and 13; 03-api.md sections 4.8 and 6.1): the
items of personal, workgroup and organization collections, written by the holders of the collection's key, read only
by them, their policy, their revocation (a mark, E-66) and their use by a device for one task and tool, audited
without content."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
import pytest

from agent_hub.central import store as central
from agent_hub.crypto import vault
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity
from agent_hub.events import paging, totals
from agent_hub.vault import store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import CANARY, Desk, Json
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, OrgDraft

KEY = bytes(range(32))


def _record(
    author: Actor,
    scope: str,
    scope_id: str,
    *,
    item_id: str | None = None,
    version: int = 1,
    epoch: int = 1,
    kind: str = "login",
    signer: Identity | None = None,
    header_author: str | None = None,
) -> Json:
    fields = vault.new_header(
        id=item_id or uuid7(),
        scope=scope,
        scope_id=scope_id,
        kind=kind,
        version=version,
        epoch=epoch,
        author=header_author or author.id,
        ts="2026-12-10T12:00:00.000Z",
    )
    body = json.dumps({"name": "x", "fields": {"password": CANARY}}).encode()
    return vault.seal_item(KEY, fields, body, (signer or author.identity).sig)


def _put(
    actor: Actor,
    record: Json,
    *,
    expected: int | None = None,
    path: str | None = None,
    checked: bool = True,
    **body: Any,
) -> httpx.Response:
    version = int(record["header"]["version"])
    return actor.browser.put(
        path or f"/v1/vault/items/{record['header']['id']}",
        json={"record": record, "expected_version": version - 1 if expected is None else expected, **body},
        extensions={"contract": checked},
    )


def _stored(actor: Actor, record: Json, **body: Any) -> str:
    response = _put(actor, record, **body)
    assert response.status_code == 200, response.text
    assert response.json() == {"version": record["header"]["version"]}
    return str(record["header"]["id"])


def _refused(response: httpx.Response) -> tuple[int, Any]:
    return response.status_code, response.json()


def _policy(
    actor: Actor,
    item: str,
    wgs: list[str],
    tasks: list[str] | None = None,
    tools: list[str] | None = None,
    *,
    checked: bool = True,
) -> httpx.Response:
    return actor.browser.put(
        f"/v1/vault/items/{item}/policy",
        json={"policy": {"wgs": wgs, "tasks": tasks, "tools": tools}},
        extensions={"contract": checked},
    )


def _task(desk: Desk, wg: str, owner: Actor) -> str:
    """A task of the workgroup."""
    task = uuid7()
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " SELECT %s, org_id, id, %s, 'idle', %s, %s, %s FROM hub.wg WHERE id = %s",
            (task, owner.id, now, now, now, wg),
        )
    return task


def _serve(desk: Desk, task: str, device: Actor, state: str = "working", parent: str | None = None) -> str:
    """A session of the task on the device in `state` (a subagent of `parent` when given); its ID."""
    session, now, depth = uuid7(), desk.hub.clock(), 0 if parent is None else 1
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.session"
            " (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state, created_at)"
            " SELECT %s, id, org_id, wg_id, owner_id, %s, %s, %s, %s, %s FROM hub.task WHERE id = %s",
            (session, device.id, parent, depth, state, now, task),
        )
    return session


def _placed(desk: Desk, wg: str, owner: Actor, device: Actor) -> tuple[str, str]:
    """A task of the workgroup and a session of it that runs on the device."""
    task = _task(desk, wg, owner)
    return task, _serve(desk, task, device)


def _second_wg(desk: Desk) -> str:
    """A further workgroup of the scene's org where the writer writes and the scene's device is assigned."""
    scene = desk.scene
    wg = uuid7()
    scene.draft.add("wg_create", scene.admin, wg=wg, epoch=1)
    scene.draft.add("grant", scene.admin, subject=scene.writer.id, wg=wg, access="write")
    scene.draft.add("device_assign", scene.admin, device=scene.device.id, wg=wg)
    holders = [scene.admin, scene.writer, scene.device]
    response = scene.draft.post(scene.admin, scene.draft.wraps(scene.admin, "wg", wg, 1, holders))
    assert response.status_code == 200, response.text
    return wg


@dataclass(frozen=True)
class _Own:
    """A private organization of the scene's writer: its default workgroup (where the writer is the only writer, ADR-904
    decision 13) and a device of it assigned there."""

    draft: OrgDraft
    wg: str
    device: Actor


def _own(desk: Desk, private: OrgDraft | None = None) -> _Own:
    """`private`: the organization the writer already has; an account founds one."""
    draft = private or desk.world.private_org(desk.scene.writer)
    return _Own(draft, draft.default_wg, desk.fleet.org_device(draft))


def _org_epoch(desk: Desk, org: str) -> int:
    [(epoch,)] = desk.world.rows("SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'org' AND scope_id = %s", org)
    return int(epoch)


def _use(desk: Desk, device: Actor, item: str, session: str, tool: str = "web_request") -> httpx.Response:
    return desk.client(device).post(f"/v1/device/vault/items/{item}/use", json={"session_id": session, "tool": tool})


def _vm(actor: Actor, item: str, task: str | None, *, checked: bool = True, **body: Any) -> httpx.Response:
    return actor.browser.put(
        f"/v1/vault/items/{item}/vm", json={"task_id": task, **body}, extensions={"contract": checked}
    )


def test_a_workgroup_writer_stores_versions_and_its_readers_read_them(desk: Desk) -> None:
    writer, reader, wg = desk.scene.writer, desk.scene.reader, desk.scene.wg
    first = _record(writer, "wg", wg)
    item = _stored(writer, first)
    got = reader.browser.get(f"/v1/vault/items/{item}").json()
    assert (got["scope"], got["scope_id"], got["org_id"], got["kind"], got["version"]) == (
        "wg",
        wg,
        desk.scene.org,
        "login",
        1,
    )
    assert got["policy"] == {"wgs": [wg], "tasks": None, "tools": None}
    assert (got["expires_at"], got["revoked_at"], got["created_by"]) == (None, None, writer.id)
    assert got["record"] == first
    # a new version with an expiry, and its repeat: an idempotent retry
    second = _record(writer, "wg", wg, item_id=item, version=2)
    expiry = format_time(desk.hub.clock() + timedelta(days=30))
    assert _put(writer, second, expires_at=expiry).json() == {"version": 2}
    assert _put(writer, second, expires_at=expiry).json() == {"version": 2}
    listed = reader.browser.get("/v1/vault/items", params={"scope": "wg", "scope_id": wg}).json()["items"]
    assert [(entry["id"], entry["version"], entry["expires_at"]) for entry in listed] == [(item, 2, expiry)]
    assert [row[5] for row in desk.audit("vault.put")] == [
        {"scope": "wg", "kind": "login", "version": 1},
        {"scope": "wg", "kind": "login", "version": 2},
    ]
    # the hub keeps what an update replaced (E-66), selected by the workgroup, never the sealed body
    [(op, key, old, kind, sel)] = history(desk.hub.pool, "vault_item", "update")
    assert (op, key, kind, sel, old["version"]) == ("update", {"id": item}, "wg", wg, 1)
    assert "ct" not in old
    # nothing of the content is stored in plaintext
    stored = desk.world.rows("SELECT header_text FROM hub.vault_item WHERE id = %s", item)
    assert CANARY not in str(stored)
    # a reader does not write; a stranger reads nothing
    refused = _put(reader, _record(reader, "wg", wg))
    assert _refused(refused) == (403, {"error": "forbidden"})
    stranger = desk.scene.stranger
    assert stranger.browser.get(f"/v1/vault/items/{item}").status_code == 404
    assert stranger.browser.get("/v1/vault/items", params={"scope": "wg", "scope_id": wg}).status_code == 404


def test_the_items_of_a_collection_are_listed_page_by_page(desk: Desk) -> None:
    """ADR-086 section 2: always one page, newest first, with the cursor of the next page; no cap (KONZEPT A5)."""
    writer, wg = desk.scene.writer, desk.scene.wg
    ids = [_stored(writer, _record(writer, "wg", wg)) for _ in range(3)]
    query = {"scope": "wg", "scope_id": wg}

    def page(**params: str) -> Any:
        response = writer.browser.get("/v1/vault/items", params={**query, **params})
        assert response.status_code == 200, response.text
        return response.json()

    first = page(limit="2")
    assert [entry["id"] for entry in first["items"]] == ids[:0:-1]
    second = page(limit="2", before=first["next_before"])
    assert ([entry["id"] for entry in second["items"]], second["next_before"]) == ([ids[0]], None)
    assert [entry["id"] for entry in page()["items"]] == ids[::-1]
    # a change does not move an item between pages: the order is the creation
    _stored(writer, _record(writer, "wg", wg, item_id=ids[0], version=2))
    assert [entry["id"] for entry in page(limit="2", before=first["next_before"])["items"]] == [ids[0]]
    # limits outside 1 to 200 and cursors that are none
    limits = ("", "0", "201", "x", "9" * 5000)
    # the last two are longer than the contract allows, one of them nested too deep to read
    cursors = ("", "x", "A" * 257, b64u_encode(b"[" * 15_000))
    for params in (*({"limit": limit} for limit in limits), *({"before": before} for before in cursors)):
        response = writer.browser.get("/v1/vault/items", params={**query, **params}, extensions={"contract": False})
        assert response.status_code == 400, params
    foreign = paging.encode_cursor(desk.hub.clock(), "not-an-id")
    response = writer.browser.get("/v1/vault/items", params={**query, "before": foreign})
    assert _refused(response) == (400, {"error": "request_invalid", "detail": {"pointers": ["/before"]}})


def test_the_hub_counts_the_items_of_a_collection_on_every_page(desk: Desk) -> None:
    """ADR-904 stage S1e: the list names the figures the web shows - every item of the collection and the revoked ones
    - counted by the hub over the whole collection, the same on every page, so the client counts nothing."""
    writer, reader, wg = desk.scene.writer, desk.scene.reader, desk.scene.wg
    query = {"scope": "wg", "scope_id": wg}

    def page(user: Any, params: dict[str, str]) -> Any:
        response = user.browser.get("/v1/vault/items", params=params)
        assert response.status_code == 200, response.text
        return response.json()

    assert page(writer, query)["counts"] == {"items": 0, "revoked": 0}
    ids = [_stored(writer, _record(writer, "wg", wg)) for _ in range(3)]
    assert writer.browser.post(f"/v1/vault/items/{ids[0]}/revoke", json={}).status_code == 200
    # a new version is still one item
    _stored(writer, _record(writer, "wg", wg, item_id=ids[1], version=2))
    first = page(writer, {**query, "limit": "2"})
    second = page(writer, {**query, "limit": "2", "before": first["next_before"]})
    assert first["counts"] == second["counts"] == {"items": 3, "revoked": 1}
    assert (len(first["items"]), len(second["items"])) == (2, 1)
    # a reader of the workgroup sees the same figures; another collection counts its own items only
    assert page(reader, query)["counts"] == {"items": 3, "revoked": 1}
    _stored(writer, _record(writer, "cred", writer.id))
    assert page(writer, {"scope": "cred", "scope_id": writer.id})["counts"] == {"items": 1, "revoked": 0}
    assert page(reader, {"scope": "cred", "scope_id": reader.id})["counts"] == {"items": 0, "revoked": 0}
    # a personal collection's figures are its owner's only (ADR-101 decision 13): another user learns nothing
    other = reader.browser.get("/v1/vault/items", params={"scope": "cred", "scope_id": writer.id})
    assert _refused(other) == (404, {"error": "not_found"})


def test_the_figures_of_a_large_collection_are_exact(desk: Desk, migrated_db: HubDatabase) -> None:
    """contracts/changes/LISTS-ACCOUNT.md: the web shows the figures as they are, so no bound cuts them - 10,002 items,
    one more than a bounded total reads, with the oldest one alone revoked, and each statement within the maximum."""
    writer, wg = desk.scene.writer, desk.scene.wg
    oldest = _stored(writer, _record(writer, "wg", wg))
    names = (
        "scope, scope_id, org_id, kind, version, epoch, header_text, ct, sig, policy_wgs, policy_set_at, policy_set_by,"
        " created_by, updated_at, updated_by"
    )
    size = totals.TOTAL_MAX + 2
    with migrated_db.admin() as connection:
        connection.execute(
            f"INSERT INTO hub.vault_item (id, created_at, {names})"
            " SELECT ('01930000-0000-7000-8000-' || lpad(to_hex(n), 12, '0'))::uuid,"
            f" created_at + n * interval '1 second', {names} FROM hub.vault_item, generate_series(1, %s) AS n"
            " WHERE id = %s",
            (size - 1, oldest),
        )
    assert writer.browser.post(f"/v1/vault/items/{oldest}/revoke", json={}).status_code == 200
    query = {"scope": "wg", "scope_id": wg, "limit": "3"}
    first = writer.browser.get("/v1/vault/items", params=query).json()
    assert first["counts"] == {"items": size, "revoked": 1}
    second = writer.browser.get("/v1/vault/items", params={**query, "before": first["next_before"]}).json()
    assert (second["counts"], len(second["items"])) == (first["counts"], 3)


def test_a_personal_collection_is_only_its_owners(desk: Desk) -> None:
    writer, reader = desk.scene.writer, desk.scene.reader
    item = _stored(writer, _record(writer, "cred", writer.id, kind="api_key"))
    assert writer.browser.get(f"/v1/vault/items/{item}").json()["org_id"] is None
    listed = writer.browser.get("/v1/vault/items", params={"scope": "cred", "scope_id": writer.id}).json()["items"]
    assert [(entry["id"], entry["scope"], entry["policy"]["wgs"]) for entry in listed] == [(item, "cred", [])]
    # another user neither reads, lists nor writes into it, and learns nothing of it
    assert reader.browser.get(f"/v1/vault/items/{item}").status_code == 404
    assert reader.browser.get("/v1/vault/items", params={"scope": "cred", "scope_id": writer.id}).status_code == 404
    assert writer.browser.get(f"/v1/vault/items/{uuid7()}").status_code == 404
    other_scope = {"scope": "task", "scope_id": writer.id}
    assert writer.browser.get("/v1/vault/items", params=other_scope, extensions={"contract": False}).status_code == 404
    foreign = _record(reader, "cred", writer.id)
    assert _refused(_put(reader, foreign)) == (404, {"error": "not_found"})
    # the record must be sealed under the owner's current CK epoch
    assert _refused(_put(writer, _record(writer, "cred", writer.id, epoch=2))) == (400, {"error": "epoch_stale"})
    assert [row[5] for row in desk.audit("vault.put")] == [{"scope": "cred", "kind": "api_key", "version": 1}]


def test_an_organization_collection_is_written_by_admins_and_read_by_members(desk: Desk) -> None:
    admin, writer, org = desk.scene.admin, desk.scene.writer, desk.scene.org
    epoch = _org_epoch(desk, org)
    item = _stored(admin, _record(admin, "org", org, epoch=epoch, kind="certificate"))
    got = writer.browser.get(f"/v1/vault/items/{item}").json()
    assert (got["scope"], got["org_id"], got["policy"]["wgs"]) == ("org", org, [])
    assert _refused(_put(writer, _record(writer, "org", org, epoch=epoch))) == (403, {"error": "forbidden"})
    assert desk.scene.stranger.browser.get(f"/v1/vault/items/{item}").status_code == 404
    unknown = _record(admin, "org", uuid7(), epoch=epoch)
    assert _refused(_put(admin, unknown)) == (404, {"error": "not_found"})
    assert _refused(_put(admin, _record(admin, "wg", uuid7()))) == (404, {"error": "not_found"})


def test_a_write_is_refused_for_each_fault(desk: Desk) -> None:
    writer, reader, wg = desk.scene.writer, desk.scene.reader, desk.scene.wg
    item = _stored(writer, _record(writer, "wg", wg))
    # form and signature
    forged = _record(writer, "wg", wg, signer=Identity.generate())
    assert _refused(_put(writer, forged)) == (401, {"error": "signature_invalid"})
    broken = {**_record(writer, "wg", wg), "ct": "!"}
    assert _refused(_put(writer, broken, checked=False)) == (400, {"error": "header_invalid"})
    # the path names another item; the header names another author
    other = _record(writer, "wg", wg)
    response = _put(writer, other, path=f"/v1/vault/items/{uuid7()}")
    assert _refused(response) == (400, {"error": "request_invalid", "detail": {"pointers": ["/record/header/id"]}})
    assert _refused(_put(writer, _record(writer, "wg", wg, header_author=reader.id))) == (
        400,
        {"error": "header_invalid"},
    )
    assert (
        writer.browser.put(
            "/v1/vault/items/not-a-uuid", json={"record": other, "expected_version": 0}, extensions={"contract": False}
        ).status_code
        == 403
    )
    # versions
    response = _put(writer, _record(writer, "wg", wg, version=2), expected=0)
    assert _refused(response) == (400, {"error": "request_invalid", "detail": {"pointers": ["/record/header/version"]}})
    response = _put(writer, _record(writer, "wg", wg, item_id=item, version=3), expected=2)
    assert _refused(response) == (409, {"error": "version_conflict", "detail": {"expected": 1}})
    # an ID of another collection or another kind
    moved = _record(writer, "cred", writer.id, item_id=item, version=2)
    assert _refused(_put(writer, moved)) == (409, {"error": "id_conflict"})
    rekinded = _record(writer, "wg", wg, item_id=item, version=2, kind="totp")
    assert _refused(_put(writer, rekinded)) == (409, {"error": "id_conflict"})
    # an expiry that is no time
    response = _put(writer, _record(writer, "wg", wg), expires_at="tomorrow", checked=False)
    assert _refused(response) == (400, {"error": "request_invalid", "detail": {"pointers": ["/expires_at"]}})


def test_the_policy_names_only_workgroups_and_tasks_of_the_collection(desk: Desk) -> None:
    scene = desk.scene
    writer, reader, admin, wg, org = scene.writer, scene.reader, scene.admin, scene.wg, scene.org
    personal = _stored(writer, _record(writer, "cred", writer.id))
    own = _own(desk).wg
    task = _task(desk, own, writer)
    response = _policy(writer, personal, [own], [task], ["web_request", "browser"])
    assert response.json() == {"policy": {"wgs": [own], "tasks": [task], "tools": ["web_request", "browser"]}}
    assert _policy(writer, personal, [own], [task], ["web_request", "browser"]).status_code == 200  # a repeat
    assert [row[5] for row in desk.audit("vault.policy")] == [{"wgs": 1, "tasks": 1, "tools": "web_request,browser"}]
    # a personal item only to workgroups of a private organization where its owner is the only writer (ADR-904
    # decision 13): never to a workgroup of a team organization, also where the owner writes; another person's item is
    # not found
    assert _refused(_policy(writer, personal, [wg])) == (403, {"error": "forbidden"})
    assert _refused(_policy(writer, personal, [uuid7()])) == (403, {"error": "forbidden"})
    assert _refused(_policy(reader, personal, [own])) == (404, {"error": "not_found"})
    # tasks of the named workgroups only, no name twice
    other_wg = _second_wg(desk)
    elsewhere = _task(desk, other_wg, writer)
    pointer = {"error": "request_invalid", "detail": {"pointers": ["/policy/tasks"]}}
    assert _refused(_policy(writer, personal, [own], [elsewhere])) == (400, pointer)
    assert _refused(_policy(writer, personal, [own], [task, task])) == (400, pointer)
    twice = {"error": "request_invalid", "detail": {"pointers": ["/policy/wgs"]}}
    assert _refused(_policy(writer, personal, [own, own])) == (400, twice)
    tools = {"error": "request_invalid", "detail": {"pointers": ["/policy/tools"]}}
    assert _refused(_policy(writer, personal, [own], None, ["ssh", "ssh"])) == (400, tools)
    assert _policy(writer, personal, [own], []).json()["policy"]["tasks"] == []
    # no tool may use it: the audit names an empty list of tools (contracts/audit/vault.policy.json)
    assert _policy(writer, personal, [own], None, []).json()["policy"]["tools"] == []
    assert desk.audit("vault.policy")[-1][5] == {"wgs": 1, "tasks": None, "tools": ""}
    # a workgroup's item only to its workgroup; only its writers set it
    shared = _stored(writer, _record(writer, "wg", wg))
    assert _refused(_policy(writer, shared, [other_wg])) == (400, twice)
    assert _refused(_policy(reader, shared, [wg])) == (403, {"error": "forbidden"})
    assert _policy(writer, shared, []).json()["policy"]["wgs"] == []
    # an organization's item only to the organization's workgroups
    company = _stored(admin, _record(admin, "org", org, epoch=_org_epoch(desk, org)))
    assert _policy(admin, company, [wg, other_wg]).status_code == 200
    stranger_wg = desk.world.rows("SELECT id::text FROM hub.wg WHERE org_id <> %s LIMIT 1", org)[0][0]
    assert _refused(_policy(admin, company, [stranger_wg])) == (400, twice)
    # unknown items and paths
    assert _refused(_policy(writer, uuid7(), [])) == (404, {"error": "not_found"})
    assert (
        writer.browser.put(
            "/v1/vault/items/x/policy",
            json={"policy": {"wgs": [], "tasks": None, "tools": None}},
            extensions={"contract": False},
        ).status_code
        == 403
    )


def test_a_revoked_item_is_kept_and_takes_no_write(desk: Desk) -> None:
    writer, reader, wg = desk.scene.writer, desk.scene.reader, desk.scene.wg
    item = _stored(writer, _record(writer, "wg", wg, kind="ssh_key"))
    assert _refused(reader.browser.post(f"/v1/vault/items/{item}/revoke", json={})) == (403, {"error": "forbidden"})
    revoked = writer.browser.post(f"/v1/vault/items/{item}/revoke", json={}).json()["revoked_at"]
    assert writer.browser.post(f"/v1/vault/items/{item}/revoke", json={}).json() == {"revoked_at": revoked}
    assert reader.browser.get(f"/v1/vault/items/{item}").json()["revoked_at"] == revoked
    assert [row[5] for row in desk.audit("vault.revoke")] == [{"kind": "ssh_key", "version": 1}]
    gone = {"error": "conflict", "detail": {"reason": "revoked"}}
    assert _refused(_put(writer, _record(writer, "wg", wg, item_id=item, version=2, kind="ssh_key"))) == (409, gone)
    assert _refused(_policy(writer, item, [wg])) == (409, gone)
    # the row stays (E-66); the revocation's old values are kept as well
    assert desk.world.rows("SELECT count(*) FROM hub.vault_item WHERE id = %s", item) == [(1,)]
    assert [old["revoked_at"] for _op, _key, old, _kind, _sel in history(desk.hub.pool, "vault_item")] == [None]
    assert writer.browser.post("/v1/vault/items/x/revoke", json={}, extensions={"contract": False}).status_code == 403
    assert writer.browser.post(f"/v1/vault/items/{uuid7()}/revoke", json={}).status_code == 404


def test_a_device_uses_an_item_only_within_its_policy(desk: Desk) -> None:
    scene = desk.scene
    writer, reader, device, other, wg = scene.writer, scene.reader, scene.device, scene.other_device, scene.wg
    shared = _stored(writer, _record(writer, "wg", wg))
    task, session = _placed(desk, wg, writer, device)
    used = _use(desk, device, shared, session)
    assert used.status_code == 200, used.text
    assert used.json() == {
        "id": shared,
        "scope": "wg",
        "scope_id": wg,
        "kind": "login",
        "version": 1,
        "record": writer.browser.get(f"/v1/vault/items/{shared}").json()["record"],
    }
    rows = desk.world.rows(
        "SELECT actor_kind, device_id::text, task_id::text, session_id::text, wg_id::text, result, detail"
        " FROM hub.audit WHERE action = 'vault.use' ORDER BY seq"
    )
    assert rows == [("device", device.id, task, session, wg, "ok", {"tool": "web_request"})]
    # a subagent session of the task on the device asks for the same task
    assert _use(desk, device, shared, _serve(desk, task, device, parent=session)).status_code == 200
    # each refusal names its reason and is audited although the answer is an error
    assert _policy(writer, shared, [wg], [task], ["browser"]).status_code == 200
    reasons = [
        _use(desk, device, shared, session, "ssh"),
        _use(desk, device, shared, _placed(desk, wg, writer, device)[1]),
    ]
    assert [_refused(response) for response in reasons] == [
        (403, {"error": "forbidden", "detail": {"reason": "tool"}}),
        (403, {"error": "forbidden", "detail": {"reason": "task"}}),
    ]
    other_wg = _second_wg(desk)
    elsewhere = _placed(desk, other_wg, writer, device)[1]
    assert _refused(_use(desk, device, shared, elsewhere, "browser"))[1]["detail"] == {"reason": "workgroup"}
    expired = _record(writer, "wg", wg)
    _stored(writer, expired, expires_at=format_time(desk.hub.clock() - timedelta(seconds=1)))
    assert _refused(_use(desk, device, str(expired["header"]["id"]), session))[1]["detail"] == {"reason": "expired"}
    writer.browser.post(f"/v1/vault/items/{shared}/revoke", json={})
    assert _refused(_use(desk, device, shared, session, "browser"))[1]["detail"] == {"reason": "revoked"}
    denied = desk.world.rows(
        "SELECT result, detail FROM hub.audit WHERE action = 'vault.use' AND result = 'denied' ORDER BY seq"
    )
    assert [detail["reason"] for _result, detail in denied] == ["tool", "task", "workgroup", "expired", "revoked"]
    # unknown sessions and items, and a device without the collection's key, learn nothing
    assert _refused(_use(desk, device, uuid7(), session)) == (404, {"error": "not_found"})
    assert _refused(_use(desk, device, shared, uuid7())) == (404, {"error": "not_found"})
    assert _use(desk, device, "x", session).status_code == 404
    theirs = _stored(writer, _record(writer, "wg", other_wg))
    assert _refused(_use(desk, other, theirs, _placed(desk, wg, writer, other)[1])) == (404, {"error": "not_found"})
    # a personal item serves only its owner's tasks in the workgroups it is released to (E-72 point 1B)
    own = _own(desk)
    mine = _placed(desk, own.wg, writer, own.device)[1]
    personal = _stored(writer, _record(writer, "cred", writer.id, kind="api_key"))
    assert _refused(_use(desk, own.device, personal, mine))[1]["detail"] == {"reason": "workgroup"}
    assert _policy(writer, personal, [own.wg]).status_code == 200
    assert _use(desk, own.device, personal, mine).status_code == 200
    assert _refused(_use(desk, own.device, personal, _placed(desk, own.wg, reader, own.device)[1]))[1]["detail"] == {
        "reason": "owner"
    }
    # an organization's item, for the organization's devices
    admin, org = scene.admin, scene.org
    company = _stored(admin, _record(admin, "org", org, epoch=_org_epoch(desk, org)))
    assert _policy(admin, company, [wg]).status_code == 200
    assert _use(desk, device, company, session).status_code == 200


def test_a_device_uses_an_item_only_through_a_running_session_of_its_own(desk: Desk) -> None:
    """`device:session`: the session runs on the asking device in a workgroup the device is assigned to, and has not
    ended; the item is asked for the session's task."""
    scene = desk.scene
    writer, admin, device, other = scene.writer, scene.admin, scene.device, scene.other_device
    wg, org = scene.wg, scene.org
    task, session = _placed(desk, wg, writer, device)
    shared = _stored(writer, _record(writer, "wg", wg))
    company = _stored(admin, _record(admin, "org", org, epoch=_org_epoch(desk, org)))
    assert _policy(admin, company, [wg]).status_code == 200
    # the second device of the workgroup holds every key, but the session runs on the first: it is refused
    for item in (shared, company):
        assert _use(desk, device, item, session).status_code == 200
        assert _refused(_use(desk, other, item, session)) == (403, {"error": "forbidden"})
    # a session of the task on the second device that ended does not count; one that runs does
    for state in ("stopped", "failed"):
        ended = _serve(desk, task, other, state)
        assert _refused(_use(desk, other, shared, ended)) == (404, {"error": "not_found"})
    assert _use(desk, other, shared, _serve(desk, task, other)).status_code == 200
    # a device of the organization not assigned to the task's workgroup is refused, even with a session of the task
    unassigned = desk.fleet.org_device(scene.draft)
    refused = _use(desk, unassigned, company, _serve(desk, task, unassigned))
    assert _refused(refused) == (403, {"error": "forbidden"})
    # a device of another organization is refused, even with a session of the task there
    foreign = desk.stranger_device()
    assert _refused(_use(desk, foreign, shared, _serve(desk, task, foreign))) == (403, {"error": "forbidden"})
    # none of these refusals is audited as a use: only the allowed ones are
    rows = desk.world.rows("SELECT result, device_id::text FROM hub.audit WHERE action = 'vault.use' ORDER BY seq")
    assert rows == [("ok", device.id)] * 2 + [("ok", other.id)]


def test_a_session_on_a_platform_device_is_served_only_to_a_central_executor(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule E-62 (ADR-538 sections 1 and 4, ADR-904 section 3): for a session on a platform device the central executor
    opens and places items, never the runner device the session runs on; a session on a device of an organization stays
    with that device (ADR-538 section 6, D-538-1)."""
    scene = desk.scene
    writer, device, other, wg = scene.writer, scene.device, scene.other_device, scene.wg
    shared = _stored(writer, _record(writer, "wg", wg))
    task, session = _placed(desk, wg, writer, other)
    desk.fleet.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", other.id)
    executors = {device.id}
    monkeypatch.setattr(central, "is_executor", lambda _connection, found, _root: str(found) in executors)
    forbidden = (403, {"error": "forbidden"})
    # the runner device the session runs on is refused, although it is its own session and it holds the key
    assert _refused(_use(desk, other, shared, session)) == forbidden
    # a valid central executor assigned to the session's workgroup gets the record, at any depth
    assert _use(desk, device, shared, session).status_code == 200
    assert _use(desk, device, shared, _serve(desk, task, other, parent=session)).status_code == 200
    # an executor that does not serve the workgroup, and a device that is no central executor, are refused
    unassigned = desk.fleet.org_device(scene.draft)
    executors.add(unassigned.id)
    assert _refused(_use(desk, unassigned, shared, session)) == forbidden
    executors.discard(device.id)
    assert _refused(_use(desk, device, shared, session)) == forbidden
    # an ended session is not found, also for the executor
    executors.add(device.id)
    assert _refused(_use(desk, device, shared, _serve(desk, task, other, "stopped"))) == (404, {"error": "not_found"})
    # a session on a device of an organization: only that device, never the executor
    third = desk.fleet.org_device(scene.draft, {wg: "device"})
    theirs = _serve(desk, task, third)
    assert _refused(_use(desk, device, shared, theirs)) == forbidden
    assert _use(desk, third, shared, theirs).status_code == 200
    rows = desk.world.rows("SELECT result, device_id::text FROM hub.audit WHERE action = 'vault.use' ORDER BY seq")
    assert rows == [("ok", device.id)] * 2 + [("ok", third.id)]


VM_REFUSED = (403, {"error": "forbidden", "detail": {"reason": "vm"}})


def _support_writes(desk: Desk, own: _Own) -> None:
    """An active write release of the workgroup to support (ADR-096): the support people become writers."""
    desk.fleet.execute(
        "INSERT INTO hub.support_release (wg_id, org_id, access, granted_seq, granted_at)"
        " VALUES (%s, %s, 'write', 0, now())",
        own.wg,
        own.draft.id,
    )


def test_an_item_reaches_the_vms_of_a_task_only_while_its_owner_released_it(desk: Desk) -> None:
    """ADR-904 decision 3 (stage S1c): the tools of a work or test VM (`work_env`, `test_env`, `vm_file`) get an item
    only while the owner of the task released it for exactly that task, at most 8 hours, in a workgroup where the owner
    is the only writer - set and ended by the owner without a confirmation, checked again at each use, audited without
    content."""
    writer = desk.scene.writer
    own = _own(desk)
    personal = _stored(writer, _record(writer, "cred", writer.id, kind="api_key"))
    assert _policy(writer, personal, [own.wg]).status_code == 200
    task, session = _placed(desk, own.wg, writer, own.device)
    vm = VM_REFUSED
    # off by default: no tool of a VM gets it, a web request does
    for tool in ("work_env", "test_env", "vm_file"):
        assert _refused(_use(desk, own.device, personal, session, tool)) == vm
    assert _use(desk, own.device, personal, session).status_code == 200
    assert writer.browser.get(f"/v1/vault/items/{personal}").json()["vm"] is None
    # the owner releases it for the task for one hour: every tool of a VM gets it, for that task only
    now = desk.hub.clock()
    released = _vm(writer, personal, task, minutes=60)
    assert released.status_code == 200, released.text
    until = format_time(now + timedelta(minutes=60))
    expected = {"task_id": task, "until": until, "set_by": writer.id, "confirm": False, "sessions": []}
    assert released.json() == {"vm": expected}
    assert writer.browser.get(f"/v1/vault/items/{personal}").json()["vm"] == expected
    for tool in ("work_env", "test_env", "vm_file"):
        assert _use(desk, own.device, personal, session, tool).status_code == 200
    # a subagent of the task asks for the same task; another task of the owner does not get it
    subagent = _serve(desk, task, own.device, parent=session)
    assert _use(desk, own.device, personal, subagent, "vm_file").status_code == 200
    other_task, other_session = _placed(desk, own.wg, writer, own.device)
    assert _refused(_use(desk, own.device, personal, other_session, "work_env")) == vm
    # a new release replaces the old one (one task per item); without minutes it lasts 8 hours
    assert _vm(writer, personal, other_task).json()["vm"]["until"] == format_time(now + timedelta(hours=8))
    assert _refused(_use(desk, own.device, personal, session, "work_env")) == vm
    assert _use(desk, own.device, personal, other_session, "work_env").status_code == 200
    # an ended release no longer serves
    ended = desk.hub.clock() - timedelta(seconds=1)
    desk.fleet.execute("UPDATE hub.vault_item SET vm_until = %s WHERE id = %s", ended, personal)
    assert _refused(_use(desk, own.device, personal, other_session, "work_env")) == vm
    # the owner ends it; a repeat is an idempotent no-op
    assert _vm(writer, personal, None).json() == {"vm": None}
    assert _vm(writer, personal, None).json() == {"vm": None}
    assert _refused(_use(desk, own.device, personal, other_session, "test_env")) == vm
    rows = desk.world.rows(
        "SELECT actor_kind, task_id::text, detail FROM hub.audit WHERE action = 'vault.vm' ORDER BY seq"
    )
    assert rows == [
        ("user", task, {"released": True, "minutes": 60, "confirm": False}),
        ("user", other_task, {"released": True, "minutes": 480, "confirm": False}),
        ("user", None, {"released": False, "minutes": None, "confirm": None}),
    ]
    # the hub keeps what each change replaced (E-66)
    changes = history(desk.hub.pool, "vault_item", "update")
    kept = [old["vm_task_id"] for _op, _key, old, _kind, _sel in changes if "vm_task_id" in old]
    assert kept == [None, task, other_task]
    denied = desk.world.rows("SELECT detail FROM hub.audit WHERE action = 'vault.use' AND result = 'denied'")
    assert {detail["reason"] for (detail,) in denied} == {"vm"}
    assert {detail["tool"] for (detail,) in denied} == {"work_env", "test_env", "vm_file"}


def test_a_release_into_the_vms_needs_the_owner_alone(desk: Desk) -> None:
    """ADR-904 decisions 3 and 13: only the owner of the task releases an item it writes, only for a task of a
    workgroup where it alone writes; a further writer ends the use in the VMs at once."""
    scene = desk.scene
    writer, reader = scene.writer, scene.reader
    own = _own(desk)
    personal = _stored(writer, _record(writer, "cred", writer.id, kind="api_key"))
    task, session = _placed(desk, own.wg, writer, own.device)
    # a workgroup's item of the owner's private organization: released likewise; a write release to support makes
    # another writer, which ends its use in the VMs at once
    shared = _stored(writer, _record(writer, "wg", own.wg))
    assert _vm(writer, shared, task).status_code == 200
    assert _use(desk, own.device, shared, session, "work_env").status_code == 200
    # the hub decides which kinds a VM may take (rule E-76): an SSH key or a one-time-code seed never, though released
    kind = (403, {"error": "forbidden", "detail": {"reason": "kind"}})
    for unplaceable in ("ssh_key", "totp", "certificate", "mailbox"):
        other = _stored(writer, _record(writer, "wg", own.wg, kind=unplaceable))
        assert _vm(writer, other, task).status_code == 200
        assert _refused(_use(desk, own.device, other, session, "vm_file")) == kind
        assert _use(desk, own.device, other, session, "web_request").status_code == 200
    for placeable in ("api_key", "secure_note"):
        other = _stored(writer, _record(writer, "wg", own.wg, kind=placeable))
        assert _vm(writer, other, task).status_code == 200
        assert _use(desk, own.device, other, session, "test_env").status_code == 200
    _support_writes(desk, own)
    assert _refused(_use(desk, own.device, shared, session, "work_env")) == VM_REFUSED
    assert _use(desk, own.device, shared, session).status_code == 200  # a web request is no VM
    assert _refused(_vm(writer, shared, task)) == (403, {"error": "forbidden"})
    desk.fleet.execute("DELETE FROM hub.support_release WHERE wg_id = %s", own.wg)
    # refusals: a task of a team organization, a task of another owner, an unknown task, a reader of the collection, a
    # revoked item, more than 8 hours, an unknown item
    forbidden = (403, {"error": "forbidden"})
    assert _refused(_vm(writer, personal, _task(desk, scene.wg, writer))) == forbidden
    assert _refused(_vm(writer, personal, _task(desk, own.wg, reader))) == forbidden
    assert _refused(_vm(writer, personal, uuid7())) == (404, {"error": "not_found"})
    team = _stored(writer, _record(writer, "wg", scene.wg))
    assert _refused(_vm(reader, team, _task(desk, scene.wg, reader))) == forbidden
    assert _refused(_vm(reader, personal, task)) == (404, {"error": "not_found"})
    assert _vm(writer, personal, task, minutes=481, checked=False).status_code == 400
    assert _vm(writer, personal, task, minutes=0, checked=False).status_code == 400
    assert _refused(_vm(writer, uuid7(), task)) == (404, {"error": "not_found"})
    assert _vm(writer, "x", task, checked=False).status_code == 403
    writer.browser.post(f"/v1/vault/items/{shared}/revoke", json={})
    assert _refused(_vm(writer, shared, task)) == (409, {"error": "conflict", "detail": {"reason": "revoked"}})
    assert _refused(_vm(writer, shared, None)) == (409, {"error": "conflict", "detail": {"reason": "revoked"}})


def _team_wg(desk: Desk, *writers: Actor) -> str:
    """A further workgroup of the scene's team organization written by `writers` and the admin who created it, the
    scene's device assigned (key epoch 1)."""
    scene = desk.scene
    wg = uuid7()
    scene.draft.add("wg_create", scene.admin, wg=wg, epoch=1)
    for writer in writers:
        scene.draft.add("grant", scene.admin, subject=writer.id, wg=wg, access="write")
    scene.draft.add("device_assign", scene.admin, device=scene.device.id, wg=wg)
    holders = [scene.admin, *writers, scene.device]
    response = scene.draft.post(scene.admin, scene.draft.wraps(scene.admin, "wg", wg, 1, holders))
    assert response.status_code == 200, response.text
    return wg


def _alone(desk: Desk, wg: str, writer: Actor) -> None:
    """The admin who created the workgroup gives up its write access (it keeps the key as an admin of the
    organization, ADR-058): `writer` is its only writer (key epoch 2)."""
    scene = desk.scene
    scene.draft.add("ungrant", scene.admin, subject=scene.admin.id, wg=wg)
    scene.draft.add("rotate", scene.admin, scope="wg", scope_id=wg, epoch=2)
    holders = [scene.admin, writer, scene.device]
    response = scene.draft.post(scene.admin, scene.draft.wraps(scene.admin, "wg", wg, 2, holders))
    assert response.status_code == 200, response.text


def test_a_team_workgroups_item_reaches_the_vms_where_the_owner_alone_writes(desk: Desk) -> None:
    """ADR-904 decision 3: a workgroup's (or organization's) item may be released into the VMs of a task wherever the
    task's owner is the only writer of the task's workgroup and no write release to support exists - also in a team
    organization; a personal item only in the owner's private organization (decision 13)."""
    scene = desk.scene
    writer, reader, admin, device = scene.writer, scene.reader, scene.admin, scene.device
    solo, shared = _team_wg(desk, writer), _team_wg(desk, writer, reader)
    item = _stored(writer, _record(writer, "wg", solo))
    task, session = _placed(desk, solo, writer, device)
    # the admin who created the workgroup still writes it: refused
    assert _refused(_vm(writer, item, task)) == (403, {"error": "forbidden"})
    _alone(desk, solo, writer)
    assert _vm(writer, item, task).status_code == 200
    assert _use(desk, device, item, session, "work_env").status_code == 200
    # an organization's item, released by an admin who alone writes a workgroup of the organization and owns the task
    company = _stored(admin, _record(admin, "org", scene.org, epoch=_org_epoch(desk, scene.org)))
    assert _policy(admin, company, [solo]).status_code == 200
    assert _refused(_vm(admin, company, task)) == (403, {"error": "forbidden"})  # the task is the writer's
    # a write release to support makes another writer: refused at the release and at the use
    _support_writes(desk, _Own(scene.draft, solo, device))
    assert _refused(_vm(writer, item, task)) == (403, {"error": "forbidden"})
    assert _refused(_use(desk, device, item, session, "work_env")) == VM_REFUSED
    desk.fleet.execute("DELETE FROM hub.support_release WHERE wg_id = %s", solo)
    assert _use(desk, device, item, session, "work_env").status_code == 200
    # a workgroup with another writer: refused
    other = _stored(writer, _record(writer, "wg", shared))
    assert _refused(_vm(writer, other, _task(desk, shared, writer))) == (403, {"error": "forbidden"})
    # a personal item stays bound to the owner's private organization
    personal = _stored(writer, _record(writer, "cred", writer.id, kind="api_key"))
    assert _refused(_vm(writer, personal, task)) == (403, {"error": "forbidden"})
    desk.fleet.execute("UPDATE hub.vault_item SET policy_wgs = %s::jsonb WHERE id = %s", json.dumps([solo]), personal)
    desk.fleet.execute(
        "UPDATE hub.vault_item SET vm_task_id = %s, vm_until = %s, vm_set_by = %s WHERE id = %s",
        task,
        desk.hub.clock() + timedelta(hours=1),
        writer.id,
        personal,
    )
    assert _refused(_use(desk, device, personal, session, "work_env"))[1]["detail"] == {"reason": "owner"}


def test_a_personal_item_serves_only_where_its_owner_is_the_only_writer(desk: Desk) -> None:
    """ADR-904 decision 13: a personal item is released only to workgroups of a private organization in which its owner
    is the only member with write access, checked at the release and again at each use (`owner`)."""
    scene = desk.scene
    writer, reader = scene.writer, scene.reader
    personal = _stored(writer, _record(writer, "cred", writer.id, kind="api_key"))
    # a workgroup of a team organization is refused, although the owner writes there
    forbidden = (403, {"error": "forbidden"})
    assert _refused(_policy(writer, personal, [scene.wg])) == forbidden
    # the owner's private organization: its default workgroup and a second one the owner creates
    own = _own(desk)
    draft, second = own.draft, uuid7()
    draft.add("wg_create", writer, wg=second, epoch=1)
    draft.add("device_assign", writer, device=own.device.id, wg=second)
    response = draft.post(writer, draft.wraps(writer, "wg", second, 1, [writer, own.device]))
    assert response.status_code == 200, response.text
    assert _policy(writer, personal, [own.wg, second]).status_code == 200
    session = _placed(desk, own.wg, writer, own.device)[1]
    assert _use(desk, own.device, personal, session).status_code == 200
    # an active write release of the workgroup to support (ADR-096) makes the support people writers too: refused at
    # the release and at each use while it lasts; a read release does not count
    for access, allowed in (("write", False), ("read", True)):
        desk.fleet.execute(
            "INSERT INTO hub.support_release (wg_id, org_id, access, granted_seq, granted_at)"
            " VALUES (%s, %s, %s, 0, now())",
            own.wg,
            draft.id,
            access,
        )
        released = _use(desk, own.device, personal, session)
        assert (released.status_code == 200) is allowed, released.text
        assert (_policy(writer, personal, [own.wg, second]).status_code == 200) is allowed
        desk.fleet.execute("DELETE FROM hub.support_release WHERE wg_id = %s", own.wg)
    assert _use(desk, own.device, personal, session).status_code == 200
    # another user joins the organization after the release (a writer of the default workgroup): it is no longer the
    # owner's private organization, so the hub refuses the next use and a new release in all its workgroups
    session_second = _placed(desk, second, writer, own.device)[1]
    assert _use(desk, own.device, personal, session_second).status_code == 200
    desk.world.join(draft, reader)
    owner = (403, {"error": "forbidden", "detail": {"reason": "owner"}})
    assert _refused(_use(desk, own.device, personal, session)) == owner
    assert _refused(_use(desk, own.device, personal, session_second)) == owner
    assert _refused(_policy(writer, personal, [own.wg, second])) == forbidden
    assert _refused(_policy(writer, personal, [second])) == forbidden
    denied = desk.world.rows("SELECT detail FROM hub.audit WHERE action = 'vault.use' AND result = 'denied'")
    assert denied == [({"tool": "web_request", "reason": "owner"},)] * 3
    # a private organization of another user is never the owner's own, even where the owner is its only writer: the
    # owner of the organization grants the member write on a new workgroup and gives up its own access there
    third = uuid7()
    draft.add("wg_create", writer, wg=third, epoch=1)
    draft.add("grant", writer, subject=reader.id, wg=third, access="write")
    draft.add("device_assign", writer, device=own.device.id, wg=third)
    response = draft.post(writer, draft.wraps(writer, "wg", third, 1, [writer, reader, own.device]))
    assert response.status_code == 200, response.text
    draft.add("ungrant", writer, subject=writer.id, wg=third)
    draft.add("rotate", writer, scope="wg", scope_id=third, epoch=2)
    response = draft.post(writer, draft.wraps(writer, "wg", third, 2, [writer, reader, own.device]))
    assert response.status_code == 200, response.text
    theirs = _stored(reader, _record(reader, "cred", reader.id, kind="api_key"))
    assert _refused(_policy(reader, theirs, [third])) == forbidden
    desk.fleet.execute("UPDATE hub.vault_item SET policy_wgs = %s::jsonb WHERE id = %s", json.dumps([third]), theirs)
    refused = _use(desk, own.device, theirs, _placed(desk, third, reader, own.device)[1])
    assert _refused(refused) == owner


def _confirm(actor: Actor, item: str, session: str, *, checked: bool = True) -> httpx.Response:
    return actor.browser.put(f"/v1/vault/items/{item}/vm/sessions/{session}", json={}, extensions={"contract": checked})


@dataclass(frozen=True)
class _Ssh:
    """An SSH key and an API key of the scene's writer, usable in its private organization, and a session there."""

    own: _Own
    key: str
    token: str
    task: str
    session: str


def _ssh(desk: Desk, private: OrgDraft | None = None) -> _Ssh:
    """`private`: the writer's private organization where the scene has it already."""
    writer = desk.scene.writer
    own = _own(desk, private)
    key = _stored(writer, _record(writer, "cred", writer.id, kind="ssh_key"))
    token = _stored(writer, _record(writer, "cred", writer.id, kind="api_key"))
    for item in (key, token):
        assert _policy(writer, item, [own.wg]).status_code == 200
    task, session = _placed(desk, own.wg, writer, own.device)
    return _Ssh(own, key, token, task, session)


CONFIRM = (403, {"error": "forbidden", "detail": {"reason": "confirm"}})


def test_an_ssh_key_is_forwarded_only_under_the_release_and_the_owners_optional_confirmation(desk: Desk) -> None:
    """ADR-904 decision 9 (stage S1d): the tool `ssh` takes only an `ssh_key` item (an SSH key goes to no other tool of
    a VM), only under the owner's release of S1c, and - when the owner switched it on with the release, never by
    default - only for a session the owner confirmed."""
    writer = desk.scene.writer
    scene = _ssh(desk)
    own, key, token, task, session = scene.own, scene.key, scene.token, scene.task, scene.session
    # without a release: refused like every tool of a VM
    assert _refused(_use(desk, own.device, key, session, "ssh")) == VM_REFUSED
    # released without confirmation (the default): the SSH key is forwarded; an API key is no SSH key and an SSH key is
    # never placed as a value
    for item in (key, token):
        assert _vm(writer, item, task, minutes=60).json()["vm"]["confirm"] is False
    answer = _use(desk, own.device, key, session, "ssh").json()
    # the device carries out how long the decision holds (Review 2 of #921): the hub says it in each answer
    assert (answer["session_vm_only"], answer["valid_seconds"]) == (False, store.SSH_VALID_SECONDS)
    kind = (403, {"error": "forbidden", "detail": {"reason": "kind"}})
    assert _refused(_use(desk, own.device, token, session, "ssh")) == kind
    assert _refused(_use(desk, own.device, key, session, "work_env")) == kind
    # with the owner's confirmation per session: refused until the owner confirms the session, for that session only
    released = _vm(writer, key, task, minutes=60, confirm=True)
    assert released.status_code == 200, released.text
    assert released.json()["vm"]["confirm"] is True
    confirm = CONFIRM
    assert _refused(_use(desk, own.device, key, session, "ssh")) == confirm
    confirmed = _confirm(writer, key, session)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["vm"]["sessions"] == [session]
    assert _confirm(writer, key, session).json()["vm"]["sessions"] == [session]  # a repeat changes nothing
    assert writer.browser.get(f"/v1/vault/items/{key}").json()["vm"]["sessions"] == [session]
    # the answer of a confirmed release says that the key serves only a VM of the session alone (the device carries
    # it out); a release without confirmation and another tool do not
    assert _use(desk, own.device, key, session, "ssh").json()["session_vm_only"] is True
    assert {"session_vm_only", "valid_seconds"}.isdisjoint(_use(desk, own.device, key, session).json())
    assert _use(desk, own.device, token, session, "web_request").status_code == 200
    subagent = _serve(desk, task, own.device, parent=session)
    assert _refused(_use(desk, own.device, key, subagent, "ssh")) == confirm
    # the confirmation concerns SSH only: a web request of the same item is not asked for it
    assert _use(desk, own.device, key, subagent).status_code == 200
    # the release keeps the newest confirmations only
    sessions = [subagent] + [_serve(desk, task, own.device, parent=session) for _ in range(15)]
    for each in sessions:
        assert _confirm(writer, key, each).status_code == 200
    kept = writer.browser.get(f"/v1/vault/items/{key}").json()["vm"]["sessions"]
    assert kept == sessions
    assert session not in kept
    assert _refused(_use(desk, own.device, key, session, "ssh")) == confirm
    assert _use(desk, own.device, key, subagent, "ssh").status_code == 200
    rows = desk.world.rows(
        "SELECT task_id::text, session_id::text, detail FROM hub.audit WHERE action = 'vault.confirm' ORDER BY seq"
    )
    assert rows[0] == (task, session, {"sessions": 1, "confirm": True})
    assert len(rows) == 1 + len(sessions)
    assert rows[-1][2] == {"sessions": 16, "confirm": True}
    denied = desk.world.rows("SELECT detail FROM hub.audit WHERE action = 'vault.use' AND result = 'denied'")
    assert {(detail["tool"], detail["reason"]) for (detail,) in denied} == {
        ("ssh", "vm"),
        ("ssh", "kind"),
        ("work_env", "kind"),
        ("ssh", "confirm"),
    }


def test_a_confirmation_needs_the_owners_running_release_and_a_session_of_its_task(desk: Desk) -> None:
    """ADR-904 decision 9 (stage S1d): only the owner who set a release that has not ended confirms a session, only a
    running session of the released task; a new release starts without confirmations, its end clears the switch."""
    writer = desk.scene.writer
    scene = _ssh(desk)
    own, key, task, session = scene.own, scene.key, scene.task, scene.session
    assert _vm(writer, key, task, confirm=True).status_code == 200
    assert _confirm(writer, key, session).status_code == 200
    # refusals: a session of another task, an unknown or ended one, an invalid ID, an item without a release or with
    # an ended one, a release another user set, a revoked item, a reader of the collection
    missing = (404, {"error": "not_found"})
    other_session = _placed(desk, own.wg, writer, own.device)[1]
    assert _refused(_confirm(writer, key, other_session)) == missing
    assert _refused(_confirm(writer, key, uuid7())) == missing
    assert _refused(_confirm(writer, key, _serve(desk, task, own.device, state="stopped"))) == missing
    assert _confirm(writer, key, "x", checked=False).status_code == 404
    assert _refused(_confirm(desk.scene.reader, key, session)) == missing
    no_release = (409, {"error": "conflict", "detail": {"reason": "vm"}})
    plain = _stored(writer, _record(writer, "cred", writer.id, kind="ssh_key"))
    assert _refused(_confirm(writer, plain, session)) == no_release
    assert _vm(writer, plain, task, confirm=True).status_code == 200
    desk.fleet.execute("UPDATE hub.vault_item SET vm_set_by = %s WHERE id = %s", desk.scene.reader.id, plain)
    assert _refused(_confirm(writer, plain, session)) == (403, {"error": "forbidden"})
    ended = desk.hub.clock() - timedelta(seconds=1)
    desk.fleet.execute("UPDATE hub.vault_item SET vm_until = %s WHERE id = %s", ended, plain)
    assert _refused(_confirm(writer, plain, session)) == no_release
    # a new release starts without confirmations; its end clears the switch
    renewed = _vm(writer, key, task, confirm=True).json()["vm"]
    assert (renewed["confirm"], renewed["sessions"]) == (True, [])
    assert _refused(_use(desk, own.device, key, session, "ssh")) == CONFIRM
    assert _vm(writer, key, None).json() == {"vm": None}
    assert desk.world.rows("SELECT vm_confirm, vm_sessions FROM hub.vault_item WHERE id = %s", key) == [(False, [])]
    writer.browser.post(f"/v1/vault/items/{key}/revoke", json={})
    revoked = (409, {"error": "conflict", "detail": {"reason": "revoked"}})
    assert _refused(_confirm(writer, key, session)) == revoked
    # the switch is audited with the release, never content
    switched = desk.world.rows("SELECT detail FROM hub.audit WHERE action = 'vault.vm' ORDER BY seq")
    assert [detail["confirm"] for (detail,) in switched] == [True, True, True, None]
