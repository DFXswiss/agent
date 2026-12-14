"""Writing to a mailbox in the agent tool (ADR-904 stage S2a, decisions 8 and 13): the SMTP server of a mailbox
(`mailbox add` / `change`), the owner's settings (`mailbox write`) and the held sends with their message in the one
hold of both stages (`vault held`, `vault decide`), against the hub double."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import credentials
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.vault import state_of as vault_state
from .hubfake import HubFake, User
from .test_attention import World
from .test_mailboxes import PASSWORD, body, mailbox_routes, run_add, stored  # noqa: F401 - the fixture


@pytest.fixture
def world(tool: Tool, hub: HubFake, account: User) -> World:
    return World(tool, hub, account)


MESSAGE = {"to": ["alice@example.com"], "cc": ["bob@example.org"], "subject": "Notes", "body": "Hello"}


def _id(tool: Tool, *argv: str, name: str = "office") -> str:
    code, added = run_add(tool, *argv, name=name)
    assert code == 0, added
    return str(added["mailbox_id"])


def test_a_mailbox_gets_an_smtp_server_and_loses_it_again(tool: Tool, hub: HubFake, account: User) -> None:
    plain = _id(tool, name="plain")
    assert "smtp_host" not in stored(hub, account, plain)
    record = _id(tool, "--smtp-host", "smtp.example.com", "--smtp-saves-sent")
    assert {key: stored(hub, account, record)[key] for key in ("smtp_host", "smtp_port", "smtp_saves_sent")} == {
        "smtp_host": "smtp.example.com",
        "smtp_port": 465,
        "smtp_saves_sent": True,
    }
    code, listed = tool.run("mailbox", "list")
    entry = next(item for item in listed["mailboxes"] if item["id"] == record)
    assert (entry["smtp_host"], entry["smtp_port"], entry["smtp_saves_sent"]) == ("smtp.example.com", 465, True)
    assert "smtp_host" not in next(item for item in listed["mailboxes"] if item["id"] == plain)
    code, changed = tool.run("mailbox", "change", "--id", record, "--smtp-port", "2465", "--smtp-saves-sent", "no")
    assert code == 0
    assert changed["changed"] == ["smtp_port", "smtp_saves_sent"]
    assert (stored(hub, account, record)["smtp_port"], stored(hub, account, record)["smtp_saves_sent"]) == (2465, False)
    code, changed = tool.run("mailbox", "change", "--id", plain, "--smtp-host", " smtp.example.org ")
    assert code == 0
    assert stored(hub, account, plain)["smtp_port"] == 465
    code, changed = tool.run("mailbox", "change", "--id", record, "--no-smtp")
    assert code == 0
    assert changed["changed"] == ["smtp_removed"]
    assert not {"smtp_host", "smtp_port", "smtp_saves_sent"} & set(stored(hub, account, record))


@pytest.mark.parametrize(
    "argv",
    [
        ("change", "--no-smtp", "--smtp-port", "25"),
        ("change", "--smtp-port", "25"),
        ("change", "--smtp-saves-sent", "yes"),
    ],
)
def test_an_smtp_setting_without_a_server_is_refused(tool: Tool, account: User, argv: tuple[str, ...]) -> None:
    record = _id(tool)
    code, refused = tool.run("mailbox", argv[0], "--id", record, *argv[1:])
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "smtp")


@pytest.mark.parametrize("argv", [("--smtp-port", "25"), ("--smtp-saves-sent",)])
def test_a_new_mailbox_names_its_smtp_server_first(tool: Tool, account: User, argv: tuple[str, ...]) -> None:
    code, refused = run_add(tool, *argv)
    assert (code, refused["reason"]) == (1, "smtp")


def test_the_body_check_knows_the_smtp_fields() -> None:
    assert credentials.valid_mailbox(body(smtp_host="smtp.example.com", smtp_port=465, smtp_saves_sent=False))
    assert not credentials.valid_mailbox(body(smtp_host="smtp example"))
    assert not credentials.valid_mailbox(body(smtp_port=0))
    assert not credentials.valid_mailbox(body(smtp_saves_sent="yes"))
    # the SMTP sign-in is the IMAP password: a body with the provider's own sign-in (ADR-904 S2c) names no server
    grant = {"token_url": "https://login.example.com/token", "client_id": "client", "refresh_token": "refresh"}
    signed = {key: value for key, value in body().items() if key != "imap_password"} | {"oauth": grant}
    assert credentials.valid_mailbox(signed)
    assert not credentials.valid_mailbox({**signed, "smtp_host": "smtp.example.com", "smtp_port": 465})
    assert not credentials.valid_mailbox({**signed, "smtp_saves_sent": True})


def test_the_owner_sets_how_sessions_write(tool: Tool, hub: HubFake, account: User) -> None:
    record = _id(tool, "--smtp-host", "smtp.example.com")
    assert "smtp_saves_sent" not in stored(hub, account, record)
    code, answer = tool.run("mailbox", "write", "--id", record, "--confirm")
    assert (code, answer) == (0, {"mailbox_id": record, "ok": True, "write": {"business": False, "confirm": True}})
    code, answer = tool.run("mailbox", "write", "--id", record, "--business")
    assert answer["write"] == {"business": True, "confirm": False}
    code, listed = tool.run("mailbox", "list")
    assert listed["mailboxes"][0]["write"] == {"business": True, "confirm": False}
    code, refused = tool.run("mailbox", "write", "--id", uuid7())
    assert code != 0
    assert refused["hub_error"] == "not_found"


def _held(world: World, record: str, operation: str, task: str) -> dict[str, Any]:
    """A `mail.send` held for the owner in the one hold of both stages (`vault_confirmation`, subject `mailbox`)."""
    return {
        "operation_id": operation,
        "subject": "mailbox",
        "item_id": record,
        "task_id": task,
        "session_id": uuid7(),
        "org_id": world.org,
        "wg_id": world.wg,
        "asked_at": "2026-12-11T10:00:00.000Z",
        "until": "2026-12-11T10:15:00.000Z",
        "allow": None,
        "decided_at": None,
    }


def test_the_owner_reads_and_decides_the_held_sends_with_their_message(
    tool: Tool, hub: HubFake, account: User, world: World
) -> None:
    record = _id(tool)
    task = world.task("Write to the customer")
    first, second, unreadable = uuid7(), uuid7(), uuid7()
    world.params_event(
        task, first, {"operation_id": first, "type": "mail.send", "params": {"mailbox": "office", **MESSAGE}}
    )
    world.params_event(
        task,
        second,
        {
            "operation_id": second,
            "type": "mail.send",
            "params": {"mailbox": "office", "to": ["x@example.com"], "subject": "", "body": ""},
        },
    )
    # an event of the same reference that is no mail.send, and one whose params are no object, are not the message
    world.params_event(
        task, unreadable, {"operation_id": unreadable, "type": "mail.draft", "params": {"mailbox": "office"}}
    )
    world.params_event(task, unreadable, {"operation_id": unreadable, "type": "mail.send", "params": "x"})
    # a held Telegram message of stage S2b is listed in the same answer (its message is S2b's to open)
    telegram = {**_held(world, uuid7(), uuid7(), task), "subject": "vault_item"}
    vault_state(hub).held.extend([*(_held(world, record, op, task) for op in (first, second, unreadable)), telegram])
    code, listed = tool.run("vault", "held")
    assert code == 0, listed
    messages = {item["operation_id"]: (item["subject"], item["message"]) for item in listed["confirmations"]}
    assert messages == {
        first: ("mailbox", MESSAGE),
        second: ("mailbox", {"to": ["x@example.com"], "subject": "", "body": ""}),
        unreadable: ("mailbox", None),
        telegram["operation_id"]: ("vault_item", None),
    }
    code, decided = tool.run("vault", "decide", "--operation", first)
    assert code == 0
    assert decided["confirmation"]["allow"] is True
    assert decided["message"] == MESSAGE
    code, decided = tool.run("vault", "decide", "--operation", second, "--id", record, "--deny")
    assert decided["confirmation"]["allow"] is False
    code, listed = tool.run("vault", "held")
    assert [item["operation_id"] for item in listed["confirmations"]] == [unreadable, telegram["operation_id"]]
    code, refused = tool.run("vault", "decide", "--operation", first)
    assert code != 0
    assert refused["error"] == "not_found"
    code, refused = tool.run("vault", "decide", "--operation", unreadable, "--id", uuid7())
    assert refused["error"] == "not_found"
    assert PASSWORD not in str(listed)
    # the mailbox commands of the first draft of stage S2a are gone: the held mails are the vault's held sends
    for gone in ("confirmations", "confirm"):
        assert tool.run("mailbox", gone)[0] != 0


def test_an_operation_held_for_two_own_mailboxes_needs_the_mailbox(
    tool: Tool, hub: HubFake, account: User, world: World
) -> None:
    """One operation may be held for two mailboxes of the same owner (a name resolved again on a retry): `vault decide`
    then needs `--id`, and decides only that mailbox's hold."""
    first, second = _id(tool, name="first"), _id(tool, name="second")
    task, operation = world.task("Write twice"), uuid7()
    vault_state(hub).held.extend(_held(world, record, operation, task) for record in (first, second))
    code, refused = tool.run("vault", "decide", "--operation", operation)
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "id")
    code, decided = tool.run("vault", "decide", "--operation", operation, "--id", second)
    assert (code, decided["confirmation"]["item_id"], decided["confirmation"]["allow"]) == (0, second, True)
    assert [entry["allow"] for entry in vault_state(hub).held] == [None, True]
