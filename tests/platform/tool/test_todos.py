"""`agent_platform.todos` on scripted answers of the hub (pull-request-records.md, "The to-do list of a task"): the
switch read as off for every answer but `true` and asked before any other request, `add` sealing the text before it
asks the hub, `list` opening the text of each to-do of its page by its own `ref` (a person's and a session's, locked
and missing), its pages and the answers that do not verify, the paths and bodies of `done`, `drop`, `reopen` and
`pull`, the hub's refusals named (`todo_state`, `todo_exists`, `head`, `pull`, `open_todos_limit`) or passed on, and
the arguments checked before a request."""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import todos
from agent_platform.cli import emit
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG
from agent_runner.queries import todo_words

ORG = uuid7()
TASK = uuid7()
TODO = uuid7()
WG_ID = uuid7()
HEAD = "a" * 40
RING = "the user's keys"
TASK_ROW = {"task": {"task_id": TASK, "org_id": ORG, "wg_id": WG_ID}}


class Hub:
    """The account as the module uses it: scripted answers (an exception is raised) and the requests it was asked."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.asked: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        self.asked.append((method, path, body))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    def keys(self, org: str) -> str:
        assert org == ORG
        return RING


def refused(code: str, **detail: Any) -> PlatformError:
    error = PlatformError("hub_refused", hub_error=code, status=400)
    error.detail = detail
    return error


ON = {"features": {todos.FEATURE: True}}


@pytest.mark.parametrize("features", [{}, {"features": {}}, {"features": {todos.FEATURE: "true"}}, {"features": []}])
def test_the_switch_is_off_for_every_answer_but_true(features: dict[str, Any]) -> None:
    hub = Hub(features)
    work = todos.command(lambda account, args, context: {"ran": True})
    with pytest.raises(PlatformError) as caught:
        work(hub, SimpleNamespace(), None)  # type: ignore[arg-type]
    assert caught.value.fields.get("reason") == todos.SWITCHED_OFF
    assert hub.asked == [("GET", todos.CONFIG, None)]


def test_the_switch_on_runs_the_command_after_one_question() -> None:
    hub = Hub(ON)
    work = todos.command(lambda account, args, context: {"ran": True})
    assert work(hub, SimpleNamespace(), None) == {"ran": True}  # type: ignore[arg-type]
    assert len(hub.asked) == 1


def test_done_names_the_pull_request_and_its_head() -> None:
    hub = Hub({"todo": {"id": TODO, "state": "done"}, "open_todos": 0})
    found = todos.todo_done(hub, TASK, TODO, "example-org/example-repo#42", HEAD)  # type: ignore[arg-type]
    assert hub.asked == [
        (
            "POST",
            f"/v1/tasks/{TASK}/todos/{TODO}/done",
            {"repo": "example-org/example-repo", "number": 42, "head_sha": HEAD},
        )
    ]
    assert found == {"task_id": TASK, "todo": {"id": TODO, "state": "done"}, "open_todos": 0}


def test_drop_and_pull_ask_their_routes() -> None:
    hub = Hub({"todo": {"id": TODO, "state": "dropped"}, "open_todos": 0}, {"todos": [], "next_before": None})
    todos.todo_drop(hub, TASK, TODO)  # type: ignore[arg-type]
    pulled = todos.todo_pull(hub, ORG, "example-org/example-repo#42", before=TODO)  # type: ignore[arg-type]
    assert hub.asked == [
        ("POST", f"/v1/tasks/{TASK}/todos/{TODO}/drop", {}),
        ("GET", f"/v1/orgs/{ORG}/pulls/example-org/example-repo/42/todos?before={TODO}", None),
    ]
    assert pulled == {"org_id": ORG, "pull": "example-org/example-repo#42", "todos": [], "next_before": None}


def test_reopen_asks_its_route_with_an_empty_body() -> None:
    hub: Any = Hub({"todo": {"id": TODO, "state": "open"}, "open_todos": 1})
    found = todos.todo_reopen(hub, TASK, TODO)
    assert hub.asked == [("POST", f"/v1/tasks/{TASK}/todos/{TODO}/reopen", {})]
    assert found == {"task_id": TASK, "todo": {"id": TODO, "state": "open"}, "open_todos": 1}


@pytest.mark.parametrize("on", [False, True])
def test_reopen_asks_the_switch_first(on: bool) -> None:
    """`todo reopen` is registered behind `command` like every command of the list: while the hub's switch is off it
    ends `hub_refused` `task_todos_off` after the one question, and with it on it asks its route."""
    features = ON if on else {"features": {todos.FEATURE: False}}
    hub: Any = Hub(features, {"todo": {"id": TODO, "state": "open"}, "open_todos": 1})
    work = todos.command(todos._reopen)
    args, context = SimpleNamespace(task=TASK, todo=TODO), cast(Any, None)
    if on:
        assert work(hub, args, context)["open_todos"] == 1
        assert hub.asked[1:] == [("POST", f"/v1/tasks/{TASK}/todos/{TODO}/reopen", {})]
        return
    with pytest.raises(PlatformError) as caught:
        work(hub, args, context)
    assert caught.value.fields.get("reason") == todos.SWITCHED_OFF
    assert hub.asked == [("GET", todos.CONFIG, None)]


@pytest.mark.parametrize(
    ("code", "detail", "reason"),
    [("conflict", {"reason": "todo_state"}, "todo_state"), ("quota_exceeded", {}, "open_todos_limit")],
)
def test_reopen_names_the_refusal_of_the_hub(code: str, detail: dict[str, Any], reason: str) -> None:
    """A to-do that is open already is `todo_state`, one more open to-do than the task may hold `open_todos_limit`."""
    hub: Any = Hub(refused(code, **detail))
    with pytest.raises(PlatformError) as caught:
        todos.todo_reopen(hub, TASK, TODO)
    assert (caught.value.fields.get("hub_error"), caught.value.fields.get("reason")) == (code, reason)


@pytest.mark.parametrize(
    ("code", "detail", "reason"),
    [
        ("conflict", {"reason": "todo_state"}, "todo_state"),
        ("conflict", {"reason": "todo_exists"}, "todo_exists"),
        ("conflict", {"reason": "head"}, "head"),
        ("not_found", {"reason": "pull"}, "pull"),
        ("quota_exceeded", {}, "open_todos_limit"),
        ("quota_exceeded", {"reason": "head"}, "open_todos_limit"),
        ("conflict", {}, None),
        ("conflict", {"reason": "voided"}, None),
        ("not_found", {"reason": "head"}, None),
        ("not_found", {}, None),
        ("forbidden", {"reason": "todo_state"}, None),
    ],
)
def test_the_refusals_of_the_hub(code: str, detail: dict[str, Any], reason: str | None) -> None:
    """`_call`: a reason the hub names in `detail.reason` is the command's reason only for its own code, so
    `todo_exists` stays apart from `todo_state`; any other refusal comes as it is."""
    hub = Hub(refused(code, **detail))
    with pytest.raises(PlatformError) as caught:
        todos.todo_drop(hub, TASK, TODO)  # type: ignore[arg-type]
    assert caught.value.fields.get("hub_error") == code
    assert caught.value.fields.get("reason") == reason


def test_an_error_without_a_code_of_the_hub_comes_as_it_is() -> None:
    error = PlatformError("hub_unreachable")
    hub = Hub(error)
    with pytest.raises(PlatformError) as caught:
        todos.todo_drop(hub, TASK, TODO)  # type: ignore[arg-type]
    assert caught.value is error


@pytest.mark.parametrize(
    ("work", "reason"),
    [
        (lambda hub: todos.todo_add(hub, TASK, ""), "text"),
        (lambda hub: todos.todo_add(hub, TASK, "x" * (todos.TEXT_MAX + 1)), "text"),
        (lambda hub: todos.todo_done(hub, TASK, TODO, "example-org/example-repo#42", "abc"), "head_sha"),
        (lambda hub: todos.todo_done(hub, TASK, TODO, "example-org/example-repo", HEAD), "pull_request"),
        (lambda hub: todos.todo_done(hub, TASK, "not-a-todo", "example-org/example-repo#42", HEAD), None),
        (lambda hub: todos.todo_drop(hub, "not-a-task", TODO), None),
        (lambda hub: todos.todo_reopen(hub, TASK, "not-a-todo"), None),
        (lambda hub: todos.todo_list(hub, "not-a-task"), None),
        (lambda hub: todos.todo_add(hub, "not-a-task", "what is left"), None),
        (lambda hub: todos.todo_pull(hub, ORG, "nope"), "pull_request"),
        (lambda hub: todos.todo_pull(hub, ORG, "example-org/example-repo#42", before="x"), None),
    ],
)
def test_the_arguments_are_checked_before_a_request(work: Any, reason: str | None) -> None:
    hub = Hub()
    with pytest.raises(PlatformError) as caught:
        work(hub)
    assert (caught.value.code, caught.value.fields.get("reason")) == ("invalid_argument", reason)
    assert hub.asked == []


# ------------------------------------------------------------------------------------------------------------- add


def test_add_seals_the_text_under_the_todo_id_before_it_asks_the_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    new = uuid7()
    hub = Hub(TASK_ROW, {"todo": {"id": new, "state": "open"}, "open_todos": 1})
    steps: list[tuple[Any, ...]] = []

    def seal(_account: Any, org: str, scope: tuple[str, str], kind: str, body: Any, **header: str) -> dict[str, Any]:
        steps.append(("seal", org, scope, kind, body, header))
        return {"sealed": new}

    monkeypatch.setattr(todos, "uuid7", lambda: new)
    monkeypatch.setattr(todos, "seal", seal)
    monkeypatch.setattr(todos, "posted", lambda _account, event: steps.append(("posted", event, len(hub.asked))))
    found = todos.todo_add(hub, TASK, "what is left")  # type: ignore[arg-type]
    header = {"wg": WG_ID, "task": TASK, "ref": new}
    # the text is sealed and stored after the task row was read and before the hub is asked to add the to-do
    assert steps == [
        ("seal", ORG, (WG, WG_ID), todos.KIND, {"text": "what is left"}, header),
        ("posted", {"sealed": new}, 1),
    ]
    assert hub.asked == [("GET", f"/v1/tasks/{TASK}", None), ("POST", f"/v1/tasks/{TASK}/todos", {"todo_id": new})]
    assert found == {"task_id": TASK, "todo": {"id": new, "state": "open", "text": "what is left"}, "open_todos": 1}


@pytest.mark.parametrize("added", [None, "a to-do", {"id": TODO}, {"state": "open"}])
def test_add_refuses_an_answer_that_names_another_todo(monkeypatch: pytest.MonkeyPatch, added: Any) -> None:
    monkeypatch.setattr(todos, "seal", lambda *_args, **_header: {})
    monkeypatch.setattr(todos, "posted", lambda _account, _event: None)
    hub = Hub(TASK_ROW, {"todo": added, "open_todos": 1})
    with pytest.raises(PlatformError) as caught:
        todos.todo_add(hub, TASK, "what is left")  # type: ignore[arg-type]
    assert (caught.value.code, caught.value.fields.get("reason")) == ("hub_refused", "response_invalid")


@pytest.mark.parametrize(("code", "reason"), [("conflict", "todo_exists"), ("quota_exceeded", "open_todos_limit")])
def test_add_names_the_refusal_of_the_hub(monkeypatch: pytest.MonkeyPatch, code: str, reason: str) -> None:
    monkeypatch.setattr(todos, "seal", lambda *_args, **_header: {})
    monkeypatch.setattr(todos, "posted", lambda _account, _event: None)
    hub = Hub(TASK_ROW, refused(code, reason=reason))
    with pytest.raises(PlatformError) as caught:
        todos.todo_add(hub, TASK, "what is left")  # type: ignore[arg-type]
    assert (caught.value.fields.get("hub_error"), caught.value.fields.get("reason")) == (code, reason)


# ------------------------------------------------------------------------------------------------------------ list


def _event(ref: str, **fields: Any) -> dict[str, Any]:
    """An opened event of the task (`open_item`'s shape) for `ref`."""
    return {"ref": ref, "task": TASK, **fields}


def _added(ref: str, text: str) -> dict[str, Any]:
    """The opened `operation.params` body of a session's `task.todo_add` whose operation is `ref`."""
    return {"operation_id": ref, "type": todo_words.ADD_TYPE, "params": {"text": text}}


def test_list_opens_the_text_of_each_todo_of_its_page_in_one_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_texts`: one read of the task's events of both text kinds for the whole page (audit of #2291: no read per
    to-do); only an event whose stored `ref` is a to-do of the page is opened, it must be of its to-do's own kind
    (`task.todo` for a person's, `operation.params` for a session's), and the newest verified event decides; an event
    that does not verify, of another task, ref or kind, of another operation or whose body is no object is passed
    over, and a to-do without a readable event is `none`."""
    person, newer, locked, foreign, session, sealed, unknown, other = (uuid7() for _ in range(8))
    origins = {person: "person", newer: "person", locked: "person", foreign: "person"}
    origins |= {session: "session", sealed: "session", unknown: "session", other: "session"}
    kinds = {"person": todos.KIND, "session": "operation.params"}
    outside = uuid7()

    def stored(ref: str, opened: dict[str, Any] | None, kind: str | None = None) -> dict[str, Any]:
        """A stored item whose header names `ref`, and what `open_item` makes of it (None: it does not verify)."""
        if opened is not None:
            opened = {"kind": kind or kinds[origins.get(ref, "person")], **opened}
        return {"event": {"header": {"ref": ref}}, "opened": opened}

    items = [
        stored(person, _event(person, body={"text": "a person's"})),
        stored(newer, _event(newer, body={"text": "older"})),
        stored(newer, None),
        stored(locked, _event(locked, body={"text": "readable"})),
        stored(session, _event(session, body=_added(session, "a session's"))),
        stored(sealed, _event(sealed, body=_added(sealed, "readable"))),
        stored(foreign, _event(foreign, body={"text": "elsewhere"}, task=uuid7())),
        stored(foreign, _event(uuid7(), body={"text": "other"})),
        stored(foreign, _event(foreign, body="a text without its object")),
        stored(foreign, _event(foreign, body={"text": "of a session's kind"}), kind="operation.params"),
        stored(other, _event(other, body={**_added(other, "done"), "type": "task.todo_done"})),
        stored(other, _event(other, body=_added(uuid7(), "of another operation"))),
        stored(other, _event(other, body={"operation_id": other, "type": todo_words.ADD_TYPE, "params": "text"})),
        stored(other, _event(other, body=_added(other, "of a person's kind")), kind=todos.KIND),
        stored(outside, _event(outside, body={"text": "not on this page"})),
        {"event": "no header"},
        stored(newer, _event(newer, body={"text": "newer"})),
        stored(locked, _event(locked, locked=True)),
        stored(sealed, _event(sealed, locked=True)),
    ]
    asked: list[tuple[str, dict[str, str]]] = []
    opened: list[Any] = []
    # Review 2 of #2380 at c874080, D1: the read goes page by page, and each page is passed over before the next is
    # asked for, so the task's other events are never all held at once; the newest verified event of a later page wins
    pages = [items[:9], items[9:16], items[16:]]
    log: list[Any] = []

    def scope_pages(_account: Any, wg: str, query: dict[str, str]) -> Iterator[list[Any]]:
        asked.append((wg, query))
        for number, page in enumerate(pages):
            log.append(("page", number))
            yield page

    def open_item(_account: Any, org: str, scope: tuple[str, str], item: Any, ring: Any) -> Any:
        assert (org, scope, ring) == (ORG, (WG, WG_ID), RING)
        opened.append(item)
        log.append(("open", next(number for number, page in enumerate(pages) if any(i is item for i in page))))
        return item["opened"]

    monkeypatch.setattr(todos, "scope_pages", scope_pages)
    monkeypatch.setattr(todos, "open_item", open_item)
    listed = [{"id": todo, "origin": origin, "state": "open"} for todo, origin in origins.items()]
    hub = Hub(TASK_ROW, {"todos": listed, "next_after": 8, "open_todos": 8})
    found = todos.todo_list(hub, TASK)  # type: ignore[arg-type]
    assert hub.asked == [("GET", f"/v1/tasks/{TASK}", None), ("GET", f"/v1/tasks/{TASK}/todos", None)]
    assert asked == [(WG_ID, {"kinds": "task.todo,operation.params", "task": TASK})]
    on_page = [item for item in items if isinstance(item["event"], dict) and item["event"]["header"]["ref"] != outside]
    assert opened == on_page
    # every event of a page is opened after that page came and before the next one is asked for
    assert [entry for entry in log if entry[0] == "page"] == [("page", 0), ("page", 1), ("page", 2)]
    for position, entry in enumerate(log):
        if entry[0] == "open":
            came = [earlier[1] for earlier in log[:position] if earlier[0] == "page"]
            assert came[-1] == entry[1], (position, entry)
    assert {todo["id"]: (todo["text"], todo["text_state"]) for todo in found["todos"]} == {
        person: ("a person's", "available"),
        newer: ("newer", "available"),
        locked: (todo_words.SENTENCES["locked"], "locked"),
        foreign: (todo_words.SENTENCES["none"], "none"),
        session: ("a session's", "available"),
        sealed: (todo_words.SENTENCES["locked"], "locked"),
        unknown: (todo_words.SENTENCES["none"], "none"),
        other: (todo_words.SENTENCES["none"], "none"),
    }
    assert [(todo["origin"], todo["state"]) for todo in found["todos"]] == [(o, "open") for o in origins.values()]
    assert (found["task_id"], found["next_after"], found["open_todos"]) == (TASK, 8, 8)


def test_list_reads_the_words_of_a_review_todo_from_its_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    """`review_texts`: the finding's own words, else the verdict's whole summary; a verdict of the same task comes with
    the page's one read, one of another task or workgroup is read by its reference once for all its to-dos, and a
    workgroup the user does not read says so; a record without a named verdict has no text, and none is ever null."""
    worded, plain, moved, closed, unnamed = (uuid7() for _ in range(5))
    records = {todo: uuid7() for todo in (worded, moved, closed, unnamed)}
    records[plain] = records[worded]
    here, there, hidden = uuid7(), uuid7(), uuid7()
    other_task, hidden_wg = uuid7(), uuid7()
    pull = {"repo": "example-org/example-repo", "number": 42}

    def verdict(ref: str, task: str, *findings: dict[str, Any], number: int = 42) -> dict[str, Any]:
        params = {"number": number, "summary": f"Summary of {ref}.", "record": {"findings": list(findings)}}
        body = {"operation_id": ref, "type": "review.verdict", "params": params}
        opened = {"ref": ref, "task": task, "kind": todos.SESSION_KIND, "body": body}
        return {"event": {"header": {"ref": ref}}, "opened": opened}

    own = verdict(here, TASK, {"class": "hint"}, {"class": "task_todo", "text": "Name it."}, {"class": "task_todo"})
    asked: list[tuple[str, dict[str, str]]] = []

    def scope_pages(_account: Any, wg: str, query: dict[str, str]) -> Iterator[list[Any]]:
        asked.append((wg, query))
        if wg == hidden_wg:
            raise refused("not_found")
        yield [verdict(there, other_task, {"class": "task_todo"})] if "ref" in query else [own]

    monkeypatch.setattr(todos, "scope_pages", scope_pages)
    monkeypatch.setattr(todos, "open_item", lambda *args, **_ring: args[3]["opened"])
    listed = [
        {"id": todo, "origin": "review", "record_id": records[todo], "finding_position": position, "pull": pull}
        for todo, position in ((worded, 2), (plain, 3), (moved, 1), (closed, 1), (unnamed, 1))
    ]
    named = {
        records[worded]: {"operation_id": here, "wg_id": WG_ID, "task_id": TASK},
        records[moved]: {"operation_id": there, "wg_id": WG_ID, "task_id": other_task},
        records[closed]: {"operation_id": hidden, "wg_id": hidden_wg, "task_id": TASK},
    }
    hub: Any = Hub(TASK_ROW, {"todos": listed, "next_after": None, "open_todos": 5, "review_texts": named})
    found = todos.todo_list(hub, TASK)
    assert {todo["id"]: (todo["text"], todo["text_state"]) for todo in found["todos"]} == {
        worded: ("Name it.", "available"),
        plain: (f"Summary of {here}.", "review_summary"),
        moved: (f"Summary of {there}.", "review_summary"),
        closed: (todo_words.SENTENCES["unreadable"], "unreadable"),
        unnamed: (todo_words.SENTENCES["none"], "none"),
    }
    assert "review_texts" not in found
    assert asked == [
        (WG_ID, {"kinds": "task.todo,operation.params", "task": TASK}),
        (WG_ID, {"kinds": "operation.params", "task": other_task, "ref": there}),
        (hidden_wg, {"kinds": "operation.params", "task": TASK, "ref": hidden}),
    ]


@pytest.mark.parametrize(
    "named",
    [None, "text", {}, {"operation_id": 1, "wg_id": WG_ID, "task_id": TASK}, {"operation_id": TODO, "wg_id": WG_ID}],
    ids=["null", "no-object", "empty", "no-text-id", "without-task"],
)
def test_a_malformed_reference_to_a_verdict_names_no_place(named: object) -> None:
    todo = {"id": TODO, "origin": "review", "record_id": "r"}
    assert todo_words.place(todo, wg_id=WG_ID, task_id=TASK, review_texts={"r": named}) is None
    assert todo_words.place(todo, wg_id=WG_ID, task_id=TASK, review_texts=named) is None


def test_a_verdict_of_another_pull_request_gives_no_words() -> None:
    todo = {"origin": "review", "finding_position": 1, "pull": {"number": 42}}
    ref = uuid7()
    body = {"operation_id": ref, "type": "review.verdict", "params": {"number": 43, "summary": "Another one."}}
    assert todo_words.words(todo, ref=ref, body=body) is None
    assert todo_words.words(todo, ref=uuid7(), body=body) is None
    assert todo_words.words({**todo, "pull": {"number": 43}}, ref=ref, body=body) == {
        "text": "Another one.",
        "text_state": "review_summary",
    }


def test_a_refusal_of_another_kind_ends_the_read_of_a_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    def scope_pages(*_args: Any) -> Iterator[list[Any]]:
        raise refused("rate_limited")

    monkeypatch.setattr(todos, "scope_pages", scope_pages)
    record = uuid7()
    listed = [{"id": TODO, "origin": "review", "record_id": record, "finding_position": 1, "pull": {"number": 42}}]
    named = {record: {"operation_id": uuid7(), "wg_id": uuid7(), "task_id": TASK}}
    hub: Any = Hub(TASK_ROW, {"todos": listed, "next_after": None, "open_todos": 1, "review_texts": named})
    with pytest.raises(PlatformError) as caught:
        todos.todo_list(hub, TASK)
    assert caught.value.fields.get("hub_error") == "rate_limited"


def test_list_shows_a_summary_once_and_ends_its_page_within_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """`todo_words.page`, the rule of `task.todo_list`: the hub's page of 50 to-dos of 25 reviews is cut where the
    answer would pass the bound, and `next_after` names its last to-do."""
    records = [uuid7() for _ in range(25)]
    listed = [
        {"id": uuid7(), "origin": "review", "position": at + 1, "record_id": records[at // 2]} for at in range(50)
    ]
    words = {str(todo["id"]): todo_words.shown(todo_words.SUMMARY, "x" * 4000) for todo in listed}
    monkeypatch.setattr(todos, "_texts", lambda *_args: words)
    hub: Any = Hub(TASK_ROW, {"todos": listed, "next_after": 50, "open_todos": 50})
    found = todos.todo_list(hub, TASK)
    shown = found["todos"]
    assert 2 < len(shown) < 50
    assert found["next_after"] == shown[-1]["position"] == len(shown)
    assert [todo["text"] for todo in shown[:2]] == ["x" * 4000, todo_words.SUMMARY_AT.format(position=1)]
    printed = io.StringIO()
    emit(printed, {"ok": True, **found})
    assert len(json.dumps(printed.getvalue(), ensure_ascii=False).encode()) <= 32 * 1024


def test_list_pages_by_position_and_an_empty_page_reads_no_event(monkeypatch: pytest.MonkeyPatch) -> None:
    def unread(*_args: Any) -> list[Any]:
        raise AssertionError("an empty page read events")

    monkeypatch.setattr(todos, "scope_pages", unread)
    hub = Hub(TASK_ROW, {"todos": [], "next_after": None, "open_todos": 0})
    found = todos.todo_list(hub, TASK, after=50)  # type: ignore[arg-type]
    assert hub.asked[1] == ("GET", f"/v1/tasks/{TASK}/todos?after=50", None)
    assert found == {"task_id": TASK, "todos": [], "next_after": None, "open_todos": 0}


@pytest.mark.parametrize(
    "answers",
    [
        ({"task": None},),
        ({"task": {"org_id": ORG}},),
        ({"task": {"org_id": ORG, "wg_id": 7}},),
        (TASK_ROW, {"todos": None}),
        (TASK_ROW, {"todos": [{"id": TODO}, "a to-do"]}),
    ],
)
def test_list_refuses_an_answer_that_does_not_verify(answers: tuple[Any, ...]) -> None:
    hub = Hub(*answers)
    with pytest.raises(PlatformError) as caught:
        todos.todo_list(hub, TASK)  # type: ignore[arg-type]
    assert (caught.value.code, caught.value.fields.get("reason")) == ("hub_refused", "response_invalid")
    assert len(hub.asked) == len(answers)


def test_list_and_pull_pass_a_refusal_of_the_hub_on() -> None:
    hub: Any = Hub(TASK_ROW, refused("not_found"), refused("not_found"))
    works: list[Callable[[], dict[str, Any]]] = [
        lambda: todos.todo_list(hub, TASK),
        lambda: todos.todo_pull(hub, ORG, "example-org/example-repo#42"),
    ]
    for work in works:
        with pytest.raises(PlatformError) as caught:
            work()
        assert (caught.value.fields.get("hub_error"), caught.value.fields.get("reason")) == ("not_found", None)
    assert hub.asked[-1] == ("GET", f"/v1/orgs/{ORG}/pulls/example-org/example-repo/42/todos", None)
