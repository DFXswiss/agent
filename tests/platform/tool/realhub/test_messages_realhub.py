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
from agent_platform.account import Account, LogUnverifiable
from agent_platform.errors import PlatformError
from agent_platform.state import Home
from agent_runner.crypto import directmessage
from agent_runner.crypto.encoding import b64u_decode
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
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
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
    run_ok(dave.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Other", "--display-name", "Dave")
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
        (("list", "--org", org, "--before", "x"), "before"),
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
    ("other reply reference", lambda row: row.update(reply_to=uuid7()), "header_invalid"),
    ("no reader keys", lambda row: row["message"]["header"].update(keys=[]), "header_invalid"),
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


def _signed_row(author: Account, row: dict[str, Any], readers: list[str]) -> dict[str, Any]:
    """`row` with a message the author really signs, sealed for `readers` (persons or agents of the org's log)."""
    state = author.org_log(str(row["org"])).state
    keys = {reader: b64u_decode(state.principals[reader].kem, 32) for reader in readers}
    header = row["message"]["header"]
    sealed = directmessage.seal_message(
        id=row["id"],
        org=row["org"],
        author=author.signer.sig,
        author_id=author.actor,
        to=row["to"],
        reply_to=header["reply_to"],
        ts=header["ts"],
        readers=keys,
        text="versiegelt",
    )
    return {**row, "message": sealed}


def test_the_reader_set_and_the_pair_are_checked(real: RealHub) -> None:
    ada, bob, carol, org = _org(real)
    sent = run_ok(ada.tool, "message", "send", "--org", org, "--to", bob.id, "--text", "nur wir")
    run_ok(ada.tool, "message", "send", "--org", org, "--to", carol.id, "--text", "an Carol")
    writer, reader = Account.open(Home.from_env(ada.tool.env)), Account.open(Home.from_env(bob.tool.env))
    try:
        row = messages.message(reader, sent["id"])
        persons = [ada.id, bob.id, ada.agent_id, bob.agent_id]
        # signed by the author, but for a reader set that is not the pair's: Carol added, Bob left out
        for readers in ([*persons, carol.id], [ada.id, ada.agent_id, bob.agent_id, carol.id]):
            item = messages.opened(reader, _signed_row(writer, row, readers))
            assert (item["verified"], item["text"], item["code"]) == (False, None, "header_invalid"), readers
        assert messages.opened(reader, _signed_row(writer, row, persons))["text"] == "versiegelt"
        # the row must be a message between the user and the person asked for
        assert messages.opened(reader, row, (bob.id, ada.id))["verified"] is True
        assert messages.opened(reader, row, (ada.id, bob.id))["verified"] is True
        assert messages.opened(reader, row, (bob.id, carol.id))["code"] == "header_invalid"
    finally:
        writer.close()
        reader.close()


def test_a_conversation_answered_with_rows_of_another_pair_carries_no_text(
    real: RealHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada, bob, carol, org = _org(real)
    run_ok(ada.tool, "message", "send", "--org", org, "--to", bob.id, "--text", "an Bob")
    run_ok(ada.tool, "message", "send", "--org", org, "--to", carol.id, "--text", "an Carol")

    def swapped(method: str, path: str, real_call: Call, _account: Account, _body: Any) -> Any:
        if method == "GET" and path.startswith(messages.ROUTE + "?") and f"with={bob.id}" in path:
            # the hub answers the conversation with Bob by Ada's conversation with Carol
            answer = real_call_for(path.replace(bob.id, carol.id))
            return {**answer, "with": bob.id}
        return real_call()

    real_call_for = _caller(Account.call, ada)
    answering(monkeypatch, swapped)
    page = run_ok(ada.tool, "message", "list", "--org", org, "--with", bob.id)
    assert [(m["verified"], m["text"], m["code"]) for m in page["messages"]] == [(False, None, "header_invalid")]


def test_a_conversation_answered_with_a_message_of_another_shared_org_carries_no_text(
    real: RealHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada, bob, _carol, org = _org(real)
    # Ada and Bob share a second organization; the message there is genuine, signed and sealed for both of them
    other = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Beta", "--display-name", "Ada")["org_id"]
    )
    invited = run_ok(ada.tool, "org", "invite", "--org", other)
    run_ok(bob.tool, "org", "join", "--display-name", "Bob", stdin=invited["invite_link"])
    run_ok(ada.tool, "message", "send", "--org", other, "--to", bob.id, "--text", "in Beta")
    assert [m["text"] for m in run_ok(ada.tool, "message", "list", "--org", other, "--with", bob.id)["messages"]] == [
        "in Beta"
    ]

    def elsewhere(method: str, path: str, real_call: Call, _account: Account, _body: Any) -> Any:
        if method == "GET" and path.startswith(messages.ROUTE + "?") and f"org={org}" in path:
            # the hub answers the conversation in Acme by the conversation of the same two persons in Beta
            return {**real_call_for(path.replace(org, other)), "org": org}
        return real_call()

    real_call_for = _caller(Account.call, ada)
    answering(monkeypatch, elsewhere)
    page = run_ok(ada.tool, "message", "list", "--org", org, "--with", bob.id)
    assert [(m["org"], m["verified"], m["text"], m["code"]) for m in page["messages"]] == [
        (other, False, None, "header_invalid")
    ]


LOG_FAILURES: tuple[tuple[str, Callable[[], PlatformError]], ...] = (
    ("unreachable", lambda: PlatformError("hub_unreachable")),
    ("rate limited", lambda: PlatformError("hub_refused", hub_error="rate_limited", status=429)),
    ("server error", lambda: PlatformError("hub_refused", hub_error="internal", status=500)),
)


@pytest.mark.parametrize(("name", "failure"), LOG_FAILURES, ids=[name for name, _ in LOG_FAILURES])
def test_a_log_that_cannot_be_read_ends_the_command(
    real: RealHub, monkeypatch: pytest.MonkeyPatch, name: str, failure: Callable[[], PlatformError]
) -> None:
    """A failure to read the organization's log says nothing about a message: `list --with`, `reply` and the MCP tool
    end with that failure - no message is `verified: false`, nothing is sent."""
    ada, bob, _carol, org = _org(real)
    sent = run_ok(ada.tool, "message", "send", "--org", org, "--to", bob.id, "--text", "echt")
    posts: list[Any] = []

    def failing(method: str, path: str, real_call: Call, _account: Account, body: Any) -> Any:
        if method == "POST" and path == messages.ROUTE:
            posts.append(body)
        if path.startswith(f"/v1/orgs/{org}/log"):
            raise failure()
        return real_call()

    answering(monkeypatch, failing)
    expected = failure().to_json()
    for argv in (("list", "--org", org, "--with", ada.id), ("reply", "--message", sent["id"], "--text", "x")):
        code, refused = bob.tool.run("message", *argv)
        assert (code, refused) == (1, expected), (name, argv)
    assert _tool_call(bob.tool.env, {"reply_to": sent["id"], "text": "über MCP"}) == expected
    assert posts == []


def test_a_log_served_that_does_not_verify_leaves_the_messages_unverified(
    real: RealHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The log the hub served for the organization does not verify: that is the messages' own failure, each one is
    `verified: false` with `log_unverifiable`, and the command ends ok; a reply to such a message sends nothing."""
    ada, bob, _carol, org = _org(real)
    sent = run_ok(ada.tool, "message", "send", "--org", org, "--to", bob.id, "--text", "echt")

    def broken(self: Account, asked: str) -> Any:
        raise LogUnverifiable("hub_refused", reason="log_chain")

    monkeypatch.setattr(Account, "org_log", broken)
    page = run_ok(bob.tool, "message", "list", "--org", org, "--with", ada.id)
    assert [(m["verified"], m["text"], m["code"]) for m in page["messages"]] == [(False, None, "log_unverifiable")]
    code, refused = bob.tool.run("message", "reply", "--message", sent["id"], "--text", "x")
    assert (code, refused["reason"], refused["cause"]) == (1, "message_unverified", "log_unverifiable")


def _caller(real_call: Callable[..., dict[str, Any]], who: Any) -> Callable[[str], dict[str, Any]]:
    def call(path: str) -> dict[str, Any]:
        account = Account.open(Home.from_env(who.tool.env))
        try:
            return real_call(account, "GET", path)
        finally:
            account.close()

    return call


FORGED_ROWS: tuple[tuple[str, Callable[[dict[str, Any], Any, Any], Any]], ...] = (
    ("other sender", lambda row, _ada, carol: row.update({"from": carol.id})),
    ("other recipient", lambda row, _ada, carol: row.update(to=carol.id)),
    ("other org", lambda row, _ada, _carol: row.update(org=uuid7())),
    ("other author", lambda row, _ada, carol: row.update(author=carol.agent_id)),
    ("broken signature", lambda row, _ada, _carol: row["message"].update(sig=row["message"]["sig"][::-1])),
)


@pytest.mark.parametrize(("name", "forge"), FORGED_ROWS, ids=[name for name, _ in FORGED_ROWS])
def test_a_reply_to_a_forged_row_is_refused_and_sends_nothing(
    real: RealHub, monkeypatch: pytest.MonkeyPatch, name: str, forge: Callable[[dict[str, Any], Any, Any], Any]
) -> None:
    ada, bob, carol, org = _org(real)
    sent = run_ok(ada.tool, "message", "send", "--org", org, "--to", bob.id, "--text", "echt")
    posts: list[Any] = []

    def forged(method: str, path: str, real_call: Call, _account: Account, body: Any) -> Any:
        if method == "POST" and path == messages.ROUTE:
            posts.append(body)
        answer = real_call()
        if method == "GET" and path == f"{messages.ROUTE}/{sent['id']}":
            row = copy.deepcopy(answer)
            forge(row["message"], ada, carol)
            return row
        return answer

    answering(monkeypatch, forged)
    code, refused = bob.tool.run("message", "reply", "--message", sent["id"], "--text", "an wen?")
    assert (code, refused["error"], refused["reason"], refused["verified"]) == (
        1,
        "hub_refused",
        "message_unverified",
        False,
    ), name
    via_mcp = _tool_call(bob.tool.env, {"reply_to": sent["id"], "text": "an wen?"})
    assert (via_mcp["error"], via_mcp["reason"], via_mcp["verified"]) == ("hub_refused", "message_unverified", False)
    assert posts == [], name


def test_a_reply_to_a_message_of_others_is_refused(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    ada, bob, carol, org = _org(real)
    sent = run_ok(ada.tool, "message", "send", "--org", org, "--to", bob.id, "--text", "nicht für Carol")
    stolen = _caller(Account.call, bob)(f"{messages.ROUTE}/{sent['id']}")

    def served(method: str, path: str, real_call: Call, _account: Account, _body: Any) -> Any:
        # a hub that hands Carol the stored message of Ada and Bob as it is
        return stolen if method == "GET" and path == f"{messages.ROUTE}/{sent['id']}" else real_call()

    answering(monkeypatch, served)
    code, refused = carol.tool.run("message", "reply", "--message", sent["id"], "--text", "mische mich ein")
    assert (code, refused["reason"], refused["verified"]) == (1, "message_unverified", False)


def test_the_conversations_are_paged_with_their_total(real: RealHub) -> None:
    ada, bob, carol, org = _org(real)
    run_ok(ada.tool, "message", "send", "--org", org, "--to", bob.id, "--text", "an Bob")
    run_ok(ada.tool, "message", "send", "--org", org, "--to", carol.id, "--text", "an Carol")
    first = run_ok(ada.tool, "message", "list", "--org", org)
    assert (first["total"], first["complete"], first["next_before"]) == (2, True, None)
    assert [c["with"] for c in first["conversations"]] == [carol.id, bob.id]
    # the next page after a conversation (as next_before names it when a page is full)
    second = run_ok(ada.tool, "message", "list", "--org", org, "--before", carol.id)
    assert ([c["with"] for c in second["conversations"]], second["total"]) == ([bob.id], 2)
    code, refused = ada.tool.run("message", "list", "--org", org, "--before", uuid7())
    assert (code, refused["error"]) == (1, "hub_refused")


def _first(change: dict[str, Any]) -> Callable[[dict[str, Any]], Any]:
    """The answer with its first conversation row updated by `change` (a key of `change` is set, never dropped)."""
    return lambda answer: {**answer, "conversations": [{**answer["conversations"][0], **change}]}


def _without(key: str) -> Callable[[dict[str, Any]], Any]:
    return lambda answer: {name: value for name, value in answer.items() if name != key}


CONVERSATIONS_CHANGES: tuple[Callable[[dict[str, Any]], Any], ...] = (
    # the answer: its key set, unread, complete against next_before, the page bound
    lambda answer: {**answer, "extra": 1},
    _without("complete"),
    lambda answer: {**answer, "unread": -1},
    lambda answer: {**answer, "unread": True},
    lambda answer: {**answer, "complete": "yes"},
    lambda answer: {**answer, "complete": True, "next_before": answer["conversations"][0]["with"]},
    lambda answer: {**answer, "complete": False, "next_before": None},
    lambda answer: {**answer, "complete": False, "next_before": "x"},
    lambda answer: {**answer, "conversations": answer["conversations"] * 101},
    # a row: no object, extra or missing keys, IDs, time, counts
    lambda answer: {**answer, "conversations": ["x"]},
    _first({"text": "x"}),
    lambda answer: {
        **answer,
        "conversations": [{k: v for k, v in answer["conversations"][0].items() if k != "unread"}],
    },
    _first({"with": "x"}),
    _first({"last_id": None}),
    _first({"last_at": 5}),
    _first({"unread": -1}),
    _first({"messages": 0}),
    _first({"messages": "1"}),
)


ANSWER_CHANGES: tuple[tuple[tuple[str, ...], str, Callable[[dict[str, Any]], Any]], ...] = (
    (("send", "--to", "{bob}", "--text", "t"), "POST", lambda answer: {**answer, "thread": "x"}),
    (("list",), "GET", lambda answer: {**answer, "conversations": None}),
    (("list",), "GET", lambda answer: {**answer, "org": uuid7()}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "messages": None}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "with": uuid7()}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "messages": [{"id": "x"}]}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "total": -1}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "total": "2"}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "total": True}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {k: v for k, v in answer.items() if k != "total"}),
    (("list",), "GET", lambda answer: {**answer, "total": -1}),
    (("list",), "GET", lambda answer: {**answer, "total": None}),
    *((("list",), "GET", change) for change in CONVERSATIONS_CHANGES),
    # one conversation: unread a count, next_before an ID or null, at most 100 rows
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "unread": -1}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "unread": None}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "next_before": "x"}),
    (("list", "--with", "{bob}"), "GET", lambda answer: {**answer, "messages": answer["messages"] * 101}),
    # the read mark: marked and unread counts
    (("read", "--with", "{bob}", "--until", "{message}"), "PUT", lambda answer: {**answer, "marked": -1}),
    (("read", "--with", "{bob}", "--until", "{message}"), "PUT", lambda answer: {**answer, "unread": -1}),
    (("read", "--with", "{bob}", "--until", "{message}"), "PUT", lambda answer: {**answer, "unread": True}),
    (("read", "--with", "{bob}", "--until", "{message}"), "PUT", lambda answer: {**answer, "extra": 1}),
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
