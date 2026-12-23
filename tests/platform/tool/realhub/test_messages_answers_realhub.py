"""The direct message commands against the real hub (ADR-1050 C7): an answer of the hub out of its contract is not
taken, simulated on top of the real hub's answers. A file of its own: these cases hold most of the seconds of the
direct message tests, and together with `test_messages_realhub.py` they hold more than one platform shard may
(`SHARD_SECONDS` of `scripts/affected_tests.py`); the second half of the cases runs in
`test_messages_answers_rest_realhub.py` (`HALF`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_platform import messages
from agent_platform.account import Account
from agent_runner.crypto.ids import uuid7

from .messages_support import Call, answering, three_members
from .support import RealHub, run_ok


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


HALF = 20
"""The cases of this file (`ANSWER_CHANGES[:HALF]`); the others run in `test_messages_answers_rest_realhub.py`, so each
case runs exactly once and neither file holds more measured seconds than one part of the job `realhub` may
(`REALHUB_SECONDS` of `scripts/affected_tests.py`)."""


@pytest.mark.parametrize(("argv", "method", "change"), ANSWER_CHANGES[:HALF])
def test_an_answer_out_of_contract_is_not_taken(
    real: RealHub,
    monkeypatch: pytest.MonkeyPatch,
    argv: tuple[str, ...],
    method: str,
    change: Callable[[dict[str, Any]], Any],
) -> None:
    not_taken(real, monkeypatch, argv, method, change)


def not_taken(
    real: RealHub,
    monkeypatch: pytest.MonkeyPatch,
    argv: tuple[str, ...],
    method: str,
    change: Callable[[dict[str, Any]], Any],
) -> None:
    """One case: the hub's answer to the command `argv`, changed by `change` on its way to the tool, is refused."""
    ada, bob, _carol, org = three_members(real)
    run_ok(ada.tool, "message", "send", "--org", org, "--to", bob.id, "--text", "erste")
    sent = run_ok(bob.tool, "message", "send", "--org", org, "--to", ada.id, "--text", "zweite")

    def broken(seen: str, path: str, real_call: Call, _account: Account, _body: Any) -> Any:
        answer = real_call()
        return change(answer) if seen == method and path.startswith(messages.ROUTE) else answer

    answering(monkeypatch, broken)
    words = [word.format(bob=bob.id, message=sent["id"]) for word in argv]
    code, refused = ada.tool.run("message", words[0], "--org", org, *words[1:])
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "response_invalid")
