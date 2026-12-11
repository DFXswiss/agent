"""U-HUB-tasks (ADR-906 section 6; work package WM-10): the hub part of a query on the task list and the counters -
the tree and every refusal with its pointer, the registry of fields and functions, the order with its cursor, the
grouped count, the time zone of a request, the list function `linkedTasks` and what it shows of a task the caller
cannot read, the sealed kind `filter.profile` - and all of it switched off: the parameters are refused like unknown
ones, the kind like a kind the hub does not have, and the routes answer as before.

That the hub selects the same rows as a client is `test_query_vectors.py`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.errors import HubError
from agent_hub.events import store as event_store
from agent_hub.features import KIND_FEATURES, WORK_MANAGEMENT, Switches
from agent_hub.registry import RegistryError
from agent_hub.tasks import days, query, read
from agent_hub.tasks.query import CODE, DURATION, ID, NUMBER, TASK, TIME, USER, QueryField, QueryFunction, Reader
from tests.platform.hub.conftest import SWITCHED_OFF, switched_off
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk

Json = dict[str, Any]
A_USER = "0193a000-0000-7000-8000-0000000000b1"
NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def discovered() -> Iterator[None]:
    """Every test starts and ends with the discovered fields and functions and with every kind taken."""
    query.configure()
    yield
    query.configure()
    event_store.configure()


def _capture(desk: Desk, actor: Actor | None = None, wg: str | None = None) -> str:
    who, scope = actor or desk.scene.writer, wg or desk.wg
    task = new_id()
    events = [desk.scene.wg_event(who, "task.meta", task=task, scope_id=scope, wg=scope)]
    response = who.browser.post("/v1/tasks", json={"task_id": task, "wg_id": scope, "events": events})
    assert response.status_code == 200, response.text
    return task


def _set(desk: Desk, task: str, **fields: Any) -> None:
    response = desk.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json=fields)
    assert response.status_code == 200, response.text


def _get(actor: Actor, path: str, *, free: bool = False, **params: Any) -> Any:
    """A `GET` with query parameters; `free`: a request that is out of its contract on purpose."""
    return actor.browser.get(path, params=params, **({"extensions": {"contract": False}} if free else {}))


def _list(desk: Desk, tree: Any = None, actor: Actor | None = None, *, free: bool = False, **params: Any) -> Any:
    more = {} if tree is None else {"query": tree if isinstance(tree, str) else json.dumps(tree)}
    return _get(actor or desk.scene.writer, f"/v1/workgroups/{desk.wg}/tasks", free=free, **more, **params)


def _ids(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [row["task_id"] for row in response.json()["tasks"]]


def _refused(response: Any, *pointers: str) -> None:
    detail = {"detail": {"pointers": list(pointers)}} if pointers else {}
    assert (response.status_code, response.json()) == (400, {"error": "request_invalid", **detail}), response.text


def _leaf(field: str, op: str, **more: Any) -> Json:
    return {"field": field, "op": op, **more}


# --- the tree and its refusals ---

BAD_TREES: list[tuple[Any, str]] = [
    ("{}" + " " * (query.MAX_TEXT - 1), "/query"),  # a tree in form, one character over the bound
    ("{not json", "/query"),
    ("[" * 5000, "/query"),
    ("[]", "/query"),
    ({"where": _leaf("status", "=", value="todo"), "limit": 1}, "/query"),
    ({"where": []}, "/query/where"),
    ({"where": {"and": []}}, "/query/where/and"),
    ({"where": {"or": "x"}}, "/query/where/or"),
    ({"where": {"and": [_leaf("status", "=", value="todo")] * (query.MAX_LEAVES + 1)}}, "/query/where/and"),
    (
        {"where": {"or": [{"and": [_leaf("status", "empty")] * 30}, {"and": [_leaf("status", "empty")] * 30}]}},
        "/query/where/or/1/and/20",
    ),
    (
        {"where": {"not": {"not": {"not": {"not": {"not": {"not": {"not": {"not": _leaf("status", "empty")}}}}}}}}},
        "/query/where" + "/not" * 8,
    ),
    ({"where": {"not": 1}}, "/query/where/not"),
    ({"where": {"and": [1]}}, "/query/where/and/0"),
    ({"where": {"field": "status"}}, "/query/where"),
    ({"where": _leaf("nope", "=", value="x")}, "/query/where/field"),
    ({"where": _leaf(7, "=", value="x")}, "/query/where/field"),  # type: ignore[arg-type]
    ({"where": _leaf("status", "~", value="x")}, "/query/where/op"),
    ({"where": _leaf("status", 1, value="x")}, "/query/where/op"),  # type: ignore[arg-type]
    ({"where": _leaf("status", "<", value="todo")}, "/query/where/op"),
    ({"where": _leaf("created", "in", values=["2026-11-21"])}, "/query/where/op"),
    ({"where": _leaf("status", "=", values=["todo"])}, "/query/where"),
    ({"where": _leaf("status", "in", value="todo")}, "/query/where"),
    ({"where": _leaf("status", "empty", value="todo")}, "/query/where"),
    ({"where": _leaf("status", "in", values=[])}, "/query/where/values"),
    ({"where": _leaf("status", "in", values="todo")}, "/query/where/values"),
    ({"where": _leaf("number", "in", values=[1] * (query.MAX_VALUES + 1))}, "/query/where/values"),
    ({"where": _leaf("task", "in", list="linkedTasks")}, "/query/where"),
    ({"where": {"and": [_leaf("status", "=", value="done")]}}, "/query/where/and/0/value"),
    ({"where": _leaf("status", "in", values=["todo", 1])}, "/query/where/values/1"),
    ({"where": _leaf("number", "=", value="1")}, "/query/where/value"),
    ({"where": _leaf("number", "=", value=True)}, "/query/where/value"),
    ({"where": _leaf("number", "=", value=2**53)}, "/query/where/value"),
    ({"where": _leaf("number", "=", value=1.5)}, "/query/where/value"),
    ({"where": _leaf("topic", "=", value="nope")}, "/query/where/value"),
    ({"where": _leaf("topic", "=", value=A_USER.upper())}, "/query/where/value"),
    ({"where": _leaf("topic", "=", value=7)}, "/query/where/value"),
    ({"where": _leaf("topic", "=", value={"fn": "currentUser"})}, "/query/where/value"),
    ({"where": _leaf("assignee", "=", value={"fn": "now"})}, "/query/where/value/fn"),
    ({"where": _leaf("assignee", "=", value={"fn": "nope"})}, "/query/where/value/fn"),
    ({"where": _leaf("assignee", "=", value={"fn": 1})}, "/query/where/value/fn"),
    ({"where": _leaf("assignee", "=", value={"fn": "currentUser", "x": 1})}, "/query/where/value"),
    ({"where": _leaf("assignee", "=", value={"fn": "currentUser", "args": [1]})}, "/query/where/value/args"),
    ({"where": _leaf("assignee", "=", value={"fn": "currentUser", "args": "x"})}, "/query/where/value/args"),
    ({"where": _leaf("task", "=", value={"number": 0})}, "/query/where/value/number"),
    ({"where": _leaf("task", "=", value={"number": "1"})}, "/query/where/value/number"),
    ({"where": _leaf("task", "=", value={"id": A_USER})}, "/query/where/value"),
    ({"where": _leaf("task", "=", value="nope")}, "/query/where/value"),
    ({"where": _leaf("task", "=", value={"fn": "linkedTasks", "args": [A_USER]})}, "/query/where/value"),
    ({"where": _leaf("task", "in", list={"fn": "currentUser"})}, "/query/where/list/fn"),
    ({"where": _leaf("task", "in", list={"fn": "linkedTasks"})}, "/query/where/list/args"),
    ({"where": _leaf("task", "in", list={"fn": "linkedTasks", "args": [A_USER, "nope"]})}, "/query/where/list/args/1"),
    ({"where": _leaf("task", "in", list={"fn": "linkedTasks", "args": [A_USER, 1]})}, "/query/where/list/args/1"),
    ({"where": _leaf("task", "in", list={"fn": "linkedTasks", "args": ["nope"]})}, "/query/where/list/args/0"),
    ({"where": _leaf("workgroup", "in", list={"fn": "linkedTasks", "args": [A_USER]})}, "/query/where/list/fn"),
    ({"where": _leaf("created", "=", value="2026-02-30")}, "/query/where/value"),
    ({"where": _leaf("created", "=", value="0001-01-01")}, "/query/where/value"),
    ({"where": _leaf("created", "=", value="2026-02-31T10:00:00.000Z")}, "/query/where/value"),
    ({"where": _leaf("created", "=", value="soon")}, "/query/where/value"),
    ({"where": _leaf("created", "=", value=7)}, "/query/where/value"),
    ({"where": _leaf("created", "=", value={"duration": "7x"})}, "/query/where/value/duration"),
    ({"where": _leaf("created", "=", value={"duration": 7})}, "/query/where/value/duration"),
    ({"where": _leaf("created", "=", value={"duration": "-999999d"})}, "/query/where/value/duration"),
    ({"where": _leaf("created", "=", value={"days": 7})}, "/query/where/value"),
    ({"where": _leaf("created", "=", value={"fn": "currentUser"})}, "/query/where/value/fn"),
    ({"where": _leaf("created", "=", value={"fn": "startOfDay", "args": ["-1d"]})}, "/query/where/value/args/0"),
    (
        {"where": _leaf("created", "=", value={"fn": "startOfDay", "args": [{"duration": "x"}]})},
        "/query/where/value/args/0/duration",
    ),
    (
        {"where": _leaf("created", "=", value={"fn": "startOfDay", "args": [{"duration": "1d"}, {"duration": "1d"}]})},
        "/query/where/value/args",
    ),
    ({"order": []}, "/query/order"),
    ({"order": "created"}, "/query/order"),
    ({"order": [{"field": "created", "dir": "asc"}] * 4}, "/query/order"),
    ({"order": [{"field": "created"}]}, "/query/order/0"),
    ({"order": ["created"]}, "/query/order/0"),
    ({"order": [{"field": "status", "dir": "asc"}]}, "/query/order/0/field"),
    ({"order": [{"field": "nope", "dir": "asc"}]}, "/query/order/0/field"),
    ({"order": [{"field": 1, "dir": "asc"}]}, "/query/order/0/field"),
    ({"order": [{"field": "created", "dir": "asc"}, {"field": "created", "dir": "desc"}]}, "/query/order/1/field"),
    ({"order": [{"field": "created", "dir": "up"}]}, "/query/order/0/dir"),
]


@pytest.mark.parametrize(
    ("tree", "pointer"), BAD_TREES, ids=[pointer + f"#{index}" for index, (_t, pointer) in enumerate(BAD_TREES)]
)
def test_a_tree_out_of_form_is_refused_with_its_pointer(tree: Any, pointer: str) -> None:
    text = tree if isinstance(tree, str) else json.dumps(tree)
    with pytest.raises(HubError) as refused:
        query.parse(text)
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": [pointer]})


def test_the_route_answers_a_refusal_of_the_tree_and_of_the_zone(desk: Desk) -> None:
    _refused(_list(desk, {"where": _leaf("status", "=", value="done")}, free=True), "/query/where/value")
    _refused(_list(desk, "{", free=True), "/query")
    for zone in ("Mars/Olympus", "../etc/passwd", "Europe", "x" * 40, "Europe/Zurich/"):
        _refused(_list(desk, tz=zone, free=True), "/tz")
    counts = f"/v1/orgs/{desk.org}/tasks/counts"
    _refused(_get(desk.scene.writer, counts, query="[]", free=True), "/query")
    _refused(_get(desk.scene.writer, counts, tz="Nope/Zone", free=True), "/tz")
    _refused(_get(desk.scene.writer, "/v1/me/tasks/counts", query="[]", free=True), "/query")


def test_a_tree_in_form_parses_to_its_parts() -> None:
    tree = {
        "where": {
            "and": [
                {"not": _leaf("assignee", "in", values=[A_USER, {"fn": "currentUser"}])},
                {
                    "or": [
                        _leaf("created", ">=", value={"fn": "startOfDay", "args": [{"duration": "-1d"}]}),
                        _leaf("closed", "empty"),
                    ]
                },
                _leaf("task", "not_in", list={"fn": "linkedTasks", "args": [{"number": 3}, "blocks"]}),
                _leaf("created", "<", value="2026-11-21T12:00:00.123Z"),
                _leaf("updated", ">", value={"duration": "-2h"}),
                _leaf("number", "<=", value=-5),
            ]
        },
        "order": [{"field": "priority", "dir": "desc"}, {"field": "closed", "dir": "asc"}],
    }
    parsed = query.parse(json.dumps(tree))
    assert parsed.order == (("priority", True), ("closed", False))
    assert parsed.reads_reader is True
    assert isinstance(parsed.where, query.Group)
    assert len(parsed.where.children) == 6
    plain = query.parse(json.dumps({"where": _leaf("task", "in", list={"fn": "linkedTasks", "args": [A_USER]})}))
    assert plain.reads_reader is False  # a rule may use a function of stored state (ADR-906 section 8)
    assert query.parse("{}") == query.Query()
    assert query.parse("{}" + " " * (query.MAX_TEXT - 2)) == query.Query()  # exactly the bound
    assert query.Query().reads_reader is False
    assert query.condition(None, Reader(UUID(A_USER), NOW)) == ([], [])
    assert query.condition(query.Query(), Reader(UUID(A_USER), NOW)) == ([], [])
    assert Reader(UUID(A_USER), NOW).readable() == []


# --- the registry ---


def _value(_reader: Reader, _args: tuple[Any, ...]) -> Any:
    return None


def _members(_reader: Reader, _args: tuple[Any, ...]) -> tuple[str, list[Any]]:
    return "SELECT NULL::uuid", []


def _match(_code: str) -> tuple[str, list[Any]]:
    return "TRUE", []


BAD_FIELDS: list[tuple[Any, str]] = [
    ({"Bad Name": QueryField(ID, "t.id")}, "must map field names to QueryField entries"),
    ({"x": "t.id"}, "must map field names to QueryField entries"),
    ({7: QueryField(ID, "t.id")}, "must map field names to QueryField entries"),
    ({"x": QueryField("text", "t.id")}, "needs a kind and either sql or match"),
    ({"x": QueryField(ID)}, "needs a kind and either sql or match"),
    ({"x": QueryField(CODE, "t.x", codes=("a",), match=_match)}, "needs a kind and either sql or match"),
    ({"x": QueryField(CODE, "t.x")}, "needs codes exactly as a code field"),
    ({"x": QueryField(ID, "t.x", codes=("a",))}, "needs codes exactly as a code field"),
    ({"x": QueryField(CODE, "t.x", codes=("a b",))}, "needs codes exactly as a code field"),
    ({"x": QueryField(NUMBER, "t.x", ranked=True)}, "is ranked or matched but no code field"),
    ({"x": QueryField(ID, match=_match)}, "is ranked or matched but no code field"),
    ({"x": QueryField(ID, "t.x", order=True)}, "cannot order the list"),
    ({"x": QueryField(CODE, "t.x", codes=("a",), order=True)}, "cannot order the list"),
    ({"x": QueryField(CODE, codes=("a",), match=_match, order=True)}, "cannot order the list"),
    ({"x": QueryField(TIME, "t.x", group=True)}, "cannot group a count"),
    ({"x": QueryField(CODE, codes=("a",), match=_match, group=True)}, "cannot group a count"),
    ({"x": QueryField(ID, "t.x", aliases=("Bad",))}, "has an alias out of form"),
    ({"x": QueryField(ID, "t.x", aliases=("y",)), "y": QueryField(ID, "t.y")}, "is defined twice"),
    ({"x": QueryField(ID, "t.x", aliases=("z",)), "y": QueryField(ID, "t.y", aliases=("z",))}, "is defined twice"),
]
BAD_FUNCTIONS: list[tuple[Any, str]] = [
    ({"Bad": QueryFunction(USER, value=_value)}, "must map function names to QueryFunction entries"),
    ({"x": _value}, "must map function names to QueryFunction entries"),
    ({"x": QueryFunction("text", value=_value)}, "needs a result and either value or members"),
    ({"x": QueryFunction(USER)}, "needs a result and either value or members"),
    ({"x": QueryFunction(USER, value=_value, members=_members)}, "needs a result and either value or members"),
    ({"x": QueryFunction(USER, args=("text",), value=_value)}, "has arguments out of form"),
    ({"x": QueryFunction(USER, args=(TASK,), optional=2, value=_value)}, "has arguments out of form"),
    ({"x": QueryFunction(USER, args=(DURATION,) * 5, value=_value)}, "has arguments out of form"),
    ({"x": QueryFunction(USER, args=(CODE,), value=_value)}, "needs codes exactly with a code argument"),
    ({"x": QueryFunction(USER, codes=("a",), value=_value)}, "needs codes exactly with a code argument"),
    ({"myFn": QueryFunction(USER, value=_value), "myfn": QueryFunction(USER, value=_value)}, "is defined twice"),
]


@pytest.mark.parametrize(("found", "message"), BAD_FIELDS, ids=range(len(BAD_FIELDS)))
def test_a_field_out_of_form_stops_the_registry(found: Any, message: str) -> None:
    with pytest.raises(RegistryError, match=message):
        query.configure(found, {})


@pytest.mark.parametrize(("found", "message"), BAD_FUNCTIONS, ids=range(len(BAD_FUNCTIONS)))
def test_a_function_out_of_form_stops_the_registry(found: Any, message: str) -> None:
    with pytest.raises(RegistryError, match=message):
        query.configure({}, found)


def test_the_registry_is_discovered_and_described() -> None:
    query._state.clear()
    assert "status" in query.registered()
    assert "linkedTasks" in query.functions()
    assert query.registered() is query.registered()
    stated = query.described()
    by_name = {entry["name"]: entry for entry in stated["fields"]}
    assert by_name["priority"]["operators"] == ["=", "!=", "<", "<=", ">", ">=", "in", "not_in", "empty", "not_empty"]
    assert by_name["created"]["operators"] == ["=", "!=", "<", "<=", ">", ">=", "empty", "not_empty"]
    assert by_name["topic"]["operators"] == ["=", "!=", "in", "not_in", "empty", "not_empty"]
    assert (by_name["topic"]["aliases"], by_name["situation"]["row"]) == (["project"], "attention.situation")
    functions = {entry["name"]: entry for entry in stated["functions"]}
    assert functions["linkedTasks"] == {
        "name": "linkedTasks",
        "list": True,
        "result": "task",
        "args": ["task", "code"],
        "optional": 1,
        "codes": ["relates", "blocks", "duplicates"],
        "reader": False,
    }
    assert functions["currentUser"]["reader"] is True
    assert functions["startOfWeek"]["args"] == ["duration"]


def test_a_registered_field_and_function_of_another_area_are_taken(desk: Desk) -> None:
    """The extension point: a package registers the field of its column and a list function over its own rows."""
    first, second = _capture(desk), _capture(desk)

    def numbered(_reader: Reader, args: tuple[Any, ...]) -> tuple[str, list[Any]]:
        return "SELECT x.number FROM hub.task x WHERE x.id = %s", [args[0].id]

    fields = {**query.registered(), "seq": QueryField(NUMBER, "t.number", row="number")}
    query.configure(fields, {**query.functions(), "numberOf": QueryFunction(NUMBER, args=(TASK,), members=numbered)})
    tree = {"where": _leaf("seq", "in", list={"fn": "numberOf", "args": [second]})}
    assert _ids(_list(desk, tree)) == [second]
    assert _ids(_list(desk, {"where": _leaf("seq", "not_in", list={"fn": "numberOf", "args": [second]})})) == [first]


# --- conditions the vectors do not reach ---


def test_clauses_over_codes_people_and_numbers(desk: Desk) -> None:
    first, second, third = _capture(desk), _capture(desk), _capture(desk)
    writer, reader = desk.scene.writer, desk.scene.reader
    _set(desk, first, assignee_id=writer.id, urgency="low")
    _set(desk, second, assignee_id=reader.id, urgency="urgent")
    every = [third, second, first]
    assert _ids(_list(desk, {"where": _leaf("assignee", "not_in", values=[writer.id, {"fn": "currentUser"}])})) == [
        second
    ]
    assert _ids(_list(desk, {"where": _leaf("assignee", "!=", value=reader.id)})) == [first]
    assert _ids(_list(desk, {"where": _leaf("assignee", "=", value={"fn": "currentUser"})}, actor=reader)) == [second]
    # a code the field has, one side of it, and no code at all
    assert _ids(_list(desk, {"where": _leaf("priority", "<=", value="low")})) == [first]
    assert _ids(_list(desk, {"where": _leaf("priority", ">", value="urgent")})) == []
    codes = ["working", "waiting", "no_agent"]
    assert _ids(_list(desk, {"where": _leaf("overview", "not_in", values=codes)})) == []
    assert _ids(_list(desk, {"where": _leaf("overview", "in", values=codes)})) == every
    assert _ids(_list(desk, {"where": _leaf("overview", "empty")})) == []
    assert _ids(_list(desk, {"where": {"not": _leaf("overview", "not_empty")}})) == []
    # the simple filters and the query are one filter together
    assert _ids(_list(desk, {"where": _leaf("number", ">=", value=2)}, urgency="urgent")) == [second]
    assert _ids(_list(desk, {"where": _leaf("number", ">=", value=2)}, state="idle", limit="1")) == [third]
    assert _ids(_list(desk, {"where": _leaf("number", ">=", value=2)}, state="closed")) == []
    assert _ids(_list(desk, {})) == every


def test_a_request_with_a_query_gets_no_default_of_the_hub(desk: Desk) -> None:
    """The same tree selects the same tasks for every caller who reads the workgroup: the hub has no default filter
    today (the open decision D-906-12 of ADR-906 is whether a later one applies to a query)."""
    mine, other = _capture(desk), _capture(desk)
    _set(desk, mine, assignee_id=desk.scene.writer.id)
    _set(desk, other, assignee_id=desk.scene.reader.id)
    tree = {"where": _leaf("status", "=", value="todo")}
    for actor in (desk.scene.writer, desk.scene.reader, desk.scene.admin):
        assert _ids(_list(desk, tree, actor=actor)) == [other, mine]


def test_linked_tasks_tell_nothing_of_a_task_the_caller_cannot_read(desk: Desk) -> None:
    """Invariant 2 of ADR-906 section 12: a function that names a task the caller cannot read answers like one that
    names none - by its ID and by its number alike."""
    scene = desk.scene
    admin, writer = scene.admin, scene.writer
    shown = _capture(desk, admin)
    draft = scene.draft
    hidden_wg = new_id()
    draft.add("wg_create", admin, wg=hidden_wg, epoch=1)
    assert draft.post(admin, draft.wraps(admin, "wg", hidden_wg, 1, [admin])).status_code == 200
    hidden = _capture(desk, admin, hidden_wg)
    body = {"link_id": new_id(), "to_task_id": hidden, "kind": "blocks"}
    assert admin.browser.post(f"/v1/tasks/{shown}/links", json=body).status_code == 200
    number = desk.rows("SELECT number FROM hub.task WHERE id = %s", hidden)[0][0]
    for ref in (hidden, {"number": number}):
        tree = {"where": _leaf("task", "in", list={"fn": "linkedTasks", "args": [ref]})}
        assert _ids(_list(desk, tree, actor=admin)) == [shown]
        assert _ids(_list(desk, tree, actor=writer)) == []
        counted = _get(writer, f"/v1/orgs/{desk.org}/tasks/counts", query=json.dumps(tree))
        assert counted.json()["total"] == 0
        assert _get(admin, f"/v1/orgs/{desk.org}/tasks/counts", query=json.dumps(tree)).json()["total"] == 1
        assert _get(admin, "/v1/me/tasks/counts", query=json.dumps(tree)).json()["total"] == 1
        assert _get(writer, "/v1/me/tasks/counts", query=json.dumps(tree)).json()["total"] == 0
    # the number of a handle is that of the row's organization: another organization's task of that number is none
    elsewhere = Desk(Scene.build(scene.world))
    foreign = _capture(elsewhere)
    assert desk.rows("SELECT number FROM hub.task WHERE id = %s", foreign)[0][0] == 1
    tree = {"where": _leaf("task", "in", list={"fn": "linkedTasks", "args": [foreign, "blocks"]})}
    assert _ids(_list(desk, tree, actor=admin)) == []


# --- the order and its cursor ---


def test_an_order_of_the_tree_replaces_the_order_of_the_request(desk: Desk) -> None:
    first, second, third = _capture(desk), _capture(desk), _capture(desk)
    _set(desk, second, urgency="urgent")
    tree = {"order": [{"field": "priority", "dir": "desc"}, {"field": "number", "dir": "asc"}]}
    assert _ids(_list(desk, tree)) == [second, first, third]
    _refused(_list(desk, tree, order="created", free=True), "/order")
    _refused(_list(desk, {"where": _leaf("status", "empty")}, order="nope", free=True), "/order")
    assert _ids(_list(desk, {"where": _leaf("number", "<", value=3)}, order="urgency")) == [second, first]
    page = _list(desk, tree, limit="1").json()
    assert [row["task_id"] for row in page["tasks"]] == [second]
    assert len(page["next_before"]) <= 256  # the cursor form of the API (`q_before`)
    assert _ids(_list(desk, tree, limit="1", before=page["next_before"])) == [first]
    # a counter has no order
    for path in (f"/v1/orgs/{desk.org}/tasks/counts", "/v1/me/tasks/counts"):
        _refused(_get(desk.scene.writer, path, query=json.dumps(tree), free=True), "/query/order")


def test_a_cursor_belongs_to_its_order(desk: Desk) -> None:
    for _index in range(3):
        _capture(desk)
    by_number = {"order": [{"field": "number", "dir": "asc"}]}
    by_closed = {"order": [{"field": "closed", "dir": "asc"}]}
    cursor = _list(desk, by_number, limit="1").json()["next_before"]
    closed_cursor = _list(desk, by_closed, limit="1").json()["next_before"]
    plain = _list(desk, limit="1").json()["next_before"]
    # the same field in the other direction: the same key forms, another order
    descending = _list(desk, {"order": [{"field": "number", "dir": "desc"}]}, limit="1").json()["next_before"]
    for before in (closed_cursor, descending, plain, "nope", "e30", cursor + "A"):
        _refused(_list(desk, by_number, limit="1", before=before, free=True), "/before")
    _refused(_list(desk, by_closed, limit="1", before=cursor, free=True), "/before")
    order = (("closed", False), ("number", True))
    forms = ["flag", "time", "number"]
    task = UUID(new_id())
    good = query._encode_cursor(order, [True, None, 3], task)
    assert query._decode_cursor(good, order, forms) == ([True, None, 3], task)
    timed = query._encode_cursor(order, [False, NOW, 3], task)
    assert query._decode_cursor(timed, order, forms) == ([False, NOW, 3], task)
    mark = json.loads(b64u_decode(good))["o"]
    for values in ([1, None, 3], [True, "x", 3], [True, None, 2.5], [True, None], "x"):
        forged = b64u_encode(json.dumps({"id": str(task), "k": values, "o": mark}).encode())
        with pytest.raises(HubError) as refused:
            query._decode_cursor(forged, order, forms)
        assert refused.value.detail == {"pointers": ["/before"]}
    spaced = b64u_encode(json.dumps({"id": str(task), "k": [True, None, 3], "o": mark}, indent=1).encode())
    with pytest.raises(HubError):  # not the hub's own encoding of these values
        query._decode_cursor(spaced, order, forms)
    with pytest.raises(HubError):
        query._decode_cursor(good, order[:1], forms[:2])


# --- the count of a result per value of a hub field ---


def test_the_counters_take_the_query_and_count_per_value(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    writer, reader = desk.scene.writer, desk.scene.reader
    tasks = [_capture(desk) for _index in range(5)]
    _set(desk, tasks[0], assignee_id=writer.id, urgency="high")
    _set(desk, tasks[1], assignee_id=writer.id)
    _set(desk, tasks[2], assignee_id=reader.id, urgency="high")
    _set(desk, tasks[3], status="completed")
    org = f"/v1/orgs/{desk.org}/tasks/counts"
    tree = json.dumps({"where": _leaf("status", "!=", value="completed")})
    plain = _get(writer, org).json()
    assert (plain["total"], "groups" in plain) == (5, False)
    counted = _get(writer, org, query=tree, group="assignee").json()
    assert counted["total"] == 4
    assert counted["by_status"] == {"todo": 4, "inProgress": 0, "completed": 0}
    assert counted["by_urgency"] == {"low": 0, "normal": 2, "high": 2, "urgent": 0}
    assert counted["groups"] == {
        "field": "assignee",
        "values": [{"value": writer.id, "count": 2}, {"value": reader.id, "count": 1}, {"value": None, "count": 1}],
        "complete": True,
    }
    # the groups add up to the total, whatever simple filter narrows it
    narrowed = _get(writer, org, query=tree, group="priority", urgency="high", assignee=writer.id, state="idle").json()
    assert (narrowed["total"], narrowed["groups"]["values"]) == (1, [{"value": "high", "count": 1}])
    by_status = _get(writer, org, group="status", wg=desk.wg, situation="todo").json()
    assert by_status["groups"]["values"] == [{"value": "todo", "count": 3}]  # one waits for its person instead
    assert by_status["total"] == 3
    across = _get(reader, "/v1/me/tasks/counts", query=tree, group="workgroup", tz="Europe/Zurich").json()
    assert across["groups"] == {"field": "workgroup", "values": [{"value": desk.wg, "count": 4}], "complete": True}
    chosen = _get(reader, "/v1/me/tasks/counts", query=tree, group="state", wg=desk.wg).json()
    assert chosen["groups"]["values"] == [{"value": "idle", "count": 4}]
    for name in ("created", "situation", "nope", "Status"):
        _refused(_get(writer, org, group=name, free=True), "/group")
    # the bound: no more values than the hub answers, and the answer says that there are more
    monkeypatch.setattr(query, "GROUPS_MAX", 2)
    cut = _get(writer, org, query=tree, group="assignee").json()["groups"]
    assert (cut["complete"], [item["count"] for item in cut["values"]]) == (False, [2, 1])


# --- the bounds of the statements ---


class _Counted:
    """A connection that notes how many rows each statement gave back."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.fetched: list[int] = []

    def execute(self, statement: str, params: Any = None) -> Any:
        found = self.connection.execute(statement, params).fetchall()
        self.fetched.append(len(found))
        return _Rows(found)


class _Rows:
    def __init__(self, found: list[Any]) -> None:
        self.found = found

    def fetchall(self) -> list[Any]:
        return self.found


def test_the_database_gives_back_no_more_groups_than_the_bound(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bound of the grouped values is the statement's own: with more values than the bound, the database gives
    back one more than the bound (to say that there are more) and no further row."""
    scene = desk.scene
    for person in (scene.writer.id, scene.reader.id, scene.admin.id, None, scene.writer.id):
        _set(desk, _capture(desk), assignee_id=person)
    seen: list[int] = []
    counted = read._counted

    def spy(*args: Any) -> Any:
        found = counted(*args)
        seen.append(len(found[1]))
        return found

    monkeypatch.setattr(read, "_counted", spy)
    path = f"/v1/orgs/{desk.org}/tasks/counts"
    assert len(_get(scene.writer, path, group="assignee").json()["groups"]["values"]) == 4
    monkeypatch.setattr(query, "GROUPS_MAX", 2)
    cut = _get(scene.writer, path, group="assignee").json()["groups"]
    assert (len(cut["values"]), cut["complete"]) == (2, False)
    monkeypatch.setattr(query, "GROUPS_MAX", 3)
    assert _get(scene.writer, path, group="assignee").json()["groups"]["complete"] is False
    monkeypatch.setattr(query, "GROUPS_MAX", 4)
    assert _get(scene.writer, path, group="assignee").json()["groups"]["complete"] is True
    assert seen == [4, 3, 4, 4]  # every value; the bound and one; the bound and one; every value


def test_the_database_gives_back_no_more_rows_than_a_page_and_one(desk: Desk) -> None:
    """The bound of an ordered page is the statement's own: one row more than the page, to name the next one."""
    for _index in range(6):
        _capture(desk)
    order = (("number", False),)
    with desk.hub.pool.connection() as connection:
        spied = _Counted(connection)
        page = query.ordered_page(cast(Any, spied), ["t.wg_id = %s"], [UUID(desk.wg)], order, before=None, limit=2)
        assert (len(page["tasks"]), spied.fetched[0]) == (2, 3)
        last = _Counted(connection)
        rest = query.ordered_page(
            cast(Any, last), ["t.wg_id = %s"], [UUID(desk.wg)], order, before=page["next_before"], limit=4
        )
        assert (len(rest["tasks"]), rest["next_before"], last.fetched[0]) == (4, None, 4)


# --- the time zone of a request ---


def test_an_instant_is_its_millisecond(desk: Desk) -> None:
    """The table holds microseconds, the API milliseconds: now - like every instant - is its millisecond, so a task
    stored inside the millisecond of now is "at" now for the hub as for a client that reads the row."""
    task = _capture(desk)
    now = desk.hub.clock()
    assert now.microsecond % 1000 == 0
    desk.execute("UPDATE hub.task SET created_at = %s WHERE id = %s", now + timedelta(microseconds=100), task)
    desk.hub.clock.advance(0.000456)
    assert desk.hub.clock().microsecond % 1000 == 456

    def found(op: str, value: Any) -> list[str]:
        return _ids(_list(desk, {"where": _leaf("created", op, value=value)}))

    for value in ({"fn": "now"}, {"duration": "0m"}, {"duration": "+0h"}):
        assert [found(op, value) for op in ("=", "<=", ">=")] == [[task]] * 3, value
        assert [found(op, value) for op in ("!=", "<", ">")] == [[]] * 3, value


def test_the_days_of_a_query_are_the_days_of_the_requests_zone(desk: Desk) -> None:
    task = _capture(desk)
    desk.execute("UPDATE hub.task SET created_at = %s WHERE id = %s", datetime(2026, 11, 20, 23, 30, tzinfo=UTC), task)
    on_the_21st = {"where": _leaf("created", "=", value="2026-11-21")}
    assert _ids(_list(desk, on_the_21st)) == []
    assert _ids(_list(desk, on_the_21st, tz="UTC")) == []
    assert _ids(_list(desk, on_the_21st, tz="Europe/Zurich")) == [task]
    assert _ids(_list(desk, tz="Europe/Zurich")) == [task]  # the zone alone filters nothing
    today = {"where": _leaf("created", ">=", value={"fn": "startOfDay"})}
    assert _ids(_list(desk, today, tz="Europe/Zurich")) == [task]
    assert _ids(_list(desk, today, tz="America/New_York")) == []
    counts = f"/v1/orgs/{desk.org}/tasks/counts"
    assert _get(desk.scene.writer, counts, query=json.dumps(today), tz="Europe/Zurich").json()["total"] == 1
    assert _get(desk.scene.writer, counts, query=json.dumps(today)).json()["total"] == 0


def test_a_zone_name_out_of_form_never_reaches_the_zone_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """The form of the name is checked before the zone database is asked: no path, no empty part, no long text."""
    asked: list[str] = []

    def recorded(name: str) -> Any:
        asked.append(name)
        return UTC

    monkeypatch.setattr(days, "ZoneInfo", recorded)
    for name in ("", "../etc/passwd", "/etc/localtime", "Europe//Zurich", "Europe/Zurich/", "x" * 33, "a/b/c/d/e"):
        with pytest.raises(HubError) as refused:
            days.zone_of(name)
        assert refused.value.detail == {"pointers": ["/tz"]}
    assert asked == []
    assert days.zone_of("Europe/Zurich") is UTC
    assert asked == ["Europe/Zurich"]


def test_the_zone_and_the_day_of_a_text() -> None:
    assert days.zone_of(None) is UTC
    assert str(days.zone_of("Europe/Zurich")) == "Europe/Zurich"
    for name in ("", "Mars/Olympus", "Europe", "/etc/localtime", "a/b/c/d/e", "Europe/Zürich"):
        with pytest.raises(HubError) as refused:
            days.zone_of(name, "/zone")
        assert refused.value.detail == {"pointers": ["/zone"]}
    assert str(days.parse_day("2026-11-21")) == "2026-11-21"
    for text in ("2026-02-30", "1899-12-31", "3000-01-01", "21.11.2026", "2026-11-21 "):
        assert days.parse_day(text) is None
    assert days.parse_duration("-7d") == (-7, "d")
    assert days.parse_duration("+2w") == (2, "w")
    assert days.parse_duration("99999m") == (99999, "m")
    for text in ("7", "d", "100000d", "1.5d", "7 d", "-7D"):
        assert days.parse_duration(text) is None


# --- the sealed kind of a saved filter ---


def test_every_member_writes_a_saved_filter(desk: Desk) -> None:
    scene = desk.scene
    assert KIND_FEATURES == {"filter.profile": WORK_MANAGEMENT}
    ref = new_id()
    for author in (scene.writer, scene.reader, scene.admin):
        response = scene.post(author, scene.org_event(author, "filter.profile", ref=ref))
        assert response.status_code == 200, response.text
    found = scene.reader.browser.get(f"/v1/scopes/{desk.org}/events?kinds=filter.profile")
    assert [item["event"]["header"]["ref"] for item in found.json()["events"]] == [ref, ref, ref]
    by_stranger = scene.post(scene.stranger, scene.org_event(scene.stranger, "filter.profile", ref=new_id()))
    assert by_stranger.status_code != 200
    without_ref = scene.post(scene.writer, scene.org_event(scene.writer, "filter.profile"))
    assert (without_ref.status_code, without_ref.json()["error"]) == (400, "header_invalid")
    # nothing of it is ever deleted: a removed filter is a newer version of it (KONZEPT E-66)
    assert desk.rows("SELECT count(*) FROM hub.event WHERE kind = 'filter.profile'")[0][0] == 3


def test_the_switches_name_the_kinds_they_gate() -> None:
    assert Switches("local", frozenset({WORK_MANAGEMENT})).off_kinds() == frozenset()
    assert SWITCHED_OFF.off_kinds() == frozenset({"filter.profile"})
    event_store.configure(frozenset({"filter.profile"}))
    assert event_store.switched_off() == frozenset({"filter.profile"})
    event_store.configure()
    assert event_store.switched_off() == frozenset()


# --- switched off ---


@switched_off
def test_switched_off_the_parameters_are_refused_like_unknown_ones(desk: Desk) -> None:
    """Off: `query`, `tz` and `group` are no parameters of the three routes. Each is refused before the route runs,
    byte for byte like a name the route never had - the same status and body, no audit row, and a second parameter
    out of form changes nothing - and the routes answer as before (ADR-906 section 12, invariant 11)."""
    task = _capture(desk)
    writer = desk.scene.writer
    tree = json.dumps({"where": _leaf("status", "=", value="todo")})
    values = {"query": (tree, "not a tree"), "tz": ("Europe/Zurich", "Nope"), "group": ("status", "nope")}
    routes = (
        (f"/v1/workgroups/{desk.wg}/tasks", ("query", "tz")),
        (f"/v1/orgs/{desk.org}/tasks/counts", ("query", "tz", "group")),
        ("/v1/me/tasks/counts", ("query", "tz", "group")),
    )

    def audited() -> int:
        return int(desk.rows("SELECT count(*) FROM hub.audit")[0][0])

    checked = 0
    for path, names in routes:
        for name in names:
            for value in values[name]:
                for more in ({}, {"state": "bogus"}, {"status": "bogus", "limit": "0"}):
                    before = audited()
                    unknown = _get(writer, path, free=True, nope=value, **more)
                    between = audited()
                    response = _get(writer, path, free=True, **{name: value}, **more)
                    assert (response.status_code, response.content) == (unknown.status_code, unknown.content)
                    assert (response.status_code, response.json()) == (400, {"error": "request_invalid"})
                    assert (between - before, audited() - between) == (0, 0), (path, name, more)
                    checked += 1
    assert checked == 48
    # `group` is no parameter of the list with the switch on either
    _refused(_get(writer, routes[0][0], group="status", free=True))
    listed = _get(writer, routes[0][0], status="todo", order="urgency").json()
    assert ([row["task_id"] for row in listed["tasks"]], set(listed)) == ([task], {"tasks", "next_before"})
    counted = _get(writer, routes[1][0], status="todo").json()
    assert set(counted) == {"by_status", "by_urgency", "by_overview", "by_situation", "total"}
    assert (counted["total"], _get(writer, routes[2][0]).json()["total"]) == (1, 1)


@switched_off
def test_switched_off_the_kind_of_a_saved_filter_is_no_kind_of_the_hub(desk: Desk) -> None:
    """Off: a `filter.profile` is refused like a kind the matrix does not have, a read cannot name it, and a filter
    stored while the feature was on stays stored (ADR-906 section 12, invariant 10)."""
    scene = desk.scene
    assert event_store.switched_off() == frozenset({"filter.profile"})
    event_store.configure()  # a filter saved while the feature was on
    kept = scene.org_event(scene.writer, "filter.profile", ref=new_id())
    assert scene.post(scene.writer, kept).status_code == 200
    event_store.configure(SWITCHED_OFF.off_kinds())
    refused = scene.post(scene.writer, scene.org_event(scene.writer, "filter.profile", ref=new_id()))
    assert (refused.status_code, refused.json()) == (400, {"error": "kind_not_allowed"})
    # the replay of the stored one writes nothing either
    again = scene.post(scene.writer, kept)
    assert (again.status_code, again.json()) == (400, {"error": "kind_not_allowed"})
    named = scene.writer.browser.get(f"/v1/scopes/{desk.org}/events?kinds=filter.profile")
    unknown = scene.writer.browser.get(f"/v1/scopes/{desk.org}/events?kinds=nope.kind")
    assert (
        (named.status_code, named.json())
        == (unknown.status_code, unknown.json())
        == (400, {"error": "request_invalid"})
    )
    assert desk.rows("SELECT count(*) FROM hub.event WHERE kind = 'filter.profile'")[0][0] == 1
    # the other kinds of the organization are written and read as before
    view = scene.post(scene.writer, scene.org_event(scene.writer, "view.profile", ref=new_id()))
    assert view.status_code == 200, view.text
    assert scene.writer.browser.get(f"/v1/scopes/{desk.org}/events?kinds=view.profile").status_code == 200
