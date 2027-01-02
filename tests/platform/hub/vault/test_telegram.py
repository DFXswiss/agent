"""U-HUB-vault-telegram (ADR-904 stage S2b, decisions 8 and 13; 03-api.md sections 4.8 and 6.1): the owner's Telegram
account as a vault item of kind `telegram_account`, used with the tool `telegram` only by the operation it names, the
hub's rate bound and the owner's optional confirmation per message of `telegram.send`, all audited without content."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx

from agent_hub.crypto.ids import uuid7
from agent_hub.vault import telegram
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor, OrgDraft
from tests.platform.hub.vault.test_vault import _Own, _own, _placed, _policy, _record, _refused, _stored

MISSING = (404, {"error": "not_found"})


@dataclass(frozen=True)
class _Scene:
    """The scene's writer with a personal Telegram account item released to its private organization's workgroup for
    the tool `telegram`, and a session of a task there on the organization's device."""

    own: _Own
    item: str
    task: str
    session: str


def _scene(desk: Desk, private: OrgDraft | None = None) -> _Scene:
    """`private`: the writer's private organization where the scene has it already."""
    writer = desk.scene.writer
    own = _own(desk, private)
    item = _stored(writer, _record(writer, "cred", writer.id, kind="telegram_account"))
    assert _policy(writer, item, [own.wg], tools=["telegram"]).status_code == 200
    task, session = _placed(desk, own.wg, writer, own.device)
    return _Scene(own, item, task, session)


def _operation(desk: Desk, session: str, kind: str = "telegram.send", state: str = "accepted", **extra: str) -> str:
    """An operation of the session, registered on the session's device (`executor_id` from `extra`)."""
    operation = uuid7()
    desk.fleet.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, executor_id) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, %s, %s, %s, %s"
        " FROM hub.session WHERE id = %s",
        operation,
        kind,
        state,
        desk.hub.clock(),
        extra.get("executor"),
        session,
    )
    return operation


def _use(desk: Desk, device: Actor, item: str, session: str, operation: str | None, **body: Any) -> httpx.Response:
    sent: dict[str, Any] = {"session_id": session, "tool": "telegram", **body}
    if operation is not None:
        sent["operation_id"] = operation
    return desk.client(device).post(f"/v1/device/vault/items/{item}/use", json=sent)


def _held(answer: httpx.Response) -> tuple[Any, Any]:
    assert answer.status_code == 200, answer.text
    body = answer.json()
    return body["held_until"], body["retry_after_seconds"]


def _send(actor: Actor, item: str, confirm: bool, *, checked: bool = True) -> httpx.Response:
    return actor.browser.put(
        f"/v1/vault/items/{item}/send", json={"confirm": confirm}, extensions={"contract": checked}
    )


def _decide(actor: Actor, item: str, operation: str, allow: bool, *, checked: bool = True) -> httpx.Response:
    return actor.browser.put(
        f"/v1/vault/items/{item}/confirmations/{operation}", json={"allow": allow}, extensions={"contract": checked}
    )


def _held_for(actor: Actor) -> list[dict[str, Any]]:
    answer = actor.browser.get("/v1/me/vault-confirmations")
    assert answer.status_code == 200, answer.text
    return list(answer.json()["confirmations"])


def test_the_tool_telegram_serves_only_an_account_item_for_an_operation_of_the_session(desk: Desk) -> None:
    """The tool `telegram` names an open `telegram.find` or `telegram.send` of the session that the asking device
    executes; it takes only an item of kind `telegram_account`; a find and a send without the owner's confirmation are
    answered at once, and every answer is audited with the operation, never content."""
    scene = _scene(desk)
    own, item, session = scene.own, scene.item, scene.session
    find = _operation(desk, session, "telegram.find")
    assert _held(_use(desk, own.device, item, session, find)) == (None, None)
    send = _operation(desk, session)
    assert _held(_use(desk, own.device, item, session, send)) == (None, None)
    answer = _use(desk, own.device, item, session, send).json()
    assert answer["kind"] == "telegram_account"
    assert {"session_vm_only", "valid_seconds"}.isdisjoint(answer)
    # another tool's answer carries no hold
    assert {"held_until", "retry_after_seconds"}.isdisjoint(
        desk.client(own.device)
        .post(f"/v1/device/vault/items/{item}/use", json={"session_id": session, "tool": "web_request"})
        .json()
    )
    # the operation is required, must be this session's, open, of a Telegram type and executed by the asking device
    response = _use(desk, own.device, item, session, None)
    assert _refused(response) == (400, {"error": "request_invalid", "detail": {"pointers": ["/operation_id"]}})
    other = _placed(desk, own.wg, desk.scene.writer, own.device)[1]
    for operation in (
        uuid7(),
        _operation(desk, other),
        _operation(desk, session, state="succeeded"),
        _operation(desk, session, "web.request"),
        _operation(desk, session, executor=desk.scene.device.id),
    ):
        assert _refused(_use(desk, own.device, item, session, operation)) == MISSING
    # an item of another kind is refused for the tool
    writer = desk.scene.writer
    token = _stored(writer, _record(writer, "cred", writer.id, kind="api_key"))
    assert _policy(writer, token, [own.wg]).status_code == 200
    kind = (403, {"error": "forbidden", "detail": {"reason": "kind"}})
    assert _refused(_use(desk, own.device, token, session, send)) == kind
    rows = desk.world.rows(
        "SELECT result, detail FROM hub.audit WHERE action = 'vault.use' AND detail->>'tool' = 'telegram' ORDER BY seq"
    )
    assert rows == [
        ("ok", {"tool": "telegram", "operation_id": find}),
        ("ok", {"tool": "telegram", "operation_id": send}),
        ("ok", {"tool": "telegram", "operation_id": send}),
        ("denied", {"tool": "telegram", "operation_id": send, "reason": "kind"}),
    ]
    # every send asked about is kept (the rate bound counts them), never its chat or text
    assert desk.world.rows("SELECT confirm_by, until, allow FROM hub.vault_send WHERE operation_id = %s", send) == [
        (None, None, None)
    ]


def test_the_owner_confirms_or_declines_each_held_send(desk: Desk) -> None:
    """Decision 8: with the owner's confirmation per message switched on (never by default), the hub holds every
    `telegram.send` until the owner decided it, at most `CONFIRM_SECONDS`; the device asks again after the hub's
    `retry_after_seconds`; declined is `declined`, run out `unconfirmed`; a find is never held."""
    writer, reader = desk.scene.writer, desk.scene.reader
    scene = _scene(desk)
    own, item, session = scene.own, scene.item, scene.session
    assert writer.browser.get(f"/v1/vault/items/{item}").json()["send"] == {"confirm": False, "set_by": None}
    switched = _send(writer, item, True)
    assert switched.status_code == 200, switched.text
    assert switched.json() == {"send": {"confirm": True, "set_by": writer.id}}
    assert _send(writer, item, True).json() == {"send": {"confirm": True, "set_by": writer.id}}  # a repeat
    assert writer.browser.get(f"/v1/vault/items/{item}").json()["send"] == {"confirm": True, "set_by": writer.id}
    # a find is not held
    assert _held(_use(desk, own.device, item, session, _operation(desk, session, "telegram.find"))) == (None, None)
    # a send is held, asked again without a new audit row, and listed for the owner only
    declined = _operation(desk, session)
    until, again = _held(_use(desk, own.device, item, session, declined))
    assert again == telegram.ASK_AGAIN_SECONDS
    assert _held(_use(desk, own.device, item, session, declined)) == (until, again)
    [listed] = _held_for(writer)
    assert (listed["operation_id"], listed["item_id"], listed["task_id"], listed["session_id"]) == (
        declined,
        item,
        scene.task,
        session,
    )
    assert (listed["until"], listed["allow"], listed["decided_at"]) == (until, None, None)
    assert _held_for(reader) == []
    # declined: refused; the same decision again changes nothing, another one is a conflict
    assert _decide(writer, item, declined, False).json()["confirmation"]["allow"] is False
    assert _decide(writer, item, declined, False).status_code == 200
    assert _refused(_decide(writer, item, declined, True)) == (
        409,
        {"error": "conflict", "detail": {"reason": "decided"}},
    )
    refused = (403, {"error": "forbidden", "detail": {"reason": "declined"}})
    assert _refused(_use(desk, own.device, item, session, declined)) == refused
    assert _held_for(writer) == []
    # confirmed: the device may send
    allowed = _operation(desk, session)
    _held(_use(desk, own.device, item, session, allowed))
    assert _decide(writer, item, allowed, True).status_code == 200
    assert _held(_use(desk, own.device, item, session, allowed)) == (None, None)
    # not decided in time: unconfirmed, and no longer to be decided or listed
    late = _operation(desk, session)
    _held(_use(desk, own.device, item, session, late))
    ran_out = desk.hub.clock() - timedelta(seconds=1)
    desk.fleet.execute(
        "UPDATE hub.vault_send SET asked_at = %s, until = %s WHERE operation_id = %s",
        ran_out - timedelta(seconds=telegram.CONFIRM_SECONDS),
        ran_out,
        late,
    )
    assert _held_for(writer) == []
    unconfirmed = (403, {"error": "forbidden", "detail": {"reason": "unconfirmed"}})
    assert _refused(_use(desk, own.device, item, session, late)) == unconfirmed
    expired = (409, {"error": "conflict", "detail": {"reason": "expired"}})
    assert _refused(_decide(writer, item, late, True)) == expired
    held = desk.world.rows("SELECT detail FROM hub.audit WHERE action = 'vault.use' AND detail ? 'held' ORDER BY seq")
    assert [detail["operation_id"] for (detail,) in held] == [declined, allowed, late]
    decisions = desk.world.rows("SELECT detail FROM hub.audit WHERE action = 'vault.decision' ORDER BY seq")
    assert decisions == [({"operation_id": declined, "allow": False},), ({"operation_id": allowed, "allow": True},)]


def test_a_hold_is_decided_only_by_its_user_while_its_operation_runs(desk: Desk) -> None:
    """An ended operation needs no decision; an unknown one, another person and an invalid ID find nothing; a hold
    belongs to the user who switched the confirmation on; switched off, sends are no longer held."""
    writer, reader = desk.scene.writer, desk.scene.reader
    scene = _scene(desk)
    own, item, session = scene.own, scene.item, scene.session
    assert _send(writer, item, True).status_code == 200
    ended = _operation(desk, session)
    _held(_use(desk, own.device, item, session, ended))
    assert [entry["operation_id"] for entry in _held_for(writer)] == [ended]
    desk.fleet.execute("UPDATE hub.operation SET state = 'failed' WHERE id = %s", ended)
    assert _held_for(writer) == []
    assert _refused(_decide(writer, item, uuid7(), True)) == MISSING
    assert _refused(_decide(reader, item, ended, True)) == MISSING
    assert _decide(writer, item, "x", True, checked=False).status_code == 404
    # a hold belongs to the user who switched the confirmation on: another writer's switch does not let it decide
    desk.fleet.execute("UPDATE hub.vault_send SET confirm_by = %s WHERE operation_id = %s", reader.id, ended)
    assert _refused(_decide(writer, item, ended, True)) == MISSING
    # switched off: sends are no longer held
    assert _send(writer, item, False).json() == {"send": {"confirm": False, "set_by": None}}
    assert _held(_use(desk, own.device, item, session, _operation(desk, session))) == (None, None)
    settings = desk.world.rows("SELECT detail FROM hub.audit WHERE action = 'vault.send' ORDER BY seq")
    assert settings == [({"confirm": True},), ({"confirm": False},)]


def test_the_setting_needs_a_writable_account_item(desk: Desk) -> None:
    """Only a writer of the item's collection switches the confirmation, only for a `telegram_account` that is not
    revoked."""
    writer, reader = desk.scene.writer, desk.scene.reader
    item = _scene(desk).item
    assert _refused(_send(reader, item, True)) == MISSING
    token = _stored(writer, _record(writer, "cred", writer.id, kind="api_key"))
    assert _refused(_send(writer, token, True)) == (409, {"error": "conflict", "detail": {"reason": "kind"}})
    assert _send(writer, "x", True, checked=False).status_code == 403
    writer.browser.post(f"/v1/vault/items/{item}/revoke", json={})
    assert _refused(_send(writer, item, True)) == (409, {"error": "conflict", "detail": {"reason": "revoked"}})
    # a workgroup's account: the setting is audited with the workgroup
    wg_item = _stored(writer, _record(writer, "wg", desk.scene.wg, kind="telegram_account"))
    assert _send(writer, wg_item, True).status_code == 200
    [(wg,)] = desk.world.rows("SELECT wg_id::text FROM hub.audit WHERE action = 'vault.send'")
    assert wg == desk.scene.wg


def test_the_hub_bounds_the_sends_of_one_account_per_minute(desk: Desk) -> None:
    """The hub lets at most `MAX_SENDS_PER_MINUTE` new sends with one item start in a minute (`rate`); a send asked
    about before is not counted again, and a minute later new ones pass."""
    scene = _scene(desk)
    own, item, session = scene.own, scene.item, scene.session
    sends = [_operation(desk, session) for _ in range(telegram.MAX_SENDS_PER_MINUTE)]
    for operation in sends:
        assert _held(_use(desk, own.device, item, session, operation)) == (None, None)
    rate = (403, {"error": "forbidden", "detail": {"reason": "rate"}})
    late = _operation(desk, session)
    assert _refused(_use(desk, own.device, item, session, late)) == rate
    assert _held(_use(desk, own.device, item, session, sends[0])) == (None, None)  # asked about before
    assert _held(_use(desk, own.device, item, session, _operation(desk, session, "telegram.find"))) == (None, None)
    desk.fleet.execute("UPDATE hub.vault_send SET asked_at = asked_at - interval '61 seconds'")
    assert _held(_use(desk, own.device, item, session, late)) == (None, None)


def test_a_personal_account_serves_only_its_owners_tasks(desk: Desk) -> None:
    """Decision 13: the hub refuses the personal account for a task of another person, also for the tool `telegram`."""
    scene = _scene(desk)
    reader = desk.scene.reader
    desk.world.join(scene.own.draft, reader)
    session = _placed(desk, scene.own.wg, reader, scene.own.device)[1]
    owner = (403, {"error": "forbidden", "detail": {"reason": "owner"}})
    assert _refused(_use(desk, scene.own.device, scene.item, session, _operation(desk, session))) == owner
