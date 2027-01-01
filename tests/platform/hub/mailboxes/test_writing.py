"""U-HUB-mailbox-writing (ADR-904 stage S2a, decisions 8 and 13; rule E-76; 03-api.md sections 4.8 and 6.1): the owner's
settings of the writing operations on a mailbox, the hub's decision on each use by the device that executes a
`mail.draft`, `mail.send` or `mail.label` (a personal mailbox only for the owner's own tasks where the owner alone
writes, a business mailbox wherever it is released, a held send until the owner confirms it) and the owner's
confirmation - audited without content."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
import psycopg
import pytest

from agent_hub.central import store as central
from agent_hub.crypto.ids import uuid7
from agent_hub.operations import jobs as operation_jobs
from agent_hub.vault import hold
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.vault.test_telegram import _operation as telegram_operation
from tests.platform.hub.vault.test_telegram import _scene as telegram_scene
from tests.platform.hub.vault.test_telegram import _send as telegram_send
from tests.platform.hub.vault.test_telegram import _use as telegram_use

KIND = "mailbox"


def _listed(actor: Actor) -> list[dict[str, Any]]:
    """The sends held for the actor: the one list of both subjects (`agent_hub.vault.hold`)."""
    answer = actor.browser.get("/v1/me/vault-confirmations")
    assert answer.status_code == 200, answer.text
    return list(answer.json()["confirmations"])


def _decision(subject: str, operation: str) -> str:
    """The one path that decides a held send, `{id}` its subject (a vault item or a mailbox)."""
    return f"/v1/vault/items/{subject}/confirmations/{operation}"


def _mailbox(desk: Desk, owner: Actor, wgs: list[str]) -> str:
    record = desk.record(owner, KIND, record_id=uuid7())
    response = owner.browser.put(
        f"/v1/mailboxes/{record['header']['id']}", json={"record": record, "expected_version": 0, "use": {"wgs": wgs}}
    )
    assert response.status_code == 200, response.text
    return str(record["header"]["id"])


def _write(actor: Actor, mailbox: str, *, business: bool = False, confirm: bool = False) -> httpx.Response:
    return actor.browser.put(f"/v1/mailboxes/{mailbox}/write", json={"business": business, "confirm": confirm})


def _task(desk: Desk, wg: str, owner: Actor) -> str:
    task, now = uuid7(), desk.hub.clock()
    desk.fleet.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " SELECT %s, org_id, id, %s, 'idle', %s, %s, %s FROM hub.wg WHERE id = %s",
        task,
        owner.id,
        now,
        now,
        now,
        wg,
    )
    return task


def _session(desk: Desk, task: str, device: Actor, state: str = "working") -> str:
    session, now = uuid7(), desk.hub.clock()
    desk.fleet.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " SELECT %s, id, org_id, wg_id, owner_id, %s, 0, %s, %s FROM hub.task WHERE id = %s",
        session,
        device.id,
        state,
        now,
        task,
    )
    return session


def _operation(desk: Desk, session: str, kind: str, state: str = "executing", executor: Actor | None = None) -> str:
    operation, now = uuid7(), desk.hub.clock()
    desk.fleet.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, decided_at, executor_id) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, %s, %s, %s,"
        " %s, %s FROM hub.session WHERE id = %s",
        operation,
        kind,
        state,
        now,
        now,
        None if executor is None else executor.id,
        session,
    )
    return operation


def _use(desk: Desk, device: Actor, mailbox: str, session: str, operation: str) -> httpx.Response:
    return desk.client(device).post(
        f"/v1/device/mailboxes/{mailbox}/write-use", json={"session_id": session, "operation_id": operation}
    )


def _answer(response: httpx.Response) -> tuple[int, Any]:
    return response.status_code, response.json()


def _uses(desk: Desk) -> list[tuple[Any, ...]]:
    return desk.world.rows(
        "SELECT result, target_id, detail, task_id::text, session_id::text, device_id::text FROM hub.audit"
        " WHERE action = 'mail.use' ORDER BY seq"
    )


def _refused(reason: str) -> tuple[int, Any]:
    return 403, {"error": "forbidden", "detail": {"reason": reason}}


NOW: tuple[int, Any] = (200, {"held_until": None, "retry_after_seconds": None})


@dataclass(frozen=True)
class _Own:
    """The writer's private organization: its default workgroup, where the writer alone writes, and a device of it."""

    wg: str
    device: Actor


def _own(desk: Desk) -> _Own:
    draft = desk.world.private_org(desk.scene.writer)
    return _Own(draft.default_wg, desk.fleet.org_device(draft))


def test_the_owner_sets_the_writing_settings_of_an_own_mailbox(desk: Desk) -> None:
    writer, reader, wg = desk.scene.writer, desk.scene.reader, desk.scene.wg
    mailbox = _mailbox(desk, writer, [wg])
    listed = writer.browser.get("/v1/me/mailboxes").json()["mailboxes"]
    assert listed[0]["write"] == {"business": False, "confirm": False}  # no row: both off (E-11)
    assert _answer(_write(writer, mailbox, business=True, confirm=True)) == (
        200,
        {"write": {"business": True, "confirm": True}},
    )
    assert _answer(_write(writer, mailbox, business=True, confirm=True))[0] == 200  # a repeat changes nothing
    assert _answer(_write(writer, mailbox, confirm=True)) == (200, {"write": {"business": False, "confirm": True}})
    assert writer.browser.get("/v1/me/mailboxes").json()["mailboxes"][0]["write"] == {
        "business": False,
        "confirm": True,
    }
    assert [row[5] for row in desk.audit("mail.settings")] == [
        {"business": True, "confirm": True},
        {"business": False, "confirm": True},
    ]
    assert desk.audit("mail.settings")[0][3:5] == ("credential", mailbox)
    # another person's mailbox does not exist for them; a malformed ID neither
    assert _answer(_write(reader, mailbox)) == (404, {"error": "not_found"})
    assert _answer(_write(writer, "not-a-uuid")) == (404, {"error": "not_found"})
    bad = writer.browser.put(
        f"/v1/mailboxes/{mailbox}/write", json={"business": "yes", "confirm": False}, extensions={"contract": False}
    )
    assert bad.status_code == 400
    # rule E-66: the replaced settings are kept in row_history, selected by the mailbox's owner
    [(op, key, old, kind, sel)] = history(desk.hub.pool, "mailbox_write", "update")
    assert (op, key, old["business"], kind, sel) == ("update", {"credential_id": mailbox}, True, "user", writer.id)


def test_a_personal_mailbox_writes_only_for_its_owners_tasks_where_the_owner_alone_writes(desk: Desk) -> None:
    """ADR-904 decision 13, E-72 point 1B: a personal mailbox (the default) serves only its owner's own tasks in a
    workgroup of the owner's private organization in which the owner is the only writer."""
    scene = desk.scene
    writer, reader = scene.writer, scene.reader
    own = _own(desk)
    mailbox = _mailbox(desk, writer, [own.wg, scene.wg])
    session = _session(desk, _task(desk, own.wg, writer), own.device)
    for kind in ("mail.draft", "mail.send", "mail.label"):
        assert _answer(_use(desk, own.device, mailbox, session, _operation(desk, session, kind))) == NOW
    # a task of another person in the same workgroup: never with the owner's personal mailbox
    theirs = _session(desk, _task(desk, own.wg, reader), own.device)
    assert _answer(_use(desk, own.device, mailbox, theirs, _operation(desk, theirs, "mail.send"))) == _refused("owner")
    # the owner's own task in a team organization's workgroup: refused as well
    team = _session(desk, _task(desk, scene.wg, writer), scene.device)
    send = _operation(desk, team, "mail.send")
    assert _answer(_use(desk, scene.device, mailbox, team, send)) == _refused("owner")
    # marked business, the mailbox serves every task of a workgroup it is released to (ADR-099 section 3)
    assert _write(writer, mailbox, business=True).status_code == 200
    assert _answer(_use(desk, scene.device, mailbox, team, send)) == NOW
    assert _answer(_use(desk, own.device, mailbox, theirs, _operation(desk, theirs, "mail.label"))) == NOW
    # a workgroup the mailbox is not released to is refused, business or not
    other = desk.world.private_org(reader)
    device = desk.fleet.org_device(other)
    elsewhere = _session(desk, _task(desk, other.default_wg, reader), device)
    refused = _use(desk, device, mailbox, elsewhere, _operation(desk, elsewhere, "mail.draft"))
    assert _answer(refused) == _refused("workgroup")
    rows = _uses(desk)
    assert [(row[0], row[2].get("action"), row[2].get("reason")) for row in rows] == [
        ("ok", "draft", None),
        ("ok", "send", None),
        ("ok", "label", None),
        ("denied", "send", "owner"),
        ("denied", "send", "owner"),
        ("ok", "send", None),
        ("ok", "label", None),
        ("denied", "draft", "workgroup"),
    ]
    assert rows[0][1] == mailbox
    assert rows[0][3:5] == (
        desk.world.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)[0][0],
        session,
    )
    assert rows[0][5] == own.device.id
    assert all(set(row[2]) <= {"operation_id", "action", "reason", "held"} for row in rows)  # never content


def test_a_use_names_a_writing_operation_of_the_session_the_device_executes(desk: Desk) -> None:
    """`404 not_found` for anything else: another type, an operation that is not open, another session's, one another
    device executes, an unknown mailbox; a device that may not ask for the session is `403`; none is audited."""
    writer, other_device = desk.scene.writer, desk.scene.other_device
    own = _own(desk)
    mailbox = _mailbox(desk, writer, [own.wg])
    task = _task(desk, own.wg, writer)
    session, second = _session(desk, task, own.device), _session(desk, task, own.device)
    not_found = (404, {"error": "not_found"})
    assert _answer(_use(desk, own.device, mailbox, session, _operation(desk, session, "mail.find"))) == not_found
    for state in ("received", "succeeded", "failed"):
        operation = _operation(desk, session, "mail.send", state)
        assert _answer(_use(desk, own.device, mailbox, session, operation)) == not_found
    assert _answer(_use(desk, own.device, mailbox, session, _operation(desk, second, "mail.send"))) == not_found
    assert _answer(_use(desk, own.device, mailbox, session, uuid7())) == not_found
    routed = _operation(desk, session, "mail.send", executor=other_device)
    assert _answer(_use(desk, own.device, mailbox, session, routed)) == not_found
    assert _answer(_use(desk, own.device, uuid7(), session, _operation(desk, session, "mail.send"))) == not_found
    ended = _session(desk, task, own.device, "stopped")
    assert _answer(_use(desk, own.device, mailbox, ended, _operation(desk, ended, "mail.send"))) == not_found
    foreign = _use(desk, desk.stranger_device(), mailbox, session, _operation(desk, session, "mail.send"))
    assert _answer(foreign) == (403, {"error": "forbidden"})
    assert _uses(desk) == []


def test_a_session_on_a_platform_device_writes_only_through_the_central_executor(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule E-62: for a session on a platform device only the central executor the hub routed the operation to may
    write, never the runner device the session runs on (`vault.store.session`)."""
    scene = desk.scene
    writer, device, other = scene.writer, scene.device, scene.other_device
    mailbox = _mailbox(desk, writer, [scene.wg])
    assert _write(writer, mailbox, business=True).status_code == 200
    session = _session(desk, _task(desk, scene.wg, writer), other)
    desk.fleet.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", other.id)
    monkeypatch.setattr(central, "is_executor", lambda _connection, found, _root: str(found) == device.id)
    routed = _operation(desk, session, "mail.send", executor=device)
    assert _answer(_use(desk, other, mailbox, session, routed)) == (403, {"error": "forbidden"})
    assert _answer(_use(desk, device, mailbox, session, routed)) == NOW
    # an operation the hub did not route to the executor is not the executor's to run
    assert _answer(_use(desk, device, mailbox, session, _operation(desk, session, "mail.send"))) == (
        404,
        {"error": "not_found"},
    )


def test_a_send_waits_for_the_owners_confirmation_when_the_owner_asks_for_it(desk: Desk) -> None:  # noqa: PLR0915
    """ADR-904 decision 8: with `confirm` on, the hub holds every `mail.send` until the owner confirms it (at most
    `CONFIRM_SECONDS`); a declined or unconfirmed one is refused; drafts and labels are not held."""
    writer, reader = desk.scene.writer, desk.scene.reader
    own = _own(desk)
    mailbox = _mailbox(desk, writer, [own.wg])
    assert _write(writer, mailbox, confirm=True).status_code == 200
    session = _session(desk, _task(desk, own.wg, writer), own.device)
    assert _answer(_use(desk, own.device, mailbox, session, _operation(desk, session, "mail.draft"))) == NOW
    first = _operation(desk, session, "mail.send")
    held = _use(desk, own.device, mailbox, session, first)
    until = held.json()["held_until"]
    assert held.status_code == 200
    assert until is not None
    # the hub, not the device, says when to ask again (rule E-76) - the one hold's schedule (agent_hub.vault.hold)
    assert held.json()["retry_after_seconds"] == hold.ASK_AGAIN_SECONDS == 5
    assert _answer(_use(desk, own.device, mailbox, session, first)) == (
        200,
        {"held_until": until, "retry_after_seconds": hold.ASK_AGAIN_SECONDS},
    )
    # listed with the held Telegram messages of S2b, naming its subject: the mailbox
    listed = _listed(writer)
    assert [
        (item["operation_id"], item["subject"], item["item_id"], item["session_id"], item["allow"]) for item in listed
    ] == [(first, "mailbox", mailbox, session, None)]
    assert listed[0]["until"] == until
    assert listed[0]["wg_id"] == own.wg
    assert listed[0]["decided_at"] is None
    assert hold.CONFIRM_SECONDS == 900
    assert _listed(reader) == []
    path = _decision(mailbox, first)
    assert _answer(reader.browser.put(path, json={"allow": True})) == (404, {"error": "not_found"})
    assert _answer(writer.browser.put(_decision(mailbox, uuid7()), json={"allow": True}))[0] == 404
    confirmed = writer.browser.put(path, json={"allow": True})
    assert confirmed.status_code == 200
    assert confirmed.json()["confirmation"]["allow"] is True
    assert confirmed.json()["confirmation"]["subject"] == "mailbox"
    assert writer.browser.put(path, json={"allow": True}).json() == confirmed.json()  # the same decision again
    assert _answer(writer.browser.put(path, json={"allow": False})) == (
        409,
        {"error": "conflict", "detail": {"reason": "decided"}},
    )
    assert _answer(_use(desk, own.device, mailbox, session, first)) == NOW
    assert _listed(writer) == []
    # declined: refused, nothing is sent
    second = _operation(desk, session, "mail.send")
    assert _use(desk, own.device, mailbox, session, second).json()["held_until"] is not None
    assert writer.browser.put(_decision(mailbox, second), json={"allow": False}).status_code == 200
    assert _answer(_use(desk, own.device, mailbox, session, second)) == _refused("declined")
    # not decided in time: refused, and too late to confirm
    third = _operation(desk, session, "mail.send")
    assert _use(desk, own.device, mailbox, session, third).json()["held_until"] is not None
    desk.hub.clock.advance(hold.CONFIRM_SECONDS)
    assert _listed(writer) == []
    assert _answer(writer.browser.put(_decision(mailbox, third), json={"allow": True})) == (
        409,
        {"error": "conflict", "detail": {"reason": "expired"}},
    )
    assert _answer(_use(desk, own.device, mailbox, session, third)) == _refused("unconfirmed")
    rows = [(row[0], row[2]) for row in _uses(desk)]
    assert rows == [
        ("ok", {"operation_id": rows[0][1]["operation_id"], "action": "draft"}),
        ("ok", {"operation_id": first, "action": "send", "held": True}),
        ("ok", {"operation_id": first, "action": "send"}),
        ("ok", {"operation_id": second, "action": "send", "held": True}),
        ("denied", {"operation_id": second, "action": "send", "reason": "declined"}),
        ("ok", {"operation_id": third, "action": "send", "held": True}),
        ("denied", {"operation_id": third, "action": "send", "reason": "unconfirmed"}),
    ]
    confirms = desk.audit("mail.confirm")
    assert [row[5] for row in confirms] == [
        {"operation_id": first, "allow": True},
        {"operation_id": second, "allow": False},
    ]
    assert (confirms[0][0], str(confirms[0][1])) == ("user", writer.id)
    assert confirms[0][3:5] == ("credential", mailbox)
    assert desk.audit("vault.decision") == []
    # rule E-66: a decided confirmation keeps its waiting state in row_history, keyed by operation and subject
    kept = history(desk.hub.pool, "vault_send", "update")
    assert [(row[1], row[3], row[4]) for row in kept] == [
        ({"operation_id": first, "subject_id": mailbox}, "wg", own.wg),
        ({"operation_id": second, "subject_id": mailbox}, "wg", own.wg),
    ]


def test_the_held_sends_are_listed_newest_first_and_bounded(desk: Desk) -> None:
    writer = desk.scene.writer
    own = _own(desk)
    mailbox = _mailbox(desk, writer, [own.wg])
    assert _write(writer, mailbox, confirm=True).status_code == 200
    session = _session(desk, _task(desk, own.wg, writer), own.device)
    sends = []
    for _ in range(3):
        sends.append(_operation(desk, session, "mail.send"))
        assert _use(desk, own.device, mailbox, session, sends[-1]).status_code == 200
        desk.hub.clock.advance(1)
    assert [item["operation_id"] for item in _listed(writer)] == sends[::-1]
    assert hold.MAX_CONFIRMATIONS == 100
    # a hold whose operation ended needs no decision any more: it is no longer listed
    desk.fleet.execute("UPDATE hub.operation SET state = 'failed' WHERE id = %s", sends[0])
    assert [item["operation_id"] for item in _listed(writer)] == sends[:0:-1]


def _held_for(actor: Actor) -> list[tuple[str, str]]:
    return [(item["operation_id"], item["item_id"]) for item in _listed(actor)]


@pytest.mark.parametrize("first_mine", [True, False])
def test_every_mailbox_owner_confirms_an_own_hold_of_one_operation(desk: Desk, first_mine: bool) -> None:
    """ADR-904 decision 8: a hold belongs to one operation and one mailbox. An operation that asks for a second
    mailbox (a name chosen again on a retry) gets a hold of its own there, which only that mailbox's owner sees and
    decides; the first owner's confirmation never lets the other mailbox send."""
    scene = desk.scene
    writer, reader = scene.writer, scene.reader
    mine, theirs = _mailbox(desk, writer, [scene.wg]), _mailbox(desk, reader, [scene.wg])
    for owner, mailbox in ((writer, mine), (reader, theirs)):
        assert _write(owner, mailbox, business=True, confirm=True).status_code == 200
    session = _session(desk, _task(desk, scene.wg, writer), scene.device)
    send = _operation(desk, session, "mail.send")
    order = (mine, theirs) if first_mine else (theirs, mine)
    for mailbox in order:
        assert _use(desk, scene.device, mailbox, session, send).json()["held_until"] is not None
    assert _held_for(writer) == [(send, mine)]
    assert _held_for(reader) == [(send, theirs)]
    # each owner decides only an own hold
    assert reader.browser.put(_decision(mine, send), json={"allow": True}).status_code == 404
    assert writer.browser.put(_decision(theirs, send), json={"allow": True}).status_code == 404
    assert writer.browser.put(_decision(mine, send), json={"allow": True}).status_code == 200
    assert _answer(_use(desk, scene.device, mine, session, send)) == NOW
    assert _use(desk, scene.device, theirs, session, send).json()["held_until"] is not None  # still the reader's
    assert reader.browser.put(_decision(theirs, send), json={"allow": False}).status_code == 200
    assert _answer(_use(desk, scene.device, theirs, session, send)) == _refused("declined")
    assert _answer(_use(desk, scene.device, mine, session, send)) == NOW
    holds = desk.world.rows(
        "SELECT subject, item_id, mailbox_id::text, confirm_by::text, allow FROM hub.vault_send"
        " WHERE operation_id = %s",
        send,
    )
    expected = [("mailbox", None, mine, writer.id, True), ("mailbox", None, theirs, reader.id, False)]
    assert sorted(holds) == sorted(expected)


def test_held_mails_and_telegram_messages_share_one_hold_one_list_and_one_decision(desk: Desk) -> None:
    """ADR-904 decision 8, one hold for both stages (`agent_hub.vault.hold`): a `mail.send` held for a mailbox's owner
    and a `telegram.send` held for the user who switched a Telegram account item's confirmation on are listed together
    by `GET /v1/me/vault-confirmations`, each naming its subject, and decided through the same
    `PUT /v1/vault/items/{id}/confirmations/{operation}` - audited as `mail.confirm` or `vault.decision` - while the
    rate bound of `telegram.send` counts only the item's own sends."""
    writer = desk.scene.writer
    tg = telegram_scene(desk)
    own, session = tg.own, tg.session
    assert telegram_send(writer, tg.item, True).status_code == 200
    message = telegram_operation(desk, session)
    assert telegram_use(desk, own.device, tg.item, session, message).json()["held_until"] is not None
    mailbox = _mailbox(desk, writer, [own.wg])
    assert _write(writer, mailbox, confirm=True).status_code == 200
    mail = _operation(desk, session, "mail.send")
    desk.hub.clock.advance(1)
    assert _use(desk, own.device, mailbox, session, mail).json()["held_until"] is not None
    assert [(item["operation_id"], item["subject"], item["item_id"]) for item in _listed(writer)] == [
        (mail, "mailbox", mailbox),
        (message, "vault_item", tg.item),
    ]
    # the subject of the path decides which rights are checked: a mailbox's hold is not decided as the item's
    assert writer.browser.put(_decision(tg.item, mail), json={"allow": True}).status_code == 404
    assert writer.browser.put(_decision(mailbox, message), json={"allow": True}).status_code == 404
    assert writer.browser.put(_decision(mailbox, mail), json={"allow": True}).json()["confirmation"]["subject"] == (
        "mailbox"
    )
    decided = writer.browser.put(_decision(tg.item, message), json={"allow": False}).json()["confirmation"]
    assert (decided["subject"], decided["item_id"], decided["allow"]) == ("vault_item", tg.item, False)
    assert _listed(writer) == []
    assert _answer(_use(desk, own.device, mailbox, session, mail)) == NOW
    assert telegram_use(desk, own.device, tg.item, session, message).json() == {
        "error": "forbidden",
        "detail": {"reason": "declined"},
    }
    assert [row[5] for row in desk.audit("mail.confirm")] == [{"operation_id": mail, "allow": True}]
    assert [row[5] for row in desk.audit("vault.decision")] == [{"operation_id": message, "allow": False}]
    # the rate bound of telegram.send counts the item's sends only, never a held mail
    rows = desk.world.rows(
        "SELECT subject, item_id::text, mailbox_id::text FROM hub.vault_send WHERE session_id = %s ORDER BY asked_at",
        session,
    )
    assert rows == [("vault_item", tg.item, None), ("mailbox", None, mailbox)]


def _shown(desk: Desk, task: str) -> tuple[Any, ...]:
    """The stored state of the task, the causes of its waits, and its record with the person it names."""
    [row] = desk.world.rows(
        "SELECT t.state, t.state_reason, t.waits, a.category, a.reason, a.ref_id::text, a.since, a.wait_until"
        " FROM hub.task t JOIN hub.task_attention a ON a.task_id = t.id WHERE t.id = %s",
        task,
    )
    return (row[0], row[1], [wait["cause"] for wait in row[2]], *row[3:])


def test_a_held_send_is_a_wait_for_the_confirming_person_and_never_work(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    """ADR-4759 (KONZEPT E-106), for both kinds of a held send: the request that begins the hold and the one that
    decides it store what the task shows; the end of a hold nobody decided is brought along by the job."""
    writer = desk.scene.writer
    tg = telegram_scene(desk)
    own, session, task = tg.own, tg.session, tg.task
    context = desk.hub.app.state.hub
    assert telegram_send(writer, tg.item, True).status_code == 200
    mailbox = _mailbox(desk, writer, [own.wg])
    assert _write(writer, mailbox, confirm=True).status_code == 200
    desk.fleet.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    working: tuple[Any, ...] = ("working", None, [], "working", "operation")
    for kind in ("mail.send", "telegram.send"):
        subject = mailbox if kind == "mail.send" else tg.item

        def ask(operation: str, kind: str = kind) -> httpx.Response:
            if kind == "mail.send":
                return _use(desk, own.device, mailbox, session, operation)
            return telegram_use(desk, own.device, tg.item, session, operation)

        desk.hub.clock.advance(1)
        send, begun = _operation(desk, session, kind), desk.hub.clock()
        assert ask(send).json()["held_until"] is not None
        held = ("pending", "confirmation", ["confirmation"], "needs_decision", "confirmation", writer.id, begun)
        assert _shown(desk, task) == (*held, begun + timedelta(seconds=hold.CONFIRM_SECONDS))
        # decided: the device carries it out, and the task works from the decision on
        assert writer.browser.put(_decision(subject, send), json={"allow": True}).status_code == 200
        assert _shown(desk, task)[:5] == working
        desk.fleet.execute("UPDATE hub.operation SET state = 'succeeded' WHERE id = %s", send)
        # beside a turn of the agent the task works, and the record still asks the person
        desk.fleet.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", session)
        late = _operation(desk, session, kind)
        assert ask(late).json()["held_until"] is not None
        beside = ("working", None, ["confirmation"], "needs_decision", "confirmation", writer.id)
        assert _shown(desk, task)[:6] == beside
        assert operation_jobs.settle_lagging(context) == 0  # the event path lost nothing
        # nobody decided in time: the job ends the wait and logs no defect of the event path
        desk.hub.clock.advance(hold.CONFIRM_SECONDS)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
            assert operation_jobs.settle_lagging(context) == 1
        assert operation_jobs.LAGGING_METRIC not in caplog.text
        assert _shown(desk, task)[:5] == ("working", None, [], "working", "working")
        desk.fleet.execute("UPDATE hub.operation SET state = 'failed' WHERE id = %s", late)
        desk.fleet.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)


def test_switching_confirm_off_never_releases_a_held_declined_or_expired_send(desk: Desk) -> None:
    """A send asked about before is answered from its hold whatever `confirm` says now (Review 2 of #967, as S2b's
    `telegram.decide`): with the setting switched off a held send stays held, a declined one declined and one that ran
    out unconfirmed; only a first ask after the change acts at once."""
    writer = desk.scene.writer
    own = _own(desk)
    mailbox = _mailbox(desk, writer, [own.wg])
    assert _write(writer, mailbox, confirm=True).status_code == 200
    session = _session(desk, _task(desk, own.wg, writer), own.device)
    expired = _operation(desk, session, "mail.send")
    assert _use(desk, own.device, mailbox, session, expired).json()["held_until"] is not None
    desk.hub.clock.advance(hold.CONFIRM_SECONDS)
    held, declined = _operation(desk, session, "mail.send"), _operation(desk, session, "mail.send")
    until = _use(desk, own.device, mailbox, session, held).json()["held_until"]
    assert _use(desk, own.device, mailbox, session, declined).json()["held_until"] is not None
    assert writer.browser.put(_decision(mailbox, declined), json={"allow": False}).status_code == 200
    assert _write(writer, mailbox, confirm=False).status_code == 200
    assert _answer(_use(desk, own.device, mailbox, session, held)) == (
        200,
        {"held_until": until, "retry_after_seconds": hold.ASK_AGAIN_SECONDS},
    )
    assert _answer(_use(desk, own.device, mailbox, session, declined)) == _refused("declined")
    assert _answer(_use(desk, own.device, mailbox, session, expired)) == _refused("unconfirmed")
    assert _answer(_use(desk, own.device, mailbox, session, _operation(desk, session, "mail.send"))) == NOW
    # still decided by its owner: confirmed, the held send goes
    assert writer.browser.put(_decision(mailbox, held), json={"allow": True}).status_code == 200
    assert _answer(_use(desk, own.device, mailbox, session, held)) == NOW


def test_a_mailbox_whose_owner_lost_the_workgroup_writes_nothing_there(desk: Desk) -> None:
    """Step 4 of `writing`: the release mirror still names the workgroup, but the owner's access to it ended (ungranted
    after the release) - every writing use is refused `workgroup`."""
    scene = desk.scene
    writer, reader, admin, draft = scene.writer, scene.reader, scene.admin, scene.draft
    mailbox = _mailbox(desk, reader, [scene.wg])
    assert _write(reader, mailbox, business=True).status_code == 200
    session = _session(desk, _task(desk, scene.wg, writer), scene.device)
    assert _answer(_use(desk, scene.device, mailbox, session, _operation(desk, session, "mail.draft"))) == NOW
    draft.add("ungrant", admin, subject=reader.id, wg=scene.wg)
    draft.add("rotate", admin, scope="wg", scope_id=scene.wg, epoch=2)
    wraps = draft.wraps(admin, "wg", scene.wg, 2, [admin, writer, scene.device, scene.other_device])
    assert draft.post(admin, wraps).status_code == 200
    for kind in ("mail.draft", "mail.send", "mail.label"):
        refused = _use(desk, scene.device, mailbox, session, _operation(desk, session, kind))
        assert _answer(refused) == _refused("workgroup")


def test_a_held_mail_is_decided_only_while_its_owner_owns_the_mailbox(desk: Desk) -> None:
    """The one decision path checks a held mail's subject as the caller's own mailbox (`mailboxes.store.own`), not only
    the user the hold waits for: a hold whose user does not own the mailbox, and one whose mailbox record was deleted,
    are `404` and stay undecided."""
    writer, reader = desk.scene.writer, desk.scene.reader
    own = _own(desk)
    mailbox = _mailbox(desk, writer, [own.wg])
    assert _write(writer, mailbox, confirm=True).status_code == 200
    session = _session(desk, _task(desk, own.wg, writer), own.device)
    send = _operation(desk, session, "mail.send")
    assert _use(desk, own.device, mailbox, session, send).json()["held_until"] is not None
    # a hold that waits for another user than the mailbox's owner is not that user's to decide
    desk.fleet.execute("UPDATE hub.vault_send SET confirm_by = %s WHERE operation_id = %s", reader.id, send)
    assert _answer(reader.browser.put(_decision(mailbox, send), json={"allow": True})) == (404, {"error": "not_found"})
    desk.fleet.execute("UPDATE hub.vault_send SET confirm_by = %s WHERE operation_id = %s", writer.id, send)
    # a deleted mailbox: its hold is not decided any more
    assert writer.browser.delete(f"/v1/mailboxes/{mailbox}").status_code == 200
    assert _answer(writer.browser.put(_decision(mailbox, send), json={"allow": True})) == (404, {"error": "not_found"})
    assert desk.world.rows("SELECT allow FROM hub.vault_send WHERE operation_id = %s", send) == [(None,)]
    assert desk.audit("mail.confirm") == []


def test_two_first_asks_at_once_hold_the_send_once(desk: Desk) -> None:
    """Two asks of the executing device for one `mail.send` and mailbox that arrive together (a retry while the first
    is still open): the hub serialises them on the hold's lock (`hold.lock`), so the second finds the first one's hold -
    one row, one audited hold, both answered `held_until` - instead of a second insert the primary key refuses."""
    writer = desk.scene.writer
    own = _own(desk)
    mailbox = _mailbox(desk, writer, [own.wg])
    assert _write(writer, mailbox, confirm=True).status_code == 200
    session = _session(desk, _task(desk, own.wg, writer), own.device)
    send = _operation(desk, session, "mail.send")
    answers: list[httpx.Response] = []
    threads = [
        threading.Thread(target=lambda: answers.append(_use(desk, own.device, mailbox, session, send)))
        for _ in range(2)
    ]
    with desk.hub.pool.connection() as blocker, blocker.transaction():
        # hold the lock while both asks start, so both pass every step before it and wait there together; the lock
        # ends with this transaction
        blocker.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"vault_send:{mailbox}",))
        for thread in threads:
            thread.start()
        # released as soon as both asks wait for the blocker's own lock (`pg_locks`, never a lock of another test's
        # database on the same server), not after a fixed sleep that made each wait a hub statement over the budget
        # (`tests/platform/hub/statement_budget.py`)
        waits = (
            "SELECT count(*) FROM pg_locks w JOIN pg_locks h ON h.pid = %s AND h.granted AND h.locktype = 'advisory'"
            " AND (w.database, w.classid, w.objid, w.objsubid) = (h.database, h.classid, h.objid, h.objsubid)"
            " WHERE NOT w.granted"
        )
        deadline = time.monotonic() + 10
        with desk.hub.pool.connection() as probe:
            while (probe.execute(waits, (blocker.info.backend_pid,)).fetchone() or (0,))[0] < len(threads):
                assert time.monotonic() < deadline, "the two asks never both waited for the hold's lock"
                time.sleep(0.002)
    for thread in threads:
        thread.join(timeout=30)
    assert [answer.status_code for answer in answers] == [200, 200], [answer.text for answer in answers]
    assert answers[0].json() == answers[1].json()
    assert answers[0].json()["held_until"] is not None
    assert desk.world.rows("SELECT count(*) FROM hub.vault_send WHERE operation_id = %s", send) == [(1,)]
    assert [row[2] for row in _uses(desk)] == [{"operation_id": send, "action": "send", "held": True}]


def test_a_hold_names_exactly_one_subject(desk: Desk) -> None:
    """The table refuses a hold without its subject's ID, with both IDs, of another subject and a mailbox's hold
    without its user; the subject's ID is always the one that is set (migration `20261212090949_hold_subjects`)."""
    tg = telegram_scene(desk)
    operation = telegram_operation(desk, tg.session)
    insert = (
        "INSERT INTO hub.vault_send (operation_id, subject, item_id, mailbox_id, org_id, wg_id, task_id, session_id,"
        " asked_at, confirm_by, until) SELECT o.id, %s, %s, %s, o.org_id, o.wg_id, o.task_id, o.session_id, now(), %s,"
        " now() + interval '1 minute' FROM hub.operation o WHERE o.id = %s"
    )
    writer = desk.scene.writer.id
    for subject, item, mailbox, confirm_by in (
        ("mailbox", None, None, writer),
        ("mailbox", tg.item, uuid7(), writer),
        ("vault_item", None, uuid7(), writer),
        ("mailbox", None, uuid7(), None),
        ("credential", None, uuid7(), writer),
    ):
        with pytest.raises((psycopg.errors.CheckViolation, psycopg.errors.NotNullViolation)):
            desk.fleet.execute(insert, subject, item, mailbox, confirm_by, operation)
    # the insert of the previous hub release (S2b's, without a subject) still holds a send of its item
    desk.fleet.execute(
        "INSERT INTO hub.vault_send (operation_id, item_id, org_id, wg_id, task_id, session_id, asked_at)"
        " SELECT o.id, %s, o.org_id, o.wg_id, o.task_id, o.session_id, now() FROM hub.operation o WHERE o.id = %s",
        tg.item,
        operation,
    )
    assert desk.world.rows(
        "SELECT subject, subject_id::text, mailbox_id FROM hub.vault_send WHERE operation_id = %s", operation
    ) == [("vault_item", tg.item, None)]
