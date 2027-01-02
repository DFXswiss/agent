"""`agent-platform telegram inbox|send` (ADR-5556): the agent with full access reads what the linked Telegram account
wrote to the person's bot and writes to the linked chats.

The hub fake answers `GET /v1/me/telegram/inbox` in the contract's form (checked here) with envelopes a platform device
of the fake sealed to the agent's own key, and takes the device request `telegram.message` as the hub does
(`fakes.relay`). What the hub itself decides - who the agent with full access is - is tested at the hub
(`tests/platform/hub/telegram/test_agent_inbox.py`); this suite holds what the tool checks and shows.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_platform import devicereq
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.request import ENC_ALG, seal_response
from agent_runner.telegram.forms import INBOX_MAX_TEXT, MESSAGE_MAX_TEXT

from .conftest import Tool
from .fakes import telegram as fake
from .fakes.relay import newest_main_device, opened, respond
from .fakes.relay import relay as relay_of
from .hubfake import AgentRow, HubFake, Json, Request, User, now_ms_text
from .seeding import assign_device
from .test_telegram_bot import connect, hosted

CANARY = "canary-7f3e what the person wrote"
RESPONSE = "api/me-telegram-inbox-get.response.json"
CHAT = 5001


@dataclass
class Inbox:
    rows: list[Json] = field(default_factory=list)
    """The stored messages of the agent, oldest first."""
    channel: Json | None = None
    """The `channel` of the answer instead of the derived one."""
    refusal: tuple[int, Json] | None = None
    raw: object = None
    """A whole answer instead of the derived one (a hub of another shape)."""
    checked: bool = True
    """The derived answer is checked against the contract (False: the rows hold forged envelopes on purpose)."""
    asked: list[dict[str, str]] = field(default_factory=list)


@pytest.fixture(autouse=True)
def routes(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    fake.install(hub)


@pytest.fixture
def inbox(hub: HubFake) -> Inbox:
    found = Inbox()

    def route(request: Request, body: Any) -> tuple[int, Any]:
        found.asked.append(dict(request.query))
        if found.refusal is not None:
            return found.refusal
        if found.raw is not None:
            return 200, found.raw
        user = str(request.user)
        device = newest_main_device(hub, user)
        served = {"state": "served" if device else "no_device", "device_id": device}
        channel = served if user in fake.state(hub).use else {"state": "no_bot", "device_id": None}
        after, limit = int(request.query.get("after", "0")), int(request.query.get("limit", "50"))
        rows = [row for row in found.rows if row["seq"] > after]
        page = rows[:limit]
        answer = {
            "messages": page,
            "next": page[-1]["seq"] if len(rows) > limit else None,
            "channel": found.channel or channel,
        }
        if found.checked:
            fake.contracts().validate(RESPONSE, answer)
        return 200, answer

    hub.add_route("GET", r"/v1/me/telegram/inbox", route)
    return found


def agent_of(hub: HubFake, user: User) -> AgentRow:
    [row] = [row for row in hub.agents.values() if row.user == user.id]
    return row


def entry(text: str | None = CANARY, kind: str = "text", **changed: object) -> Json:
    found = {"kind": kind, "text": text, "truncated": False, "chat_id": CHAT, "user_id": 7001, "date": 1795000000}
    return {**found, **changed}


def stored(
    hub: HubFake,
    inbox: Inbox,
    person: User,
    device: str,
    body: object,
    **forged: Any,
) -> Json:
    """A message as the hub stores it: sealed by `device` to the agent's own key; `forged` changes the header
    (`user`, `kind`, `in_reply_to`, `seq`, `final`), the signing device (`sign_with`), the key it is sealed to (`to`)
    or the ID the hub names for it (`row_id`)."""
    agent = agent_of(hub, person)
    event = uuid7()
    header = {
        "v": 1,
        "id": event,
        "user": forged.get("user", agent.id),
        "device": device,
        "kind": forged.get("kind", "telegram.inbox"),
        "in_reply_to": forged.get("in_reply_to", event),
        "seq": forged.get("seq", 1),
        "final": forged.get("final", True),
        "ts": now_ms_text(),
        "enc_alg": ENC_ALG,
    }
    signer = hub.platform_devices[forged.get("sign_with", device)].sig
    envelope = seal_response(header, forged.get("to", agent.kem), body_json(body), signer)
    row = {
        "seq": len(inbox.rows) + 1,
        "id": forged.get("row_id", event),
        "device_id": device,
        "created_at": now_ms_text(),
        "envelope": envelope,
    }
    inbox.rows.append(row)
    return row


def served(tool: Tool, hub: HubFake, user: User) -> str:
    """The person has a bot, and a device runs the hosted orchestrator: the device that serves the channel."""
    _org, _wg, device = assign_device(tool, hub, user)
    assert connect(tool, "--confirm-notice")[0] == 0
    hosted(hub, user, device)
    return device


# --- inbox -----------------------------------------------------------------------------------------------------------


def test_the_agent_reads_what_the_device_sealed_to_its_own_key(
    tool: Tool, hub: HubFake, account: User, inbox: Inbox
) -> None:
    device = served(tool, hub, account)
    first = stored(hub, inbox, account, device, entry())
    stored(hub, inbox, account, device, entry(None, "voice"))
    stored(hub, inbox, account, device, entry("the caption", "file", truncated=True))
    code, found = tool.run("telegram", "inbox")
    assert code == 0, found
    assert found["channel"] == {"state": "served", "device_id": device, "next_step": None}
    assert (found["after"], found["more"]) == (3, False)
    shown = found["messages"]
    assert shown[0] == {
        "seq": 1,
        "id": first["id"],
        "device_id": device,
        "created_at": first["created_at"],
        "status": "verified",
        "kind": "text",
        "text": CANARY,
        "truncated": False,
        "user_id": 7001,
        "date": 1795000000,
    }
    assert [(item["kind"], item["text"], item["truncated"]) for item in shown[1:]] == [
        ("voice", None, False),
        ("file", "the caption", True),
    ]
    assert str(CHAT) not in json.dumps(found)  # the chat is not shown, as `telegram status` shows none
    assert inbox.asked == [{"after": "0", "limit": "50"}]


def test_the_inbox_is_read_in_pages(tool: Tool, hub: HubFake, account: User, inbox: Inbox) -> None:
    device = served(tool, hub, account)
    for number in range(3):
        stored(hub, inbox, account, device, entry(f"message {number}"))
    code, first = tool.run("telegram", "inbox", "--limit", "2")
    assert (code, first["after"], first["more"]) == (0, 2, True)
    assert [item["text"] for item in first["messages"]] == ["message 0", "message 1"]
    code, rest = tool.run("telegram", "inbox", "--after", "2", "--limit", "2")
    assert (code, rest["after"], rest["more"]) == (0, 3, False)
    assert [item["text"] for item in rest["messages"]] == ["message 2"]
    code, none = tool.run("telegram", "inbox", "--after", "3")
    assert (code, none["messages"], none["after"], none["more"]) == (0, [], 3, False)
    for wrong in (("--limit", "0"), ("--limit", "101"), ("--after", "-1")):
        assert tool.run("telegram", "inbox", *wrong)[0] != 0
    assert len(inbox.asked) == 3


@pytest.mark.parametrize(
    ("forged", "code"),
    [
        ({"sign_with": "other"}, None),  # the signature's own code
        ({"to": "person"}, "decrypt_failed"),
        ({"user": "person"}, "header_invalid"),
        ({"kind": "telegram.link"}, "header_invalid"),
        ({"in_reply_to": "other"}, "header_invalid"),
        ({"row_id": "other"}, "header_invalid"),
        ({"seq": 2}, "header_invalid"),
        ({"final": False}, "header_invalid"),
    ],
    ids=["other_device", "other_key", "other_agent", "other_kind", "other_event", "other_id", "seq", "not_final"],
)
def test_an_envelope_that_does_not_verify_is_never_shown_as_content(
    tool: Tool, hub: HubFake, account: User, inbox: Inbox, *, forged: dict[str, Any], code: str | None
) -> None:
    device = served(tool, hub, account)
    inbox.checked = False  # a hub that serves what its own contract would not let it store
    other_device, _seq = hub.certify_device()
    values = {"other": uuid7(), "person": account.id}
    changed = {name: values.get(value, value) if isinstance(value, str) else value for name, value in forged.items()}
    if "sign_with" in changed:
        changed["sign_with"] = other_device
    if "to" in changed:
        changed["to"] = account.identity.kem_public()
    stored(hub, inbox, account, device, entry(), **changed)
    good = stored(hub, inbox, account, device, entry("the next one"))
    rc, found = tool.run("telegram", "inbox")
    assert rc == 0, found
    bad, fine = found["messages"]
    assert bad["status"] == "unverifiable"
    assert bad["code"] == code if code is not None else bad["code"] not in ("", "header_invalid", "decrypt_failed")
    assert set(bad) == {"seq", "id", "device_id", "created_at", "status", "code"}
    assert (fine["status"], fine["text"], fine["id"]) == ("verified", "the next one", good["id"])
    assert "canary" not in json.dumps(found)


@pytest.mark.parametrize(
    "body",
    [
        entry("x" * (INBOX_MAX_TEXT + 1)),
        entry(""),
        entry(kind="video"),
        entry(truncated=1),
        entry(user_id=0),
        entry(date=-1),
        {**entry(), "file": "bytes"},
        {name: value for name, value in entry().items() if name != "truncated"},
        [entry()],
        "text",
    ],
    ids=["too_long", "empty", "kind", "truncated", "user", "date", "more", "less", "list", "string"],
)
def test_an_entry_of_another_form_is_not_shown(
    tool: Tool, hub: HubFake, account: User, inbox: Inbox, body: object
) -> None:
    device = served(tool, hub, account)
    stored(hub, inbox, account, device, body)
    rc, found = tool.run("telegram", "inbox")
    assert rc == 0, found
    [shown] = found["messages"]
    assert (shown["status"], shown["code"]) == ("unverifiable", "params_invalid")
    assert "text" not in shown


def test_a_message_of_a_device_the_logs_do_not_name_is_unverifiable(
    tool: Tool, hub: HubFake, account: User, inbox: Inbox
) -> None:
    served(tool, hub, account)
    stranger, _seq = hub.certify_device()  # certified, assigned to no workgroup of the person
    stored(hub, inbox, account, stranger, entry())
    rc, found = tool.run("telegram", "inbox")
    assert rc == 0, found
    [shown] = found["messages"]
    assert (shown["status"], shown["code"]) == ("unverifiable", "device_not_assigned")
    assert "canary" not in json.dumps(found)


def test_no_bot_and_no_serving_device_are_answers_with_their_next_step(
    tool: Tool, hub: HubFake, account: User, inbox: Inbox
) -> None:
    """Neither is a refusal: the command succeeds and says why nothing arrives and what helps."""
    code, found = tool.run("telegram", "inbox")
    assert (code, found["messages"]) == (0, [])
    assert (found["channel"]["state"], found["channel"]["device_id"]) == ("no_bot", None)
    assert "telegram connect" in found["channel"]["next_step"]
    assert connect(tool, "--confirm-notice")[0] == 0
    code, found = tool.run("telegram", "inbox")
    assert (code, found["messages"]) == (0, [])
    assert (found["channel"]["state"], found["channel"]["device_id"]) == ("no_device", None)
    assert "hosted orchestrator" in found["channel"]["next_step"]
    assert "error" not in found


def test_a_refusal_of_the_hub_stays_the_hubs(tool: Tool, hub: HubFake, account: User, inbox: Inbox) -> None:
    inbox.refusal = (403, {"error": "forbidden"})
    code, refused = tool.run("telegram", "inbox")
    assert (code, refused["error"], refused["hub_error"]) == (1, "hub_refused", "forbidden")


@pytest.mark.parametrize(
    "answer",
    [
        {"messages": [], "next": None},
        {"messages": [], "next": None, "channel": {"state": "open", "device_id": None}},
        {"messages": [], "next": None, "channel": {"state": "served", "device_id": None}},
        {"messages": [], "next": None, "channel": {"state": "no_device", "device_id": str(uuid7())}},
        {"messages": [], "next": 4, "channel": {"state": "no_bot", "device_id": None}},
        {"messages": [{"seq": 0}], "next": None, "channel": {"state": "no_bot", "device_id": None}},
        {"messages": "none", "next": None, "channel": {"state": "no_bot", "device_id": None}},
    ],
    ids=["no_channel", "state", "served_without_device", "device_unserved", "next", "row", "rows"],
)
def test_an_answer_of_another_shape_is_refused(
    tool: Tool, hub: HubFake, account: User, inbox: Inbox, answer: object
) -> None:
    inbox.raw = answer
    code, refused = tool.run("telegram", "inbox")
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "response_invalid")


# --- send ------------------------------------------------------------------------------------------------------------


def test_send_takes_the_text_from_stdin_and_follows_the_device(
    tool: Tool, hub: HubFake, account: User, inbox: Inbox
) -> None:
    device = served(tool, hub, account)
    code, started = tool.run("telegram", "send", "--wait", "0", stdin=CANARY + "\n")
    assert code == 0, started
    request = started["request_id"]
    assert (started["ok"], started["device_id"], started["state"]) == (True, device, "waiting")
    kept = relay_of(hub).requests[request]
    assert (kept["kind"], kept["device_id"], kept["follows"]) == ("telegram.message", device, "")
    assert opened(hub, request) == {"text": CANARY}  # sealed to the device: the line end of stdin is not part of it
    assert "canary" not in json.dumps(kept["envelope"])
    assert "canary" not in json.dumps(started)
    respond(hub, request, {"step": "sent", "chats": 2, "failed": 0}, final=True)
    code, done = tool.run("telegram", "send", "--request", request)
    assert code == 0, done
    assert (done["request_id"], done["device_id"], done["state"]) == (request, device, "sent")
    assert (done["chats"], done["failed"]) == (2, 0)
    assert "refused" not in done


def test_a_text_that_reached_only_some_chats_is_no_plain_success(
    tool: Tool, hub: HubFake, account: User, inbox: Inbox
) -> None:
    served(tool, hub, account)
    relay_of(hub).script["telegram.message"] = [[({"step": "sent", "chats": 2, "failed": 1}, True)]]
    code, done = tool.run("telegram", "send", stdin=CANARY)
    assert (code, done["state"], done["chats"], done["failed"]) == (1, "sent", 2, 1)
    assert [(item["step"], item["error"], item["reason"], item["chats"]) for item in done["refused"]] == [
        ("chats", "device_request_failed", "chats_failed", 1)
    ]
    assert "canary" not in json.dumps(done)


def test_send_answers_at_once_when_the_device_does(tool: Tool, hub: HubFake, account: User, inbox: Inbox) -> None:
    device = served(tool, hub, account)
    relay_of(hub).script["telegram.message"] = [[({"step": "sent", "chats": 1, "failed": 0}, True)]]
    code, done = tool.run("telegram", "send", stdin=CANARY)
    assert (code, done["state"], done["chats"], done["failed"], done["device_id"]) == (0, "sent", 1, 0, device)
    assert "canary" not in json.dumps(done)


def test_one_message_never_ends_another(tool: Tool, hub: HubFake, account: User, inbox: Inbox) -> None:
    served(tool, hub, account)
    first = tool.run("telegram", "send", "--wait", "0", stdin="one")[1]["request_id"]
    second = tool.run("telegram", "send", "--wait", "0", stdin="two")[1]["request_id"]
    states = {name: relay_of(hub).requests[name]["state"] for name in (first, second)}
    assert states == {first: "pending", second: "pending"}
    assert (opened(hub, first), opened(hub, second)) == ({"text": "one"}, {"text": "two"})


@pytest.mark.parametrize("failure", ["forbidden", "credential_missing", "upstream_error", "upstream_unreachable"])
def test_a_failure_of_the_device_names_its_code(
    tool: Tool, hub: HubFake, account: User, inbox: Inbox, failure: str
) -> None:
    served(tool, hub, account)
    relay_of(hub).script["telegram.message"] = [[({"step": "failed", "code": failure}, True)]]
    code, refused = tool.run("telegram", "send", stdin=CANARY)
    assert (code, refused["error"], refused["failure"]) == (1, "device_request_failed", failure)
    assert "canary" not in json.dumps(refused)


def test_without_a_bot_or_a_serving_device_send_says_so_and_sends_nothing(
    tool: Tool, hub: HubFake, account: User, inbox: Inbox
) -> None:
    """Not a refusal of the agent: the answer names the state of the account (`no_telegram_bot`,
    `no_orchestrator`)."""
    _org, _wg, device = assign_device(tool, hub, account)
    code, refused = tool.run("telegram", "send", stdin=CANARY)
    assert (code, refused["error"], refused["reason"]) == (1, "not_found", "no_telegram_bot")
    assert connect(tool, "--confirm-notice")[0] == 0
    code, refused = tool.run("telegram", "send", stdin=CANARY)
    assert (code, refused["error"], refused["reason"]) == (1, "no_device", "no_orchestrator")
    assert "hub_error" not in refused
    # the serving device went between the read of the channel and the request: the hub's own answer says the same
    inbox.channel = {"state": "served", "device_id": device}
    code, refused = tool.run("telegram", "send", stdin=CANARY)
    assert (code, refused["error"], refused["reason"]) == (1, "no_device", "no_orchestrator")
    assert "hub_error" not in refused
    assert relay_of(hub).requests == {}
    assert "canary" not in json.dumps(refused)


def test_a_device_the_logs_do_not_name_gets_no_text(tool: Tool, hub: HubFake, account: User, inbox: Inbox) -> None:
    served(tool, hub, account)
    stranger, _seq = hub.certify_device()
    inbox.channel = {"state": "served", "device_id": stranger}  # the hub names a device the verified logs do not
    code, refused = tool.run("telegram", "send", stdin=CANARY)
    assert (code, refused["error"], refused["reason"]) == (1, "no_device", "device_not_assigned")
    assert relay_of(hub).requests == {}


@pytest.mark.parametrize("text", ["", "\n", "x" * (MESSAGE_MAX_TEXT + 1)], ids=["empty", "line_end", "too_long"])
def test_a_text_outside_the_bounds_sends_nothing(
    tool: Tool, hub: HubFake, account: User, inbox: Inbox, text: str
) -> None:
    served(tool, hub, account)
    code, refused = tool.run("telegram", "send", stdin=text)
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "text_length")
    assert relay_of(hub).requests == {}
    assert inbox.asked == []  # decided before anything is asked of the hub


def test_a_wait_out_of_range_and_a_request_of_another_kind_send_nothing(
    tool: Tool, hub: HubFake, account: User, inbox: Inbox
) -> None:
    served(tool, hub, account)
    code, refused = tool.run("telegram", "send", "--wait", "601", stdin=CANARY)
    assert (code, refused["error"]) == (1, "invalid_argument")
    assert relay_of(hub).requests == {}
    link = tool.run("telegram", "link")[1]["request_id"]
    code, refused = tool.run("telegram", "send", "--request", link)
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "request_kind")
