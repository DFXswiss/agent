"""The to-dos of an order in the agent tool (`agent_platform.ordertodos`, DFXswiss/agent#2402) against the hub double:
`task create --todo` and `task capture --todo` while the hub's switch `task_todos` is on (the texts sealed on this
computer as the `task.todo` events of the new task, sent as `todos` in their order and named in the answer) and off
(refused before anything is written; without the option the request of before), the limit of 20 and the text limits
checked before any request, a repeated send naming the same events, and `todo list` reading a to-do of an order only
from the event its `text_event_id` names."""

from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.records.lists import MAX_ORDER_TODOS
from agent_platform import hub as hub_client
from agent_platform import ordertodos, todos
from agent_platform.errors import NEXT_FOR_REASON
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import WG
from agent_runner.queries import todo_words

from .conftest import Tool
from .hubfake import HubFake, Json, Request, User
from .seeding import default_wg

CREATE = ("POST", "/v1/tasks")
CONFIG = ("GET", "/v1/config")
TEXTS = ("Write the tests of the empty input", "Name the limit in the guide", "Ünïcödé ✓")


@pytest.fixture
def on(hub: HubFake) -> HubFake:
    """The hub with the to-do list switched on."""
    hub.features = {"work_management": True, todos.FEATURE: True}
    return hub


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits for the rate recorded instead of slept."""
    slept: list[float] = []
    monkeypatch.setattr(hub_client, "time", SimpleNamespace(sleep=slept.append))
    return slept


def _bodies(hub: HubFake) -> list[Json]:
    return [json.loads(r.raw) for r in hub.requests if (r.method, r.path) == CREATE]


def _since(hub: HubFake, seen: int) -> list[tuple[str, str]]:
    return [(r.method, r.path) for r in hub.requests[seen:]]


def _stored_todos(hub: HubFake, wg: str) -> list[str]:
    """The IDs of the `task.todo` events the hub double stored in the workgroup, in their order."""
    events = [item["event"] for item in hub.events.get(wg, [])]
    return [event["header"]["id"] for event in events if event["header"]["kind"] == ordertodos.KIND]


def _options(texts: tuple[str, ...] | list[str]) -> list[str]:
    return [word for text in texts for word in ("--todo", text)]


def _sealed_in_order(body: Json, texts: tuple[str, ...]) -> list[str]:
    """The to-do IDs of `todos` of `body`, after checking that each is the sealed `task.todo` of the body's task, by the
    author of its other events, and that no text is sent in clear."""
    events = body["todos"]
    assert len(events) == len(texts)
    authors = {event["header"]["author"] for event in body["events"]}
    refs = []
    for event in events:
        header = event["header"]
        assert (header["kind"], header["task"], header["scope"], header["scope_id"]) == (
            ordertodos.KIND,
            body["task_id"],
            WG,
            body["wg_id"],
        )
        assert is_uuid7(header["ref"]), header
        assert is_uuid7(header["id"]), header
        assert {header["author"]} == authors  # the signing identity of the creation
        refs.append(header["ref"])
    raw = json.dumps(body, ensure_ascii=False)
    assert not [text for text in texts if text in raw]  # sealed on this computer
    assert len(set(refs)) == len(refs)
    return refs


# --- the bounds ---


def test_the_bounds_are_the_ones_of_the_hub_and_of_todo_add() -> None:
    assert ordertodos.MAX_TODOS == MAX_ORDER_TODOS == 20
    assert (ordertodos.TEXT_MAX, ordertodos.KIND) == (todos.TEXT_MAX, todos.KIND)
    assert "at most 20" in ordertodos.TODO_HELP
    assert "1-300 characters" in ordertodos.TODO_HELP


# --- switch on ---


def test_task_create_sends_the_sealed_todos_in_their_order(tool: Tool, on: HubFake, account: User) -> None:
    wg = default_wg(on, account)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Fix it", *_options(TEXTS))
    assert code == 0, created
    [body] = _bodies(on)
    refs = _sealed_in_order(body, TEXTS)
    ids = [event["header"]["id"] for event in body["todos"]]
    assert created["todos"] == [{"todo_id": r, "text_event_id": i} for r, i in zip(refs, ids, strict=True)]
    # stored with the task's own events, in the order sent
    assert _stored_todos(on, wg) == ids


def test_task_capture_sends_the_sealed_todos(tool: Tool, on: HubFake, account: User) -> None:
    wg = default_wg(on, account)
    code, captured = tool.run("task", "capture", "--wg", wg, "--title", "Later", *_options(TEXTS[:2]))
    assert code == 0, captured
    [body] = _bodies(on)
    refs = _sealed_in_order(body, TEXTS[:2])
    assert [todo["todo_id"] for todo in captured["todos"]] == refs


def test_twenty_todos_are_sent(tool: Tool, on: HubFake, account: User) -> None:
    wg = default_wg(on, account)
    texts = tuple(f"Step {n}" for n in range(1, ordertodos.MAX_TODOS + 1))
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Fix it", *_options(texts))
    assert code == 0, created
    assert len(_sealed_in_order(_bodies(on)[-1], texts)) == ordertodos.MAX_TODOS


def test_without_the_option_the_request_is_the_one_of_before(tool: Tool, on: HubFake, account: User) -> None:
    wg = default_wg(on, account)
    created = tool.run("task", "create", "--wg", wg, "--text", "Fix it")[1]
    captured = tool.run("task", "capture", "--wg", wg, "--title", "Later")[1]
    assert all("todos" not in body for body in _bodies(on))
    assert "todos" not in created
    assert "todos" not in captured


# --- switch off ---


@pytest.mark.parametrize("features", [{"work_management": True}, {todos.FEATURE: False}, {todos.FEATURE: "yes"}, None])
def test_the_option_is_refused_while_the_switch_is_off(tool: Tool, hub: HubFake, account: User, features: Any) -> None:
    """Off, a value that is not true, or a hub from before the switch: one sentence, nothing written, and the same
    commands without the option send the request of before."""
    hub.features = features
    wg = default_wg(hub, account)
    seen = len(hub.requests)
    calls = [
        ("task", "create", "--wg", wg, "--text", "Fix it", "--todo", TEXTS[0]),
        ("task", "capture", "--wg", wg, "--title", "Later", "--todo", TEXTS[0]),
    ]
    off = {
        "ok": False,
        "error": "hub_refused",
        "reason": todos.SWITCHED_OFF,
        "next": NEXT_FOR_REASON[("hub_refused", todos.SWITCHED_OFF)],
    }
    for call in calls:
        assert tool.run(*call) == (1, off), call
    assert CREATE not in _since(hub, seen)
    assert _since(hub, seen).count(CONFIG) == len(calls)
    assert hub.tasks == {}
    assert tool.run("task", "create", "--wg", wg, "--text", "Fix it")[0] == 0
    assert tool.run("task", "capture", "--wg", wg, "--title", "Later")[0] == 0
    assert all("todos" not in body for body in _bodies(hub))


def test_the_hub_refuses_todos_while_its_switch_is_off(tool: Tool, on: HubFake, account: User) -> None:
    """The switch read on, then off at the hub before the creation: the hub refuses the unknown field, nothing is
    created, and the refusal comes as it is."""
    wg = default_wg(on, account)

    def flip(body: Json | None, request: Request) -> None:
        on.features = {"work_management": True}

    on.hooks[CREATE] = flip
    code, failed = tool.run("task", "create", "--wg", wg, "--text", "Fix it", "--todo", TEXTS[0])
    assert (code, failed["hub_error"]) == (1, "request_invalid"), failed
    assert on.tasks == {}


# --- checked before any request ---


@pytest.mark.parametrize(
    ("texts", "fields"),
    [
        ([f"Step {n}" for n in range(21)], {"reason": "todos_limit", "limit": 20, "given": 21}),
        (["Fine", ""], {"reason": "todo_text", "position": 2}),
        (["x" * 301], {"reason": "todo_text", "position": 1}),
    ],
)
@pytest.mark.parametrize("command", ["create", "capture"])
def test_the_list_is_checked_before_any_request(
    tool: Tool, on: HubFake, account: User, *, texts: list[str], fields: dict[str, Any], command: str
) -> None:
    wg = default_wg(on, account)
    rest = ("--text", "Fix it") if command == "create" else ("--title", "Later")
    seen = len(on.requests)
    code, refused = tool.run("task", command, "--wg", wg, *rest, *_options(texts))
    assert (code, refused["error"]) == (1, "invalid_argument"), refused
    assert {key: refused[key] for key in fields} == fields
    assert refused["next"] == NEXT_FOR_REASON[("invalid_argument", fields["reason"])]
    assert CREATE not in _since(on, seen)
    assert CONFIG not in _since(on, seen)
    assert on.tasks == {}


def test_the_limit_message_names_the_limit_and_the_way_on() -> None:
    message = NEXT_FOR_REASON[("invalid_argument", "todos_limit")]
    assert "at most 20 to-dos" in message
    assert "agent-platform todo add" in message


# --- repetition ---


def test_a_repeated_send_names_the_same_events_in_the_same_order(
    tool: Tool, on: HubFake, account: User, quick: list[float]
) -> None:
    """A refusal for the rate is waited out and the same body sent again: the same pairs of to-do and text event in the
    same order, sealed once; the hub stores one task."""
    wg = default_wg(on, account)
    left = [1]

    def limited(body: Json | None, request: Request) -> tuple[Any, ...] | None:
        if left[0] == 0:
            return None
        left[0] -= 1
        return 429, {"error": "rate_limited"}, {"Retry-After": "1"}

    on.hooks[CREATE] = limited
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Fix it", *_options(TEXTS))
    assert code == 0, created
    first, second = _bodies(on)
    assert first == second
    assert _sealed_in_order(first, TEXTS) == [todo["todo_id"] for todo in created["todos"]]
    assert quick == [1.0]
    assert list(on.tasks) == [created["task_id"]]


def test_the_command_again_with_its_id_answers_the_task_it_created(tool: Tool, on: HubFake, account: User) -> None:
    """A new command seals anew: the hub refuses it under the known ID, and the task the first one created, with the
    to-dos of its creation, is the answer; nothing is created twice."""
    wg = default_wg(on, account)
    created = tool.run("task", "create", "--wg", wg, "--text", "Fix it", *_options(TEXTS))[1]
    task = created["task_id"]
    again = tool.run("task", "create", "--wg", wg, "--text", "Fix it", "--id", task, *_options(TEXTS))[1]
    assert (again["task_id"], again["existing"]) == (task, True), again
    assert list(on.tasks) == [task]
    assert _stored_todos(on, wg) == [todo["text_event_id"] for todo in created["todos"]]


def test_the_second_send_without_a_default_mode_keeps_the_events(tool: Tool, on: HubFake, account: User) -> None:
    """`tasks._posted`: the hub refuses a mode only a default named, and the same body goes once more without it; the
    answer names the mode it left out."""
    on.features = {"work_management": True, todos.FEATURE: True, "task_handling": True}
    assert tool.run("org", "task-handling", "--set", "default_modes=coordinator")[0] == 0
    wg = default_wg(on, account)
    left = [1]

    def refused(body: Json | None, request: Request) -> tuple[Any, ...] | None:
        if left[0] == 0:
            return None
        left[0] -= 1
        return 403, {"error": "mode_needs_instruction"}

    on.hooks[CREATE] = refused
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Fix it", *_options(TEXTS))
    assert (code, [item["step"] for item in created["refused"]]) == (1, ["mode"]), created  # the mode it left out
    first, second = _bodies(on)
    assert "coordinator" in first.get("modes", [])
    assert first["todos"] == second["todos"]
    assert first["events"] == second["events"]


# --- todo list reads a to-do of an order ---


def test_list_reads_a_todo_of_an_order_only_from_the_event_its_creation_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    """Origin `order`: only the event `text_event_id` names counts, opened, with the to-do's `ref` and its
    `created_by` as author - also when it is locked, holds no text or does not open, never a later event of the same
    author and to-do; a hub that names no event gives no text; a person's to-do keeps the newest."""
    org, wg, task = uuid7(), uuid7(), uuid7()
    creator, other = uuid7(), uuid7()
    first, forged, locked, empty, unread, unnamed, person = (uuid7() for _ in range(7))
    named = {ref: uuid7() for ref in (first, forged, locked, empty, unread)}

    def stored(ref: str, author: str, *, event: str | None = None, opens: bool = True, **opened: Any) -> dict[str, Any]:
        header = {"id": event or uuid7(), "ref": ref, "task": task, "kind": todos.KIND, "author": author}
        return {"event": {"header": header}, "opened": {**header, **opened} if opens else None}

    items = [
        stored(unread, creator, event=named[unread], opens=False),  # the creation's text, which does not open here
        stored(unread, creator, body={"text": "a later event of the same author and to-do"}),
        stored(first, creator, event=named[first], body={"text": "the creation's"}),
        stored(first, creator, body={"text": "later, same author"}),
        stored(forged, other, event=named[forged], body={"text": "the named event by another author"}),
        stored(forged, creator, body={"text": "the creator's, but not the named event"}),
        stored(locked, creator, event=named[locked], locked=True),
        stored(locked, creator, body={"text": "after the locked one"}),
        stored(empty, creator, event=named[empty], body="no text object"),
        stored(empty, creator, body={"text": "after the empty one"}),
        stored(unnamed, creator, body={"text": "a hub that names no event"}),
        stored(person, other, body={"text": "older"}),
        stored(person, creator, body={"text": "newer"}),
    ]

    def scope_pages(_account: Any, _wg: str, _query: dict[str, str]) -> Iterator[list[Any]]:
        yield items[:5]
        yield items[5:]

    monkeypatch.setattr(todos, "scope_pages", scope_pages)
    monkeypatch.setattr(todos, "open_item", lambda *_args, **_ring: _args[3]["opened"])

    class Account:
        def keys(self, _org: str) -> str:
            return "ring"

    row = {"org_id": org, "wg_id": wg, "task_id": task}
    order = [
        {"id": ref, "origin": "order", "created_by": creator, "text_event_id": event} for ref, event in named.items()
    ]
    without = {"id": unnamed, "origin": "order", "created_by": creator}  # a hub before the field
    listed = [*order, without, {"id": person, "origin": "person", "created_by": other, "text_event_id": None}]
    found = todos._texts(Account(), row, listed)  # type: ignore[arg-type]
    none = todo_words.shown("none")
    assert found == {
        first: {"text": "the creation's", "text_state": "available"},
        forged: none,
        locked: todo_words.shown("locked"),
        empty: none,
        unread: none,
        unnamed: none,
        person: {"text": "newer", "text_state": "available"},
    }
    # a to-do of an order without its creator reads no text, also from the named event
    unknown = [{"id": first, "origin": "order", "created_by": None, "text_event_id": named[first]}]
    without_creator = todos._texts(Account(), row, unknown)  # type: ignore[arg-type]
    assert without_creator == {first: none}
