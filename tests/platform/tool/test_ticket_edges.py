"""The edges of ADR-455 in the agent tool that a real hub does not reach on purpose: values this user cannot open
(`fields_locked`), an older hub that refuses `imported`, the history's paging to its limit, two tasks holding one key
(a race of two writers), and the checks of the commands' functions that the argument parser already guards."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import customfields, labels, sessions, taskhistory, taskimport, tasks, taskviews, tickets
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

ORG, WG, TOPIC, F1, F2, L1, T1, T2 = (uuid7() for _ in range(8))


def _reason(error: pytest.ExceptionInfo[PlatformError]) -> object:
    return error.value.fields.get("reason")


class Hub:
    """An account whose `call` answers from a function."""

    def __init__(self, answer: Any, user: str = "u1") -> None:
        self.answer = answer
        self.user_id = user
        self.calls: list[tuple[str, str]] = []

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        self.calls.append((method, path))
        found: dict[str, Any] = self.answer(method, path, body)
        return found


def test_locked_values_are_never_overwritten() -> None:
    locked = customfields.Stored({}, [], locked=True)
    with pytest.raises(PlatformError) as error:
        tickets.custom_changes(None, ORG, TOPIC, locked, tickets.Ticket(labels=("x",)))  # type: ignore[arg-type]
    assert _reason(error) == "fields_locked"
    assert tickets.custom_changes(None, ORG, TOPIC, locked, tickets.Ticket()) is None  # type: ignore[arg-type]


def test_an_older_hub_refuses_imported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tickets, "seal", lambda *_args, **_kwargs: {})

    def refuse(pointers: list[str]) -> Any:
        def answer(_method: str, _path: str, _body: object) -> dict[str, Any]:
            error = PlatformError("hub_refused", hub_error="request_invalid", status=400)
            error.detail = {"pointers": pointers}
            raise error

        return answer

    place = (ORG, WG, T1)
    with pytest.raises(PlatformError) as error:
        tickets.capture_request(Hub(refuse(["/imported"])), place, {"title": "T"}, {}, True)  # type: ignore[arg-type]
    assert _reason(error) == "hub_outdated"
    for pointers, imported in ((["/urgency"], True), (["/imported"], False)):
        with pytest.raises(PlatformError) as error:
            tickets.capture_request(Hub(refuse(pointers)), place, {"title": "T"}, {}, imported)  # type: ignore[arg-type]
        assert error.value.fields["hub_error"] == "request_invalid"


def _audit(seq: int) -> dict[str, Any]:
    return {
        "seq": seq,
        "at": f"2026-12-02T10:00:{seq % 60:02d}.000Z",
        "actor_kind": "user",
        "actor_id": "u1",
        "action": "task.fields",
        "result": "ok",
        "task_id": T1,
        "detail": {"status": "todo"},
    }


def test_the_history_pages_to_its_limit() -> None:
    def endless(_method: str, path: str, _body: object) -> dict[str, Any]:
        return {"rows": [_audit(len(hub.calls)), {**_audit(0), "task_id": T2}, {"seq": "x"}], "next_before": "c"}

    hub = Hub(endless)
    rows, read_back_to = taskhistory.audit_rows(hub, ORG, T1)  # type: ignore[arg-type]
    assert (len(hub.calls), len(rows)) == (taskhistory.PAGES, taskhistory.PAGES)
    assert read_back_to == rows[0]["at"]
    assert "before=c" in hub.calls[1][1]
    assert "action=task&" in hub.calls[0][1]  # only the task's own actions, as the web asks
    empty = Hub(lambda *_args: {"rows": [], "next_before": "c"})
    assert taskhistory.audit_rows(empty, ORG, T1) == ([], None)  # type: ignore[arg-type]


class Known:
    """What `task import` checks rows against, without a hub."""

    def __init__(self, tasks: list[tuple[str, dict[str, Any], customfields.Stored]]) -> None:
        self.account = Hub(lambda *_args: {}, user="u1")
        self.org, self.wg, self.topic = ORG, WG, TOPIC
        self.fields = [
            {"id": F1, "name": "ID", "type": "text", "unique": True},
            {"id": F2, "name": "Code", "type": "text", "unique": True},
        ]
        self.by_id = {field["id"]: field for field in self.fields}
        self.people = {"u1": "Ada", "u2": "Sam", "u3": "Sam"}
        self.labels = {L1: {"name": "old", "color": None, "archived": True}}
        self.tasks = tasks
        self.meta: dict[str, dict[str, str]] = {}


def test_import_rows_against_a_race() -> None:
    held = customfields.Stored({F1: "K-1", F2: "C-1"}, [])
    twice = Known(
        [
            (WG, {"task_id": T1, "status": "todo"}, held),
            (WG, {"task_id": T2, "status": "todo"}, held),
        ]
    )
    planned = _plan(twice, [{"ID": "k-1", "Code": "c-2", "title": "T"}])
    assert [error["reason"] for error in planned[0].errors] == ["key_ambiguous"]
    taken = Known([(WG, {"task_id": T1, "status": "todo"}, held)])
    planned = _plan(taken, [{"ID": "K-2", "Code": "C-1", "title": "T"}, {"ID": "K-1", "Code": "C-1", "title": "T"}])
    assert [error["reason"] for error in planned[0].errors] == ["unique_taken"]
    # the task the key finds may hold the other unique value itself; the file may not hold it twice
    assert [error["reason"] for error in planned[1].errors] == ["unique_duplicate"]
    locked = Known([(WG, {"task_id": T1, "status": "todo"}, customfields.Stored({F1: "K-1"}, [], locked=True))])
    planned = _plan(locked, [{"ID": "K-1", "title": "T"}])
    assert [error["reason"] for error in planned[0].errors] == ["fields_locked"]


def _plan(known: Known, rows: list[dict[str, str]]) -> list[taskimport.Planned]:
    mapped = {"ID": f"field:{F1}", "Code": f"field:{F2}", "title": "title"}
    return taskimport.plan(known, rows, mapped, taskimport.Options(), F1)  # type: ignore[arg-type]


def test_import_people_and_labels() -> None:
    known = Known([])
    assert taskimport.person(known, " ") is None  # type: ignore[arg-type]
    assert taskimport.person(known, "me") == "u1"  # type: ignore[arg-type]
    assert taskimport.person(known, "u2") == "u2"  # type: ignore[arg-type]
    assert taskimport.person(known, "Ada") == "u1"  # type: ignore[arg-type]
    for name, reason in (("Sam", "assignee_ambiguous"), ("ada", "assignee_unknown")):
        with pytest.raises(PlatformError) as error:
            taskimport.person(known, name)  # type: ignore[arg-type]
        assert _reason(error) == reason
    assert taskimport.label_names(known, "a; b;;", True) == ["a", "b"]  # type: ignore[arg-type]
    for text, create, reason in (("old", True, "label_archived"), ("new", False, "label_unknown")):
        with pytest.raises(PlatformError) as error:
            taskimport.label_names(known, text, create)  # type: ignore[arg-type]
        assert _reason(error) == reason
    with pytest.raises(PlatformError) as error:
        taskimport.label_names(known, ";".join(f"l{n}" for n in range(21)), True)  # type: ignore[arg-type]
    assert _reason(error) == "labels_too_many"


def test_task_show_refuses_a_page_out_of_range() -> None:
    """`task show` (touched by ADR-455 for the fields and labels) refuses `--limit 0` and a negative `--before`
    before it asks the hub."""
    for limit, before in ((0, None), (5, -1)):
        with pytest.raises(PlatformError) as error:
            tasks.task_show(None, T1, limit, before)  # type: ignore[arg-type]
        assert error.value.code == "invalid_argument"


def test_row_filters_of_the_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    rule = tickets.RowFilter(L1, {F1: {"min": 1}}, True)
    stored = customfields.Stored
    assert not rule.matches(stored({F1: 2}, []), True)  # without the label
    assert not rule.matches(stored({}, [L1], locked=True), True)  # values this user cannot open pass no field filter
    assert not rule.matches(stored({F1: 0}, [L1]), True)
    assert not rule.matches(stored({F1: 2}, [L1]), False)  # not "not unique"
    assert rule.matches(stored({F1: 2}, [L1]), True)
    asked: list[object] = []
    unique = [{"id": F1, "name": "ID", "type": "text", "unique": True}]

    def definitions(_account: Any, _org: str, topic: str | None = None) -> dict[str, Any]:
        asked.append(topic)
        return {str(topic): unique if topic == TOPIC else []}

    held = [("w", {"task_id": "x"}, stored({F1: "a"}, [])), ("w", {"task_id": "y"}, stored({F1: " A"}, []))]
    monkeypatch.setattr(customfields, "definitions", definitions)
    monkeypatch.setattr(customfields, "topic_tasks", lambda _a, _o, topic: held if topic == TOPIC else [])
    assert rule.doubled_tasks(None, ORG, [TOPIC, T2]) == {"x", "y"}  # type: ignore[arg-type]
    assert rule.doubled_tasks(None, ORG, [TOPIC]) == {"x", "y"}  # type: ignore[arg-type]
    assert asked == [TOPIC, T2]  # each topic read once


def test_the_topic_scan_pages_to_the_end() -> None:
    """The uniqueness check reads every task of the topic: no cut-off after `OVERVIEW_PAGES` pages, as the dashboard
    has; the dashboard keeps its bound."""
    pages = 25

    def answer(_method: str, path: str, _body: object) -> dict[str, Any]:
        page = len(hub.calls)
        rows = [{"task_id": f"t{page}", "wg_id": WG}, {"task_id": "foreign", "wg_id": T2}]
        return {"tasks": rows, "next_before": str(page) if page < pages else None}

    hub = Hub(answer)
    rows = sessions.wg_tasks(hub, WG, None, {"topic": TOPIC}, pages=None)  # type: ignore[arg-type]
    assert (len(hub.calls), len(rows)) == (pages, pages)
    assert "topic=" in hub.calls[0][1]
    assert "before=24" in hub.calls[-1][1]
    hub = Hub(answer)
    assert len(sessions.wg_tasks(hub, WG, None)) == sessions.OVERVIEW_PAGES  # type: ignore[arg-type]


def test_person_names_prefer_the_person_and_fall_back_to_its_agent() -> None:
    class Principal:
        def __init__(self, kind: str) -> None:
            self.kind = kind

    class State:
        def __init__(self) -> None:
            kinds = {"u1": "user", "a1": "agent", "a2": "agent", "d1": "device"}
            self.principals = {principal: Principal(kind) for principal, kind in kinds.items()}

        def acting(self, principal: str) -> str:
            return {"a1": "u1", "a2": "u2"}.get(principal, principal)

    class Directory:
        def __init__(self) -> None:
            self.state = State()
            self.members = {"u1": "Ada", "a1": "Ada's agent", "a2": "Bob", "d1": "Mac", "gone": "Old"}

        def org_log(self, _org: str) -> Directory:
            return self

        def names(self, _org: str) -> Directory:
            return self

    assert tickets.person_names(Directory(), ORG) == {"u1": "Ada", "u2": "Bob"}  # type: ignore[arg-type]


def test_a_reading_command_asks_each_source_once() -> None:
    """`Account.cached_reads`: a repeated `GET` is answered from its first answer (a copy), writes always go to the
    hub, and outside it every request goes to the hub."""
    asked: list[tuple[str, str]] = []

    class Client:
        def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
            asked.append((method, path))
            return {"rows": [len(asked)]}

    account = object.__new__(Account)
    account.client = Client()  # type: ignore[assignment]
    account._reads = None
    with account.cached_reads():
        first = account.call("GET", "/a")
        first["rows"].append("changed")
        assert account.call("GET", "/a") == {"rows": [1]}
        with account.cached_reads():  # nested: the same cache
            assert account.call("GET", "/a") == {"rows": [1]}
        account.call("POST", "/a", {})
        assert account.call("GET", "/a") == {"rows": [3]}  # a write empties the cache
    assert account._reads is None
    account.call("GET", "/a")
    assert asked == [("GET", "/a"), ("POST", "/a"), ("GET", "/a"), ("GET", "/a")]

    # a command's work run within the cache
    def work(acc: Account, _args: Any, _context: Any) -> dict[str, Any]:
        return {"same": acc.call("GET", "/b") == acc.call("GET", "/b")}

    assert Account.reading(work)(account, None, None) == {"same": True}
    assert asked.count(("GET", "/b")) == 1


def test_checks_the_parser_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(PlatformError) as error:
        taskviews.view_save(None, ORG, "X", taskviews.ViewChange(mode="board"))  # type: ignore[arg-type]
    assert _reason(error) == "mode_invalid"
    for given, reason in (
        ({"state": "later"}, "state_invalid"),
        ({"title": "a\nb"}, "title_filter_invalid"),
        ({"search": "x" * 201}, "search_invalid"),
    ):
        with pytest.raises(PlatformError) as error:
            taskviews.checked_filters(None, ORG, given)  # type: ignore[arg-type]
        assert _reason(error) == reason
    label = {"ref": L1, "author": "u1", "body": {"name": "a", "color": None, "archived": False}}
    monkeypatch.setattr(labels, "_opened", lambda *_args: [label])
    with pytest.raises(PlatformError) as error:
        labels.label_edit(None, ORG, "a", color="teal")  # type: ignore[arg-type]
    assert _reason(error) == "color_invalid"
