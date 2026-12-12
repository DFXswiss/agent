"""The direct message commands against the real hub (ADR-1050 C7): two members of an organization write, read, reply
and mark as read end to end, a third member and a stranger get nothing, all checked by the hub's own code; the forms of
an answer the hub must not give (out of contract, a switched-off feature, a changed reader set) are simulated on top of
the real hub's answers."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest

from agent_platform import connector, messages
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.state import Home
from agent_runner.crypto.ids import uuid7

from .support import RealHub, pair, person, run_ok

Call = Callable[..., dict[str, Any]]


def answering(monkeypatch: pytest.MonkeyPatch, change: Callable[[str, str, Call, Account, Any], Any]) -> None:
    """Every hub call of an account goes through `change(method, path, real_call, account, body)`."""
    real_call = Account.call

    def call(self: Account, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        result: dict[str, Any] = change(method, path, lambda: real_call(self, method, path, body), self, body)
        return result

    monkeypatch.setattr(Account, "call", call)


def _org(real: RealHub) -> tuple[Any, Any, Any, str]:
    ada, bob, carol = person(real, "Ada"), person(real, "Bob"), person(real, "Carol")
    for who in (ada, bob, carol):
        pair(real, who)
    org = str(run_ok(ada.tool, "org", "create", "--name", "Acme", "--display-name", "Ada")["org_id"])
    for who, name in ((bob, "Bob"), (carol, "Carol")):
        invited = run_ok(ada.tool, "org", "invite", "--org", org)
        run_ok(who.tool, "org", "join", "--display-name", name, stdin=invited["invite_link"])
    return ada, bob, carol, org


def test_two_members_write_and_a_third_reads_nothing(real: RealHub) -> None:
    ada, bob, carol, org = _org(real)
    sent = run_ok(ada.tool, "message", "send", "--org", org, "--to", bob.id, "--text", "Hallo Bob,\nwie geht's?")
    assert (sent["org"], sent["to"], sent["replayed"]) == (org, bob.id, False)
    listed = run_ok(bob.tool, "message", "list", "--org", org)
    assert [(c["with"], c["unread"]) for c in listed["conversations"]] == [(ada.id, 1)]
    page = run_ok(bob.tool, "message", "list", "--org", org, "--with", ada.id)
    assert (page["total"], page["unread"]) == (1, 1)
    [first] = page["messages"]
    assert (first["verified"], first["text"], first["from"], first["author"]) == (
        True,
        "Hallo Bob,\nwie geht's?",
        ada.id,
        ada.agent_id,
    )
    # Bob answers through the reply command, with the text on stdin
    answer = run_ok(bob.tool, "message", "reply", "--message", sent["id"], "--text", "-", stdin="  Gut, danke!  ")
    assert (answer["to"], answer["thread"]) == (ada.id, sent["id"])
    mine = run_ok(ada.tool, "message", "list", "--org", org, "--with", bob.id)
    assert [(m["text"], m["reply_to"]) for m in mine["messages"]] == [
        ("Gut, danke!", sent["id"]),
        (first["text"], None),
    ]
    # read marks
    marked = run_ok(bob.tool, "message", "read", "--org", org, "--with", ada.id, "--until", sent["id"])
    assert (marked["marked"], marked["unread"]) == (1, 0)
    # Carol is a member of the org but no reader of the conversation
    assert run_ok(carol.tool, "message", "list", "--org", org)["conversations"] == []
    code, refused = carol.tool.run("message", "reply", "--message", sent["id"], "--text", "x")
    assert (code, refused["error"]) == (1, "hub_refused")


def test_a_stranger_cannot_write_into_the_org(real: RealHub) -> None:
    ada, bob, _carol, org = _org(real)
    dave = person(real, "Dave")
    pair(real, dave)
    run_ok(dave.tool, "org", "create", "--name", "Other", "--display-name", "Dave")
    code, refused = dave.tool.run("message", "send", "--org", org, "--to", bob.id, "--text", "spam")
    assert code == 1
    assert refused["error"] in ("hub_refused", "not_found")
    code, refused = ada.tool.run("message", "send", "--org", org, "--to", ada.id, "--text", "me")
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "to")
    code, refused = ada.tool.run("message", "send", "--org", org, "--to", dave.id, "--text", "you are no member")
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "to")


def test_arguments_are_checked_before_the_hub_is_asked(real: RealHub) -> None:
    ada, bob, _carol, org = _org(real)
    for argv, reason in (
        (("send", "--org", "x", "--to", bob.id, "--text", "t"), "org"),
        (("send", "--org", org, "--to", "x", "--text", "t"), "to"),
        (("send", "--org", org, "--to", bob.id, "--text", "   "), "text"),
        (("send", "--org", org, "--to", bob.id, "--text", "x" * 2001), "text"),
        (("reply", "--message", "x", "--text", "t"), "message"),
        (("list", "--org", org, "--with", "x"), "with"),
        (("list", "--org", org, "--with", bob.id, "--before", "x"), "before"),
        (("list", "--org", org, "--before", uuid7()), "before"),
        (("read", "--org", org, "--with", bob.id, "--until", "x"), "until"),
    ):
        code, refused = ada.tool.run("message", *argv)
        assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", reason), argv


def test_switched_off_every_command_ends_before_the_route(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    ada, bob, _carol, org = _org(real)
    asked: list[str] = []

    def off(method: str, path: str, real_call: Call, _account: Account, _body: Any) -> Any:
        asked.append(path)
        if path == messages.CONFIG:
            return {**real_call(), "features": {"work_management": True, "direct_messages": False}}
        return real_call()

    answering(monkeypatch, off)
    for argv in (
        ("send", "--org", org, "--to", bob.id, "--text", "t"),
        ("reply", "--message", uuid7(), "--text", "t"),
        ("list", "--org", org),
        ("read", "--org", org, "--with", bob.id, "--until", uuid7()),
    ):
        code, refused = ada.tool.run("message", *argv)
        assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "direct_messages_off"), argv
    assert not [path for path in asked if path.startswith(messages.ROUTE)]


def test_a_changed_reader_set_is_sealed_once_more(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    ada, bob, _carol, org = _org(real)
    posts: list[Any] = []

    def stale(method: str, path: str, real_call: Call, _account: Account, body: Any) -> Any:
        if method == "POST" and path == messages.ROUTE:
            posts.append(body)
            if len(posts) in (1, 3):  # the hub's log names other readers, at the first try of each send
                error = PlatformError("hub_refused", hub_error="conflict", status=409)
                error.detail = {"reason": "readers_changed", "readers": []}
                raise error
        return real_call()

    answering(monkeypatch, stale)
    account = Account.open(Home.from_env(ada.tool.env))
    try:
        _resend(account, monkeypatch, org, bob.id, posts)
    finally:
        account.close()


def _resend(account: Account, monkeypatch: pytest.MonkeyPatch, org: str, bob: str, posts: list[Any]) -> None:
    sent = messages.send(account, org, bob, "zweimal versiegelt")
    assert (sent["replayed"], len(posts)) == (False, 2)
    assert posts[0]["message"]["header"]["id"] == posts[1]["message"]["header"]["id"]
    # another refusal is passed on as it is

    def refused(method: str, path: str, real_call: Call, _account: Account, _body: Any) -> Any:
        if method == "POST":
            raise PlatformError("hub_refused", hub_error="rate_limited", status=429)
        return real_call()

    answering(monkeypatch, refused)
    with pytest.raises(PlatformError) as caught:
        messages.send(account, org, bob, "zu schnell")
    assert caught.value.fields["hub_error"] == "rate_limited"


def _tool_call(env: dict[str, str], arguments: dict[str, Any]) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
    message["params"] = {"name": "send_direct_message", "arguments": arguments}
    reply = connector.answer(message, env)
    assert reply is not None
    document: dict[str, Any] = reply["result"]["structuredContent"]
    return document


def test_the_mcp_tool_sends_and_replies(real: RealHub) -> None:
    ada, bob, _carol, org = _org(real)
    assert "send_direct_message" in [tool["name"] for tool in connector.TOOLS]
    sent = _tool_call(ada.tool.env, {"org": org, "to": bob.id, "text": "über MCP"})
    assert (sent["ok"], sent["to"]) == (True, bob.id)
    answer = _tool_call(bob.tool.env, {"reply_to": sent["id"], "text": "zurück"})
    assert (answer["ok"], answer["to"], answer["thread"]) == (True, ada.id, sent["id"])
    page = run_ok(ada.tool, "message", "list", "--org", org, "--with", bob.id)
    assert [m["text"] for m in page["messages"]] == ["zurück", "über MCP"]
    for wrong in (
        {"text": "only text"},
        {"org": org, "text": "no recipient"},
        {"org": org, "to": bob.id, "reply_to": sent["id"], "text": "both"},
        {"org": org, "to": bob.id, "text": 5},
        {"org": 1, "to": bob.id, "text": "x"},
    ):
        assert _tool_call(ada.tool.env, wrong) == {"ok": False, "error": "invalid_argument", "next": _bad_next()}


def _bad_next() -> str:
    return str(PlatformError("invalid_argument").to_json()["next"])


ROW_CHANGES: tuple[tuple[str, Callable[[dict[str, Any]], Any], str | None], ...] = (
    ("unknown author", lambda row: row.update(author=uuid7()), "signature_invalid"),
    ("header no object", lambda row: row["message"].update(header=[]), "signature_invalid"),
    ("other recipient", lambda row: row.update(to=uuid7()), "header_invalid"),
    ("other sender", lambda row: row.update({"from": uuid7()}), "header_invalid"),
    ("changed ciphertext", lambda row: row["message"].update(ct=row["message"]["ct"][:-4] + "AAAA"), None),
    ("unknown org", lambda row: row.update(org=uuid7()), "log_unverifiable"),
)


def test_a_message_that_fails_a_check_carries_no_text(real: RealHub) -> None:
    ada, bob, _carol, org = _org(real)
    sent = run_ok(ada.tool, "message", "send", "--org", org, "--to", bob.id, "--text", "geheim")
    account = Account.open(Home.from_env(bob.tool.env))
    try:
        _check_rows(account, sent["id"])
    finally:
        account.close()


def _check_rows(account: Account, message_id: str) -> None:
    row = messages.message(account, message_id)
    assert messages.opened(account, row)["text"] == "geheim"
    for name, change, code in ROW_CHANGES:
        changed = copy.deepcopy(row)
        change(changed)
        item = messages.opened(account, changed)
        assert (item["verified"], item["text"]) == (False, None), name
        if code is not None:
            assert item["code"] == code, name


ANSWER_CHANGES: tuple[tuple[tuple[str, ...], str, Callable[[dict[str, Any]], Any]], ...] = (
    (("send", "--to", "{bob}", "--text", "t"), "POST", lambda answer: {**answer, "thread": "x"}),
    (("list",), "GET", lambda answer: {**answer, "conversations": None}),
    (("list",), "GET", lambda answer: {**answer, "org": uuid7()}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "messages": None}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "with": uuid7()}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "messages": [{"id": "x"}]}),
    (("read", "--with", "{bob}", "--until", "{message}"), "PUT", lambda answer: {**answer, "marked": None}),
    (("read", "--with", "{bob}", "--until", "{message}"), "PUT", lambda answer: {**answer, "org": uuid7()}),
)


@pytest.mark.parametrize(("argv", "method", "change"), ANSWER_CHANGES)
def test_an_answer_out_of_contract_is_not_taken(
    real: RealHub,
    monkeypatch: pytest.MonkeyPatch,
    argv: tuple[str, ...],
    method: str,
    change: Callable[[dict[str, Any]], Any],
) -> None:
    ada, bob, _carol, org = _org(real)
    run_ok(ada.tool, "message", "send", "--org", org, "--to", bob.id, "--text", "erste")
    sent = run_ok(bob.tool, "message", "send", "--org", org, "--to", ada.id, "--text", "zweite")

    def broken(seen: str, path: str, real_call: Call, _account: Account, _body: Any) -> Any:
        answer = real_call()
        return change(answer) if seen == method and path.startswith(messages.ROUTE) else answer

    answering(monkeypatch, broken)
    words = [word.format(bob=bob.id, message=sent["id"]) for word in argv]
    code, refused = ada.tool.run("message", words[0], "--org", org, *words[1:])
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "response_invalid")
