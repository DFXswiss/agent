"""The agent vault in the hub fake as `agent_hub.vault.routes` and `store` run it (ADR-904 S1a, 03-api.md section
4.8), installed by `HubFake.start` (a rotation of `CK` lists the personal items, `credkey.FURTHER`):

- `items` by ID: the hub's `vault_item` object (metadata, policy and the record as stored);
- `GET /v1/vault/items?scope=&scope_id=&before=&limit=`: one page of a collection, newest first, with `next_before`
  (here the ID of the page's last item; `raw_list` sent as it is instead; every query kept in `lists`);
- `GET /v1/vault/items/{id}`: one item (`404` for an unknown one);
- `PUT /v1/vault/items/{id}`: a record signed by the caller (the user or its agent) under the collection's current
  epoch (`400 epoch_stale`: the user's `CK` epoch, or the scope's epoch in the organization's log), at the stored
  version (`409 version_conflict`); a new item gets the default policy (a workgroup's: its workgroup);
- `PUT /v1/vault/items/{id}/policy` and `POST /v1/vault/items/{id}/revoke`: stored as sent;
- `POST /v1/vault/items/{id}/reveal` (ADR-4749 D7): the person's own identity before a value is given out
  (`reveal_route`);
- `PUT /v1/vault/items/{id}/vm` (ADR-904 S1c): the release for the task, `until` the fake's now plus the minutes, set by
  the caller, or its end (`task_id` null); every body kept in `vm_puts`; with `confirm` (S1d) and no confirmed
  session;
- `PUT /v1/vault/items/{id}/vm/sessions/{session}` (ADR-904 S1d): the session confirmed (`409` without a release); every
  call kept in `confirms`;
- ADR-904 S2b: `PUT /v1/vault/items/{id}/send` (the setting on the item, every body in `sends`), `GET
  /v1/me/vault-confirmations` (the undecided entries of `held`) and `PUT /v1/vault/items/{id}/confirmations/{operation}`
  (decides one of `held`, else `404`); since S2a `held` also carries held `mail.send` entries (subject `mailbox`,
  `item_id` the mailbox), as the hub keeps one hold for both.

`conflicts` answers the next PUTs of a record `409 version_conflict` regardless; `refuse_put` answers them
`403 forbidden`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, cast

from agent_runner.crypto import vault as vault_format
from agent_runner.crypto.errors import CryptoError

from ..hubfake import HubFake, Json, Request, now_ms_text


@dataclass
class Vault:
    items: dict[str, Json] = field(default_factory=dict)
    puts: list[Json] = field(default_factory=list)
    conflicts: int = 0
    refuse_put: bool = False
    raw_list: Json | None = None
    lists: list[dict[str, str]] = field(default_factory=list)
    vm_puts: list[Json] = field(default_factory=list)
    confirms: list[tuple[str, str]] = field(default_factory=list)
    sends: list[Json] = field(default_factory=list)
    """ADR-904 stage S2b: every body of `PUT /v1/vault/items/{id}/send`."""
    held: list[Json] = field(default_factory=list)
    """ADR-904 stage S2b: the held sends (`vault_confirmation` objects); the list answers the undecided ones."""
    reveals: list[tuple[str, Json]] = field(default_factory=list)
    """ADR-4749 D7: the item and the body of every `POST /v1/vault/items/{id}/reveal`."""
    refuse_reveal: bool = False


def state_of(hub: HubFake) -> Vault:
    found = getattr(hub, "adr904_vault", None)
    if found is None:
        found = Vault()
        setattr(hub, "adr904_vault", found)  # noqa: B010
    return cast(Vault, found)


def org_of(hub: HubFake, scope: str, scope_id: str) -> str | None:
    """The organization of a workgroup or organization scope, None for a personal one."""
    if scope == "cred":
        return None
    return next(org.id for org in hub.orgs.values() if scope_id == org.id or scope_id in org.log.state.workgroups)


def store_item(hub: HubFake, record: Json, *, policy: Json | None = None, expires_at: str | None = None) -> str:
    """Seed an item (as stored) with its record."""
    header = record["header"]
    scope, scope_id = header["scope"], header["scope_id"]
    item_id = str(header["id"])
    now = now_ms_text()
    state_of(hub).items[item_id] = {
        "id": item_id,
        "scope": scope,
        "scope_id": scope_id,
        "org_id": org_of(hub, scope, scope_id),
        "kind": header["kind"],
        "version": header["version"],
        "epoch": header["epoch"],
        "expires_at": expires_at,
        "policy": policy or {"wgs": [scope_id] if scope == "wg" else [], "tasks": None, "tools": None},
        "policy_set_at": now,
        "created_at": now,
        "created_by": header["author"],
        "updated_at": now,
        "updated_by": header["author"],
        "revoked_at": None,
        "vm": None,
        "record": record,
    }
    return item_id


def page(rows: list[Json], query: dict[str, str]) -> Json:
    """One page of `rows` (newest first) after the item `before` names, at most `limit` items, with `next_before` and
    the hub's figures of all of `rows` (`counts`)."""
    counts = {"items": len(rows), "revoked": sum(1 for row in rows if row["revoked_at"] is not None)}
    before = query.get("before")
    if before is not None:
        rows = rows[[row["id"] for row in rows].index(before) + 1 :]
    limit = int(query.get("limit", "50"))
    return {
        "items": rows[:limit],
        "next_before": rows[limit - 1]["id"] if len(rows) > limit else None,
        "counts": counts,
    }


def release_route(found: Vault) -> Any:
    """`PUT /v1/vault/items/{id}/vm` (module docstring)."""

    def release(request: Request, body: Json, item_id: str) -> tuple[int, Any]:
        found.vm_puts.append(body)
        item = found.items.get(item_id)
        if item is None:
            return 404, {"error": "not_found"}
        task = body["task_id"]
        until = now_ms_text(timedelta(minutes=int(body.get("minutes", 480))))
        confirm = bool(body.get("confirm", False))
        release = {"task_id": task, "until": until, "set_by": request.user, "confirm": confirm, "sessions": []}
        item["vm"] = None if task is None else release
        return 200, {"vm": item["vm"]}

    return release


def reveal_route(found: Vault) -> Any:
    """`POST /v1/vault/items/{id}/reveal` for the person's own identity (ADR-4749 D7, `agent_hub.vault.reveal`): an
    item of the caller's own personal collection in the stored version answers `{}`; `refuse_reveal` answers the
    agent of an ordinary session. Every body is kept in `reveals`."""

    def reveal(request: Request, body: Json, item_id: str) -> tuple[int, Any]:
        found.reveals.append((item_id, body))
        item = found.items.get(item_id)
        if item is None or (item["scope"], item["scope_id"]) != ("cred", request.user):
            return 404, {"error": "not_found"}
        if found.refuse_reveal:
            return 403, {"error": "forbidden", "detail": {"reason": "human_only"}}
        if body["version"] != item["version"]:
            return 409, {"error": "version_conflict", "detail": {"expected": item["version"]}}
        return 200, {}

    return reveal


def confirm_route(found: Vault) -> Any:
    """`PUT /v1/vault/items/{id}/vm/sessions/{session}` (module docstring)."""

    def confirm(request: Request, body: Json, item_id: str, session_id: str) -> tuple[int, Any]:
        found.confirms.append((item_id, session_id))
        item = found.items.get(item_id)
        if item is None:
            return 404, {"error": "not_found"}
        if item["vm"] is None:
            return 409, {"error": "conflict", "detail": {"reason": "vm"}}
        if session_id not in item["vm"]["sessions"]:
            item["vm"]["sessions"].append(session_id)
        return 200, {"vm": item["vm"]}

    return confirm


def install_telegram(hub: HubFake, found: Vault, path: str) -> None:
    """ADR-904 stage S2b (module docstring): the confirmation per message and the held sends."""

    def send(request: Request, body: Json, item_id: str) -> tuple[int, Any]:
        item = found.items.get(item_id)
        if item is None:
            return 404, {"error": "not_found"}
        found.sends.append(body)
        item["send"] = {"confirm": body["confirm"], "set_by": request.user if body["confirm"] else None}
        return 200, {"send": item["send"]}

    def confirmations(request: Request, body: Any) -> tuple[int, Any]:
        return 200, {"confirmations": [dict(entry) for entry in found.held if entry["allow"] is None]}

    def decide(request: Request, body: Json, item_id: str, operation: str) -> tuple[int, Any]:
        entry = next(
            (entry for entry in found.held if (entry["item_id"], entry["operation_id"]) == (item_id, operation)), None
        )
        if entry is None:
            return 404, {"error": "not_found"}
        entry.update(allow=body["allow"], decided_at=now_ms_text())
        return 200, {"confirmation": dict(entry)}

    hub.add_route("PUT", path + "/send", send)
    hub.add_route("GET", r"/v1/me/vault-confirmations", confirmations)
    hub.add_route("PUT", path + r"/confirmations/(?P<operation>[0-9a-f-]+)", decide)


def install(hub: HubFake) -> None:
    found = state_of(hub)

    def listing(request: Request, body: Any) -> tuple[int, Any]:
        found.lists.append(dict(request.query))
        if found.raw_list is not None:
            return 200, found.raw_list
        scope, scope_id = request.query.get("scope"), request.query.get("scope_id")
        rows = [item for item in found.items.values() if (item["scope"], item["scope_id"]) == (scope, scope_id)]
        return 200, page(rows[::-1], request.query)

    def get(request: Request, body: Any, item_id: str) -> tuple[int, Any]:
        item = found.items.get(item_id)
        return (200, item) if item is not None else (404, {"error": "not_found"})

    def epoch_of(scope: str, scope_id: str, user: str) -> int:
        org = org_of(hub, scope, scope_id)
        if org is None:
            return hub.users[user].cred_epoch
        return hub.orgs[org].log.state.epoch(scope, scope_id)

    def put(request: Request, body: Json, item_id: str) -> tuple[int, Any]:  # noqa: PLR0911
        found.puts.append(body)
        if found.refuse_put:
            return 403, {"error": "forbidden"}
        if found.conflicts:
            found.conflicts -= 1
            return 409, {"error": "version_conflict", "detail": {"expected": 0}}
        record = body["record"]
        header = record["header"]
        user = cast(str, request.user)
        key = hub.users[user].identity.sig_public() if header["author"] == user else hub.agents[header["author"]].sig
        try:
            checked = vault_format.verify_item(record, key)
        except CryptoError:
            return 401, {"error": "signature_invalid"}
        if checked["id"] != item_id:
            return 400, {"error": "request_invalid"}
        if checked["epoch"] != epoch_of(str(checked["scope"]), str(checked["scope_id"]), user):
            return 400, {"error": "epoch_stale"}
        stored = found.items.get(item_id)
        version = 0 if stored is None else int(stored["version"])
        if body["expected_version"] != version or checked["version"] != version + 1:
            return 409, {"error": "version_conflict", "detail": {"expected": version}}
        if stored is None:
            store_item(hub, record, expires_at=body.get("expires_at"))
        else:
            stored.update(record=record, version=checked["version"], epoch=checked["epoch"])
            stored["expires_at"] = body.get("expires_at")
        return 200, {"version": checked["version"]}

    def policy(request: Request, body: Json, item_id: str) -> tuple[int, Any]:
        item = found.items.get(item_id)
        if item is None:
            return 404, {"error": "not_found"}
        item["policy"] = body["policy"]
        return 200, {"policy": body["policy"]}

    def revoke(request: Request, body: Json, item_id: str) -> tuple[int, Any]:
        item = found.items.get(item_id)
        if item is None:
            return 404, {"error": "not_found"}
        item["revoked_at"] = item["revoked_at"] or now_ms_text()
        return 200, {"revoked_at": item["revoked_at"]}

    path = r"/v1/vault/items/(?P<item_id>[0-9a-f-]+)"
    install_telegram(hub, found, path)
    install_released(hub, found, path)
    hub.add_route("GET", r"/v1/vault/items", listing)
    hub.add_route("GET", path, get)
    hub.add_route("PUT", path, put)
    hub.add_route("PUT", path + "/policy", policy)
    hub.add_route("POST", path + "/revoke", revoke)


def install_released(hub: HubFake, found: Vault, path: str) -> None:
    """The release into the VMs of a task, its confirmations, and the report of a shown value (module docstring)."""
    hub.add_route("PUT", path + "/vm", release_route(found))
    hub.add_route("PUT", path + r"/vm/sessions/(?P<session_id>[0-9a-f-]+)", confirm_route(found))
    hub.add_route("POST", path + "/reveal", reveal_route(found))
