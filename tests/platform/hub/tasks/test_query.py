"""U-HUB-tasks (ADR-906 section 6; work package WM-10): the hub part of a query on the task list and the counters -
the tree and every refusal with its pointer, the registry of fields and functions, the order with its cursor, the
grouped count, the time zone of a request, the list function `linkedTasks` and what it shows of a task the caller
cannot read, the sealed kind `filter.profile` - and all of it switched off: the parameters are refused like unknown
ones, the kind like a kind the hub does not have, and the routes answer as before.

That the hub selects the same rows as a client is `test_query_vectors.py`.
"""

from __future__ import annotations

import inspect
import itertools
import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from random import Random
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.attention.derive import SITUATIONS
from agent_hub.attention.read import readable_workgroups
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.errors import HubError
from agent_hub.events import store as event_store
from agent_hub.features import KIND_FEATURES, WORK_MANAGEMENT, Switches
from agent_hub.registry import RegistryError
from agent_hub.tasks import days, query, query_fields, read, routes
from agent_hub.tasks.query import CODE, DURATION, ID, NUMBER, TASK, TIME, USER, QueryField, QueryFunction, Reader
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.hub.conftest import SWITCHED_OFF, start_hub, switched_off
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


FUZZ_ATOMS: tuple[Any, ...] = (
    None, True, False, 0, -5, 1.5, 10**30, "", "todo", "status", "created", "task", "=", "in", "empty", A_USER,
    "2026-11-21", "2026-11-21T12:00:00.123Z", "-7d", "\x00", "\U0001f600", [], {}, {"fn": "now"}, {"fn": "linkedTasks"},
    "\ud800", "9999-12-31T23:59:59.999Z", "2026-02-31T00:00:00.000Z", "9999-12-31", "0001-01-01", 2**53, -(2**63),
    {"duration": "-99999w"}, {"duration": "99999w"}, {"fn": "endOfWeek", "args": [{"duration": "99999w"}]},
    {"fn": "currentUser", "args": []}, {"duration": "-1d"}, {"number": 3}, {"number": "x"}, {"fn": 5, "args": 7},
)  # fmt: skip
FUZZ_KEYS = ("where", "order", "and", "or", "not", "field", "op", "value", "values", "list", "fn", "args", "dir", "x")
FUZZ_SEEDS: tuple[Any, ...] = (
    {
        "where": {
            "and": [
                {"not": _leaf("assignee", "in", values=[A_USER, {"fn": "currentUser"}])},
                {"or": [_leaf("created", ">=", value={"fn": "startOfDay", "args": [{"duration": "-1d"}]})]},
                _leaf("task", "not_in", list={"fn": "linkedTasks", "args": [{"number": 3}, "blocks"]}),
                _leaf("number", "<=", value=-5),
            ]
        },
        "order": [{"field": "priority", "dir": "desc"}, {"field": "closed", "dir": "asc"}],
    },
    {"where": _leaf("status", "=", value="todo")},
    {"where": _leaf("closed", "empty"), "order": [{"field": "number", "dir": "asc"}]},
)


def _fuzzed(random: Random, depth: int = 0) -> Any:
    """A random JSON value: atoms, and lists and objects of the tree's keys down to a few levels."""
    choice = random.random()
    if depth > 4 or choice < 0.4:
        return random.choice(FUZZ_ATOMS)
    if choice < 0.6:
        return [_fuzzed(random, depth + 1) for _item in range(random.randint(0, 3))]
    return {random.choice(FUZZ_KEYS): _fuzzed(random, depth + 1) for _key in range(random.randint(0, 4))}


def _places(node: Any, path: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    found = [path]
    children = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
    for key, child in children:
        found += _places(child, (*path, key))
    return found


def _replaced(node: Any, path: tuple[Any, ...], value: Any, *, drop: bool) -> Any:
    if not path:
        return value
    copy = dict(node) if isinstance(node, dict) else list(node)
    if len(path) == 1 and drop:
        del copy[path[0]]
    else:
        copy[path[0]] = _replaced(node[path[0]], path[1:], value, drop=drop)
    return copy


def _checked(text: str) -> tuple[query.Query | None, HubError | None]:
    """What the hub's check answers: the query, or its own refusal. Any other exception is not caught here and
    fails the test that asked."""
    try:
        return query.parse(text), None
    except HubError as refused:
        return None, refused


def test_the_hub_answers_a_tree_or_its_own_refusal_whatever_the_json() -> None:
    """A deterministic fuzz of the hub's check of a tree: random JSON values, valid trees with one place replaced or
    removed, and texts that are no JSON. The check only ever returns a query - whose condition is then written
    without a failure - or raises `request_invalid` with one pointer below `/query`; never another exception (the
    route would answer `500`)."""
    random = Random(906)
    reader = Reader(UUID(A_USER), NOW)
    texts: list[str] = []
    for _round in range(2500):
        texts.append(json.dumps(_fuzzed(random)))
    for _round in range(2500):
        seed = random.choice(FUZZ_SEEDS)
        path = random.choice(_places(seed))
        texts.append(json.dumps(_replaced(seed, path, _fuzzed(random), drop=bool(path) and random.random() < 0.3)))
    for _round in range(500):
        text = json.dumps(random.choice(FUZZ_SEEDS))
        cut = random.randint(0, len(text))
        texts.append(text[:cut] + random.choice(("", "}", "]", '"', "\\", "\x00", "NaN", "1e999")))
    parsed = refused = 0
    for text in texts:
        found, refusal = _checked(text)
        if found is None:
            assert refusal is not None
            assert refusal.code == "request_invalid", text
            pointers = cast(dict[str, list[str]], refusal.detail)["pointers"]
            assert len(pointers) == 1, text
            assert pointers[0].startswith("/query"), text
            refused += 1
        else:
            assert isinstance(found, query.Query), text
            clauses, params = query.condition(found, reader)
            assert all(isinstance(clause, str) for clause in clauses), text
            assert isinstance(params, list), text
            parsed += 1
    assert parsed > 200
    assert refused > 3000


def test_a_query_at_the_bound_passes_the_http_stack(desk: Desk) -> None:
    """A `query` of exactly the bound of its text reaches the route through the HTTP stack of the tests - the
    percent-encoded address is longer than the text - and one character more is refused by the route with its
    pointer, not by something in front of it."""
    task = _capture(desk)
    leaves = [_leaf("status", "in", values=["todo"] * query.MAX_VALUES)] * 9
    text = json.dumps({"where": {"or": [*leaves, _leaf("assignee", "not_in", values=[A_USER] * 5)]}})
    assert query.MAX_TEXT - 800 < len(text) < query.MAX_TEXT
    longest = text + " " * (query.MAX_TEXT - len(text))
    response = _list(desk, longest)
    # quotes, brackets and commas are three bytes each in the address: about 14 KB for the 8192 characters
    assert len(str(response.request.url)) > query.MAX_TEXT + 5000
    assert _ids(response) == [task]
    counted = _get(desk.scene.writer, f"/v1/orgs/{desk.org}/tasks/counts", query=longest)
    assert (counted.status_code, counted.json()["total"]) == (200, 1)
    _refused(_list(desk, longest + " ", free=True), "/query")


def test_the_route_answers_a_refusal_of_the_tree_and_of_the_zone(desk: Desk) -> None:
    _refused(_list(desk, {"where": _leaf("status", "=", value="done")}, free=True), "/query/where/value")
    _refused(_list(desk, "{", free=True), "/query")
    for zone in (
        *("Mars/Olympus", "../etc/passwd", "Europe", "x" * 40, "Europe/Zurich/"),
        # in the form of a region's zone, but no zone of the zone database: a name it does not hold, a directory
        *("Europe/Nowhere", "America/Argentina", "Etc/Nowhere", "Pacific/Zurich"),
        # what the zone database holds besides the zones of the regions: the hub's own zone, old names
        *("localtime", "posixrules", "Factory", "posix/Europe/Zurich", "right/UTC", "US/Pacific", "CET", "utc"),
    ):
        _refused(_list(desk, tz=zone, free=True), "/tz")
    for zone in ("UTC", "Europe/Zurich", "Etc/GMT+12", "America/Argentina/Buenos_Aires"):
        assert _list(desk, tz=zone).status_code == 200, zone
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


_SOURCE = ("qq", "SELECT 1 AS x")


BAD_FIELDS: list[tuple[Any, str]] = [
    ({"Bad Name": QueryField(ID, "t.id")}, "must map field names to QueryField entries"),
    ({"x": "t.id"}, "must map field names to QueryField entries"),
    ({7: QueryField(ID, "t.id")}, "must map field names to QueryField entries"),
    ({"x": QueryField("text", "t.id")}, "needs a kind and its expression"),
    ({"x": QueryField(ID, "")}, "needs a kind and its expression"),
    ({"x": QueryField(CODE, "t.x", codes=("a",), derived=("t", "SELECT 1"))}, "has a derived source out of form"),
    ({"x": QueryField(CODE, "t.x")}, "needs codes exactly as a code field"),
    ({"x": QueryField(ID, "t.x", codes=("a",))}, "needs codes exactly as a code field"),
    ({"x": QueryField(CODE, "t.x", codes=("a b",))}, "needs codes exactly as a code field"),
    ({"x": QueryField(NUMBER, "t.x", ranked=True)}, "is ranked but no code field"),
    ({"x": QueryField(ID, "qq.x", derived=("qq", "SELECT %s"))}, "has a derived source out of form"),
    ({"x": QueryField(ID, "t.x", order=True)}, "cannot order the list"),
    ({"x": QueryField(CODE, "t.x", codes=("a",), order=True)}, "cannot order the list"),
    (
        {"x": QueryField(CODE, "qq.x", codes=("a",), ranked=True, derived=_SOURCE, order=True)},
        "cannot order the list",
    ),
    ({"x": QueryField(TIME, "t.x", group=True)}, "cannot group a count"),
    ({"x": QueryField(CODE, "qq.x", codes=("a",), derived=_SOURCE, group=True)}, "cannot group a count"),
    ({"x": QueryField(ID, "t.x", aliases=("Bad",))}, "has an alias out of form"),
    ({"x": QueryField(ID, "t.x", aliases=("y",)), "y": QueryField(ID, "t.y")}, "is defined twice"),
    ({"x": QueryField(ID, "t.x", aliases=("z",)), "y": QueryField(ID, "t.y", aliases=("z",))}, "is defined twice"),
    ({"x": QueryField(ID, "qq.x", derived=("qq",))}, "has a derived source out of form"),  # type: ignore[arg-type]
    ({"x": QueryField(ID, "qq.x", derived=["qq", "SELECT 1"])}, "has a derived source out of form"),  # type: ignore[arg-type]
    ({"x": QueryField(ID, "qq.x", derived=("qq", 1))}, "has a derived source out of form"),  # type: ignore[arg-type]
    ({"x": QueryField(ID, None)}, "needs a kind and its expression"),  # type: ignore[arg-type]
    (
        {"x": QueryField(ID, "qq.x", derived=_SOURCE), "y": QueryField(ID, "qq.y", derived=("qq", "SELECT 2 AS y"))},
        "names two sub-selects",
    ),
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


def test_a_registered_function_takes_a_person(desk: Desk) -> None:
    """The argument kind `user`: a later package registers a list function of a person (what a member watches)
    without a change of the query core. The person is a user ID or `currentUser`, which is resolved for the reader
    before the function is asked and makes the query one of the reader."""
    mine, other = _capture(desk), _capture(desk)
    writer, reader = desk.scene.writer, desk.scene.reader
    _set(desk, mine, assignee_id=writer.id)
    _set(desk, other, assignee_id=reader.id)
    asked: list[Any] = []

    def assigned(_reader: Reader, args: tuple[Any, ...]) -> tuple[str, list[Any]]:
        asked.append(args)
        return "SELECT x.id FROM hub.task x WHERE x.assignee_id = %s", [args[0]]

    def boss(_reader: Reader, args: tuple[Any, ...]) -> Any:
        return args[0]

    calls = {
        **query.functions(),
        "assignedTo": QueryFunction(TASK, args=(USER,), members=assigned),
        "sameAs": QueryFunction(USER, args=(USER,), value=boss),
    }
    query.configure(None, calls)

    def listed(person: Any, actor: Actor = writer) -> list[str]:
        tree = {"where": _leaf("task", "in", list={"fn": "assignedTo", "args": [person]})}
        return _ids(_list(desk, tree, actor=actor))

    assert listed(reader.id) == [other]
    # a function is written `{fn, args}` like every function of a tree - the form the clients send -, `args` may
    # be left out when it is empty
    assert listed({"fn": "currentUser", "args": []}) == [mine]
    assert listed({"fn": "currentUser", "args": []}, reader) == [other]
    assert listed({"fn": "currentUser"}) == [mine]
    assert [type(args[0]) for args in asked] == [UUID, UUID, UUID, UUID]  # the function only ever sees user IDs
    # a function of one value takes a person the same way
    assert _ids(_list(desk, {"where": _leaf("assignee", "=", value={"fn": "sameAs", "args": [reader.id]})})) == [other]
    by_id = query.parse(json.dumps({"where": _leaf("task", "in", list={"fn": "assignedTo", "args": [A_USER]})}))
    by_reader = query.parse(
        json.dumps({"where": _leaf("task", "in", list={"fn": "assignedTo", "args": [{"fn": "currentUser"}]})})
    )
    assert (by_id.reads_reader, by_reader.reads_reader) == (False, True)
    # a person is an ID or a function without arguments that answers a person - nothing nests deeper
    for person, pointer in (
        ("ada", "/args/0"),
        (5, "/args/0"),
        (None, "/args/0"),
        ([A_USER], "/args/0"),
        (A_USER.upper(), "/args/0"),
        ({"fn": "now"}, "/args/0/fn"),
        ({"fn": "nope"}, "/args/0/fn"),
        ({"fn": "currentUser", "args": [A_USER]}, "/args/0/args"),
        ({"fn": "currentUser", "args": None}, "/args/0/args"),
        ({"fn": "currentUser", "args": [], "x": 1}, "/args/0"),
        ({"fn": "sameAs", "args": [A_USER]}, "/args/0/args"),
        ({"fn": "sameAs", "args": []}, "/args/0/args"),
        ({"fn": "sameAs"}, "/args/0/args"),
        ({"duration": "-1d"}, "/args/0"),
    ):
        tree = {"where": _leaf("task", "in", list={"fn": "assignedTo", "args": [person]})}
        with pytest.raises(HubError) as refused:
            query.parse(json.dumps(tree))
        assert refused.value.detail == {"pointers": [f"/query/where/list{pointer}"]}, person
    deep: Any = A_USER
    for _level in range(250):
        deep = {"fn": "sameAs", "args": [deep]}
    with pytest.raises(HubError):
        query.parse(json.dumps({"where": _leaf("assignee", "=", value=deep)}))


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


def test_what_the_caller_reads_is_asked_once_per_request(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """However many functions of a query name a task, the workgroups the caller reads are read once per request -
    and not at all for a query without such a function."""
    first, second = _capture(desk), _capture(desk)
    body = {"link_id": new_id(), "to_task_id": second, "kind": "blocks"}
    assert desk.scene.writer.browser.post(f"/v1/tasks/{first}/links", json=body).status_code == 200
    asked: list[UUID] = []

    def counted(connection: Any, org: UUID, user: UUID) -> list[UUID]:
        asked.append(user)
        return readable_workgroups(connection, org, user)

    monkeypatch.setattr(routes, "readable_workgroups", counted)
    linked = [_leaf("task", "in", list={"fn": "linkedTasks", "args": [ref]}) for ref in (first, second, first)]
    assert _ids(_list(desk, {"where": {"or": linked}})) == [second, first]
    assert len(asked) == 1
    assert _ids(_list(desk, {"where": _leaf("status", "=", value="todo")})) == [second, first]
    assert len(asked) == 1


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


def _cursor_text(value: Any) -> str:
    """A forged cursor in the hub's own writing of JSON (sorted keys, no spaces): only its shape tells it from a
    cursor the hub wrote, never its writing."""
    return b64u_encode(json.dumps(value, separators=(",", ":"), sort_keys=True).encode())


def _cursor_refused(text: str, order: Any, forms: list[str]) -> None:
    with pytest.raises(HubError) as refused:
        query._decode_cursor(text, order, forms)
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/before"]}), text


def test_a_cursor_of_another_shape_is_refused_before_it_is_used(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    """The shape of a decoded cursor is checked before anything of it is used: an object of exactly `id`, `k` and
    `o`, each of its JSON type. A forged cursor of any other shape is `400 request_invalid` at `/before` - never a
    failure of the hub (`503`), and nothing is logged as an error."""
    order = (("closed", False), ("number", True))
    forms = ["flag", "time", "number"]
    task = str(UUID(new_id()))
    good = query._encode_cursor(order, [True, None, 3], UUID(task))
    mark = json.loads(b64u_decode(good))["o"]
    keys = [True, None, 3]
    assert len(good) < query.CURSOR_MAX
    forged: list[Any] = [
        # the ID: a number, a list, an object, null, a boolean, a text that is no ID, an ID out of its canonical form
        *({"id": value, "k": keys, "o": mark} for value in (5, 1.5, [task], {"a": 1}, None, True, "", "nope")),
        {"id": task.upper(), "k": keys, "o": mark},
        {"id": task.replace("-", ""), "k": keys, "o": mark},
        # the top level: a list, a number, a text, null, a boolean
        [task, keys, mark], 5, "cursor", None, True, [], {},
        # missing and extra keys
        {"k": keys, "o": mark}, {"id": task, "o": mark}, {"id": task, "k": keys},
        {"id": task, "k": keys, "o": mark, "x": 1}, {"id": task, "k": keys, "o": mark, "": None},
        # the mark: another type, another order
        *({"id": task, "k": keys, "o": value} for value in (5, None, [mark], {"o": mark}, True, "", "00000000")),
        # the keys: another type, another length, elements of another type than their key
        *({"id": task, "k": value, "o": mark} for value in (None, 5, "x", {"0": True}, True)),
        *({"id": task, "k": value, "o": mark} for value in ([], [True], [True, None], [True, None, 3, 4])),
        *(
            {"id": task, "k": value, "o": mark}
            for value in cast(
                tuple[list[Any], ...],
                (
                [1, None, 3], [None, None, 3], ["true", None, 3], [[True], None, 3],  # the flag
                [True, "x", 3], [True, 1.5, 3], [True, True, 3], [True, [1], 3], [True, {"a": 1}, 3],  # the time
                [True, 10**30, 3], [True, -(10**30), 3],  # a time outside the calendar
                [True, 2**55, 3], [True, None, 2**60],  # an integer the hub's writing of JSON does not hold
                [True, None, "3"], [True, None, 2.5], [True, None, False], [True, None, [3]], [True, None, {}],
                ),
            )
        ),
    ]  # fmt: skip
    for value in forged:
        _cursor_refused(_cursor_text(value), order, forms)
    texts = [
        "", "!", "a b", "nope", "e30", good + "A", good[:-1], "+" + good[1:], good + "=",  # no base64url, no cursor
        b64u_encode(b"\xff\xfe\x00"), b64u_encode(b"\x80abc"),  # no UTF-8
        b64u_encode(b"{not json"), b64u_encode(b""), b64u_encode(b"NaN"), b64u_encode(b"{} {}"),  # no JSON
        b64u_encode(b'{"id": "' + task.encode() + b'", "id": 5, "k": [true, null, 3], "o": "' + mark.encode() + b'"}'),
        _cursor_text({"id": task, "k": keys, "o": mark, "pad": "x" * 4000}),  # huge
        b64u_encode(b"[" * 100_000), b64u_encode(b'{"a":' * 50_000),  # deeply nested
        b64u_encode(b"[" * 150 + b"]" * 150),  # nested within the bound of the text
        "A" * (query.CURSOR_MAX + 1), "A" * 1_000_000,
    ]  # fmt: skip
    for text in texts:
        _cursor_refused(text, order, forms)
    # a text over the bound is refused before it is decoded
    assert len(_cursor_text({"id": task, "k": keys, "o": mark, "pad": "x" * 4000})) > query.CURSOR_MAX
    # the longest cursor the hub writes is within the bound: three keys, each with its flag, at the largest values
    longest = (("closed", False), ("closed", True), ("closed", False))
    late = datetime(2200, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)
    written = query._encode_cursor(longest, [False, late] * 3, UUID(task))
    assert len(written) <= query.CURSOR_MAX
    assert query._decode_cursor(written, longest, ["flag", "time"] * 3) == ([False, late] * 3, UUID(task))
    # through HTTP, on the route that takes the cursor of an order (the counters take none): 400, no error logged
    for _index in range(2):
        _capture(desk)
    by_number = {"order": [{"field": "number", "dir": "asc"}]}
    page = _list(desk, by_number, limit="1")
    assert page.json()["next_before"] is not None
    caplog.set_level(logging.WARNING)
    for value in ({"id": 5, "k": [1], "o": "x"}, {"id": {"a": 1}, "k": [1]}, [1], {"id": [task], "k": [1], "o": mark}):
        _refused(_list(desk, by_number, limit="1", before=_cursor_text(value), free=True), "/before")
    _refused(_list(desk, by_number, limit="1", before="A" * 300, free=True), "/before")
    assert [record for record in caplog.records if record.levelno >= logging.ERROR] == []
    counts = _get(desk.scene.writer, f"/v1/orgs/{desk.org}/tasks/counts", free=True, before=_cursor_text({"id": 5}))
    assert (counts.status_code, counts.json()) == (400, {"error": "request_invalid"})  # no parameter of the counters


def test_the_cursor_check_answers_a_cursor_or_its_own_refusal_whatever_the_text() -> None:
    """A deterministic fuzz of the cursor check: random JSON values, and cursors of the hub with one part replaced,
    each in base64url. The check only ever returns the values and the ID or raises `request_invalid` at `/before`."""
    random = Random(906)
    order = (("closed", False), ("number", True))
    forms = ["flag", "time", "number"]
    task = UUID(new_id())
    good = json.loads(b64u_decode(query._encode_cursor(order, [True, None, 3], task)))
    atoms: tuple[Any, ...] = (
        *(None, True, False, 0, 3, -1, 2.5, 10**30, "", "x", str(task), good["o"], [], {}),
        *([True, None, 3], [False, 5, 7], [True, None, None], [False, 1795262400123000, 1]),
    )

    def value(depth: int = 0) -> Any:
        choice = random.random()
        if depth > 3 or choice < 0.5:
            return random.choice(atoms)
        if choice < 0.7:
            return [value(depth + 1) for _item in range(random.randint(0, 4))]
        return {random.choice(("id", "k", "o", "x", "")): value(depth + 1) for _key in range(random.randint(0, 4))}

    taken = refused = 0
    for round_ in range(4000):
        if round_ % 2:
            data: Any = {**good, random.choice(("id", "k", "o", "x")): value()}
            if random.random() < 0.3:
                data["k"] = [random.choice(atoms) for _item in range(random.randint(0, 4))]
        else:
            data = value()
        # half of them in the hub's own writing of JSON (sorted keys, no spaces), so that a fitting one is a cursor
        text = _cursor_text(data) if random.random() < 0.5 else b64u_encode(json.dumps(data).encode())
        found, refusal = _decoded(text, order, forms)
        if refusal is None:
            assert found is not None
            values, named = found
            assert isinstance(named, UUID)
            assert query._encode_cursor(order, values, named) == text
            taken += 1
        else:
            assert (refusal.code, refusal.detail) == ("request_invalid", {"pointers": ["/before"]}), text
            refused += 1
    assert taken > 5
    assert refused > 3500


def _decoded(text: str, order: Any, forms: list[str]) -> tuple[tuple[list[Any], UUID] | None, HubError | None]:
    """What the cursor check answers: the values and the ID, or its own refusal. Any other exception is not caught
    here and fails the test that asked."""
    try:
        return query._decode_cursor(text, order, forms), None
    except HubError as refused:
        return None, refused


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

    def spy(*args: Any, **kwargs: Any) -> Any:
        found = counted(*args, **kwargs)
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


def test_the_zone_names_are_read_when_the_app_is_built(hub_config: Any, hub_pool: Any, clock: Any) -> None:
    """The first reading of the list of zone names walks the directory of the zone database: the build of the app
    does it, so no request that names `tz` reads it on the event loop."""
    days.zone_names.cache_clear()
    assert days.zone_names.cache_info().currsize == 0
    for _hub in start_hub(hub_config, hub_pool, clock):
        assert days.zone_names.cache_info().currsize == 1
        assert "Europe/Zurich" in days.zone_names()
        assert days.zone_names.cache_info().misses == 1


def test_the_runtime_has_the_zone_database() -> None:
    """The runtime holds the zone database the days of a query are read from (the system's zone files or the package
    `tzdata`, whichever it has): a named zone loads and knows its daylight saving time. A runtime without it fails
    here, not in every request that names `tz`."""
    zone = days.zone_of("Europe/Zurich")
    winter, summer = datetime(2026, 1, 15, 12, tzinfo=zone), datetime(2026, 7, 15, 12, tzinfo=zone)
    assert (winter.utcoffset(), summer.utcoffset()) == (timedelta(hours=1), timedelta(hours=2))
    for name in ("UTC", "America/New_York", "Asia/Kolkata", "Pacific/Auckland"):
        assert str(days.zone_of(name)) == name


ZONE_PARTS = (
    *("Europe", "America", "Zurich", "New_York", "Argentina", "Buenos_Aires", "Etc", "GMT+1", "GMT-14", "UTC"),
    *("posix", "right", "zone.tab", "tzdata.zi", "leapseconds", "posixrules", "localtime", "..", ".", "", "x" * 33),
    *("\x00", "Zürich", "a b", "CON", "-", "_", "+", "0"),
)


def _zone(name: str) -> tuple[Any, HubError | None]:
    """What the zone check answers: the zone, or its own refusal. Any other exception fails the test that asked."""
    try:
        return days.zone_of(name), None
    except HubError as refused:
        return None, refused


def test_the_zone_check_answers_a_zone_or_its_own_refusal_whatever_the_name() -> None:
    """A deterministic fuzz of `tz`: names of zones, of directories and of other files of the zone database, of
    paths and of characters outside a name. The check returns a zone or refuses at `/tz`, never another failure."""
    random = Random(906)
    zones = refusals = 0
    for _round in range(3000):
        name = "/".join(random.choice(ZONE_PARTS) for _part in range(random.randint(1, 4)))
        zone, refusal = _zone(name)
        if refusal is None:
            assert zone is not None
            assert datetime(2026, 7, 15, 12, tzinfo=zone).utcoffset() is not None, name
            zones += 1
        else:
            assert (refusal.code, refusal.detail) == ("request_invalid", {"pointers": ["/tz"]}), name
            refusals += 1
    assert zones > 20
    assert refusals > 2000


def test_a_zone_is_asked_against_the_list_of_names_not_the_file_system(monkeypatch: pytest.MonkeyPatch) -> None:
    """A name is a zone only when the zone database lists it. A file system that ignores case would load
    `Europe/zurich`, and a file can stand where no zone is listed: with a loader that takes every name - what such a
    machine does - those names are still refused. A listed name whose file cannot be read is refused as well."""
    assert "Europe/Zurich" in days.zone_names()
    assert days.zone_names() is days.zone_names()
    monkeypatch.setattr(days, "ZoneInfo", lambda _name: UTC)
    assert days.zone_of("Europe/Zurich") is UTC
    for name in ("Europe/zurich", "Europe/ZURICH", "Etc/utc", "America/argentina/Buenos_Aires", "Europe/Nowhere"):
        with pytest.raises(HubError) as refused:
            days.zone_of(name)
        assert refused.value.detail == {"pointers": ["/tz"]}, name

    def unreadable(_name: str) -> Any:
        raise OSError("no zone file")

    monkeypatch.setattr(days, "ZoneInfo", unreadable)
    with pytest.raises(HubError) as refused:
        days.zone_of("Europe/Zurich")
    assert refused.value.detail == {"pointers": ["/tz"]}
    assert days.zone_of("UTC") is UTC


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
    assert KIND_FEATURES["filter.profile"] == WORK_MANAGEMENT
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
    # with only work management on, the kinds of every other feature are gated (the milestones' since ADR-1049)
    others = frozenset(kind for kind, feature in KIND_FEATURES.items() if feature != WORK_MANAGEMENT)
    assert Switches("local", frozenset({WORK_MANAGEMENT})).off_kinds() == others
    assert Switches("local", frozenset(KIND_FEATURES.values())).off_kinds() == frozenset()
    assert SWITCHED_OFF.off_kinds() == frozenset(KIND_FEATURES)
    assert "filter.profile" in SWITCHED_OFF.off_kinds()
    event_store.configure(frozenset({"filter.profile"}))
    assert event_store.switched_off() == frozenset({"filter.profile"})
    event_store.configure()
    assert event_store.switched_off() == frozenset()


# --- switched off ---


@switched_off
def test_switched_off_the_parameters_are_refused_like_unknown_ones(desk: Desk) -> None:
    """Off: `query`, `tz` and `group` are no parameters of the four routes. Each is refused before the route runs,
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
        (f"/v1/orgs/{desk.org}/tasks", ("query", "tz")),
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
    assert checked == 60
    # `group` is no parameter of the list with the switch on either
    _refused(_get(writer, routes[0][0], group="status", free=True))
    listed = _get(writer, routes[0][0], status="todo", order="urgency").json()
    assert ([row["task_id"] for row in listed["tasks"]], set(listed)) == ([task], {"tasks", "next_before"})
    counted = _get(writer, routes[1][0], status="todo").json()
    assert set(counted) == {
        "by_status",
        "by_urgency",
        "by_overview",
        "by_situation",
        "by_work_state",
        "done_today",
        "total",
    }
    assert (counted["total"], _get(writer, routes[2][0]).json()["total"]) == (1, 1)


@switched_off
def test_switched_off_the_kind_of_a_saved_filter_is_no_kind_of_the_hub(desk: Desk) -> None:
    """Off: a `filter.profile` is refused like a kind the matrix does not have, a read cannot name it, and a filter
    stored while the feature was on stays stored (ADR-906 section 12, invariant 10)."""
    scene = desk.scene
    assert event_store.switched_off() == SWITCHED_OFF.off_kinds()
    event_store.configure()  # a filter saved while the feature was on
    kept = scene.org_event(scene.writer, "filter.profile", ref=new_id())
    assert scene.post(scene.writer, kept).status_code == 200
    event_store.configure(SWITCHED_OFF.off_kinds())
    refused = scene.post(scene.writer, scene.org_event(scene.writer, "filter.profile", ref=new_id()))
    assert (refused.status_code, refused.json()) == (400, {"error": "kind_not_allowed"})
    # the replay of the stored one writes nothing either
    again = scene.post(scene.writer, kept)
    assert (again.status_code, again.json()) == (400, {"error": "kind_not_allowed"})
    # a read that names it is answered byte for byte like a read that names a kind the hub never had - which the
    # hub refuses on the base as well (`parse_kinds`: `kinds <= KINDS`), alone and among known kinds
    for kinds in ("{}", "task.meta,{}", "{},view.profile"):
        named = scene.writer.browser.get(f"/v1/scopes/{desk.org}/events?kinds={kinds.format('filter.profile')}")
        unknown = scene.writer.browser.get(f"/v1/scopes/{desk.org}/events?kinds={kinds.format('nope.kind')}")
        assert (named.status_code, named.content) == (unknown.status_code, unknown.content)
        assert (named.status_code, named.json()) == (400, {"error": "request_invalid"})
    assert desk.rows("SELECT count(*) FROM hub.event WHERE kind = 'filter.profile'")[0][0] == 1
    # the other kinds of the organization are written and read as before
    view = scene.post(scene.writer, scene.org_event(scene.writer, "view.profile", ref=new_id()))
    assert view.status_code == 200, view.text
    assert scene.writer.browser.get(f"/v1/scopes/{desk.org}/events?kinds=view.profile").status_code == 200


# --- the kinds a client names in a read (the web client's pull after `resync`) ---

KIND_VECTORS = json.loads((CONTRACTS / "vectors" / "features" / "kinds.json").read_text(encoding="utf-8"))
EVENT_KINDS = {
    entry["kind"]
    for entry in json.loads((CONTRACTS / "enums" / "event-kinds.json").read_text(encoding="utf-8"))["kinds"]
}


def _resync(actor: Actor, scope: str, kinds: list[str]) -> Any:
    """The web client's pull after a `resync` frame (`web/src/core/net/sse.ts`), with the kinds it names."""
    return actor.browser.get(f"/v1/scopes/{scope}/events?after=0&limit=1000&kinds={','.join(kinds)}")


def _stored(response: Any) -> list[tuple[int, str]]:
    assert response.status_code == 200, response.text
    return [(item["scope_seq"], item["event"]["header"]["kind"]) for item in response.json()["events"]]


def test_the_kinds_of_a_feature_are_the_shared_table() -> None:
    """The hub's table of the kinds of a feature is the one of the shared vectors, which the web client's table is
    tested against as well; the two lists of the web client's resync pull differ by exactly these kinds."""
    assert dict(KIND_FEATURES) == KIND_VECTORS["kind_features"]
    named, without = KIND_VECTORS["resync"]["on"], KIND_VECTORS["resync"]["off"]
    assert without == [kind for kind in named if kind not in KIND_FEATURES]
    assert set(KIND_FEATURES) <= set(named) <= EVENT_KINDS
    assert set(without) & SWITCHED_OFF.off_kinds() == set()


@switched_off
def test_switched_off_the_web_clients_resync_pull_is_answered_as_before(desk: Desk) -> None:
    """Off (invariants 10 and 11 of ADR-906 section 12): the pull of the web client after `resync`, with the list of
    kinds the web client builds for a hub that has the feature off, is answered `200` with the events it was
    answered with before the kind existed. The list that names the kind is refused, like one with an unknown kind:
    that is why the client leaves the kind out."""
    scene = desk.scene
    event_store.configure()  # a filter saved while the feature was on stays stored
    for kind in ("view.profile", "filter.profile", "view.profile"):
        assert scene.post(scene.writer, scene.org_event(scene.writer, kind, ref=new_id())).status_code == 200
    event_store.configure(SWITCHED_OFF.off_kinds())
    everything = _stored(scene.writer.browser.get(f"/v1/scopes/{desk.org}/events?after=0&limit=1000"))
    assert [kind for _seq, kind in everything].count("filter.profile") == 1
    without = KIND_VECTORS["resync"]["off"]
    pulled = _stored(_resync(scene.writer, desk.org, without))
    # exactly the events of the kinds the client named before this kind existed, the stored filter not among them
    assert pulled == [(seq, kind) for seq, kind in everything if kind in without]
    assert [kind for _seq, kind in pulled].count("view.profile") == 2
    assert "filter.profile" not in {kind for _seq, kind in pulled}
    assert _stored(_resync(scene.writer, desk.wg, without)) == [
        (seq, kind)
        for seq, kind in _stored(scene.writer.browser.get(f"/v1/scopes/{desk.wg}/events?after=0&limit=1000"))
        if kind in without
    ]
    # the list of a hub with the feature on is refused here, byte for byte like a list with an unknown kind
    refused = _resync(scene.writer, desk.org, KIND_VECTORS["resync"]["on"])
    unknown = _resync(scene.writer, desk.org, [*without, "nope.kind"])
    assert (refused.status_code, refused.content) == (unknown.status_code, unknown.content)
    assert (refused.status_code, refused.json()) == (400, {"error": "request_invalid"})


def test_the_web_clients_resync_pull_names_the_kind_while_the_feature_is_on(desk: Desk) -> None:
    """On: the list the web client builds for a hub that has the feature on is answered with the saved filter among
    the events, and the shorter list of a client that reads the switch as off is answered as well."""
    scene = desk.scene
    for kind in ("view.profile", "filter.profile"):
        assert scene.post(scene.writer, scene.org_event(scene.writer, kind, ref=new_id())).status_code == 200
    everything = _stored(scene.writer.browser.get(f"/v1/scopes/{desk.org}/events?after=0&limit=1000"))
    named, without = KIND_VECTORS["resync"]["on"], KIND_VECTORS["resync"]["off"]
    pulled = _stored(_resync(scene.writer, desk.org, named))
    assert pulled == [(seq, kind) for seq, kind in everything if kind in named]
    assert [kind for _seq, kind in pulled].count("filter.profile") == 1
    assert _stored(_resync(scene.writer, desk.org, without)) == [pair for pair in pulled if pair[1] != "filter.profile"]


# --- no input drives the check deeper than its bounds ---


@contextmanager
def _little_stack(room: int) -> Iterator[None]:
    """Only `room` frames above the caller's: a descent that the input drives deeper is a `RecursionError`."""
    kept, frame, depth = sys.getrecursionlimit(), inspect.currentframe(), 0
    while frame is not None:
        frame, depth = frame.f_back, depth + 1
    sys.setrecursionlimit(depth + room)
    try:
        yield
    finally:
        sys.setrecursionlimit(kept)


def _deepest(opening: str, closing: str, inner: str = '{"field":"status","op":"=","value":"todo"}') -> str:
    """`inner` wrapped in `opening` ... `closing` as often as the bound of the parameter's text allows."""
    head, tail = '{"where":', "}"
    levels = (query.MAX_TEXT - len(head) - len(inner) - len(tail)) // (len(opening) + len(closing))
    text = head + opening * levels + inner + closing * levels + tail
    assert query.MAX_TEXT - len(opening) - len(closing) < len(text) <= query.MAX_TEXT
    return text


DEEPEST = {
    "not": _deepest('{"not":', "}"),
    "and": _deepest('{"and":[', "]}"),
    "or": _deepest('{"or":[', "]}"),
    "lists": _deepest("[", "]"),
    "values": _deepest('{"field":"number","op":"in","values":[', "]}", "1"),
    "a value": _deepest('{"field":"created","op":"=","value":', "}", '"2026-12-11"'),
    "arguments": _deepest('{"field":"task","op":"in","list":{"fn":"linkedTasks","args":[', "]}}", '{"number":1}'),
    "a function in a function": _deepest('{"field":"assignee","op":"=","value":{"fn":"currentUser","args":[', "]}}"),
    "open brackets only": "[" * query.MAX_TEXT,
    "open objects only": '{"where":' * (query.MAX_TEXT // 9),
    "an order": '{"order":' + "[" * (query.MAX_TEXT - 9),
}


@pytest.mark.parametrize("name", DEEPEST)
def test_the_deepest_json_of_the_parameter_is_refused_by_the_check(name: str) -> None:
    """The deepest JSON a parameter of `MAX_TEXT` characters carries, for every key of the tree that holds a tree or
    a value again: the check answers `request_invalid` with one pointer, with a stack so small that a descent per
    level would overflow it. (The JSON reader's own limit of nesting is a `RecursionError` the check takes as no
    JSON.)"""
    with _little_stack(120):
        found, refusal = _checked(DEEPEST[name])
    assert found is None
    assert refusal is not None
    assert refusal.code == "request_invalid"
    pointers = cast(dict[str, list[str]], refusal.detail)["pointers"]
    assert len(pointers) == 1
    assert pointers[0].startswith("/query")


def test_the_deepest_tree_the_bounds_allow_needs_a_bounded_stack() -> None:
    """A tree at every bound at once - `MAX_DEPTH` deep, `MAX_LEAVES` clauses, a function in a function - is
    checked and written as a condition with the same small stack. Its clauses are distinct: the writer checks a
    clause a group already holds once, so copies would leave the parameters of one."""
    person = {"fn": "currentUser", "args": []}
    leaves = [
        _leaf("assignee", "in", values=[f"0193a000-0000-7000-8000-{index:012x}", person])
        for index in range(1, query.MAX_LEAVES)
    ]
    node: Any = {"or": [_leaf("task", "in", list={"fn": "linkedTasks", "args": [{"number": 3}]}), *leaves]}
    for level in range(query.MAX_DEPTH - 2):
        node = {"not": node} if level % 2 else {"and": [node]}
    with _little_stack(120):
        parsed = query.parse(json.dumps({"where": node}))
        clauses, params = query.condition(parsed, Reader(UUID(A_USER), NOW))
        assert parsed.reads_reader
    assert (len(clauses), len(params)) == (1, query.MAX_LEAVES + 1)
    deeper, refusal = _checked(json.dumps({"where": {"not": node}}))
    assert deeper is None
    assert refusal is not None


def test_the_fuzz_of_the_check_nests_every_key_deep() -> None:
    """The seeded fuzz of the check again with what it did not generate before: every key of a tree that holds a
    tree or a value again - `not`, `and`, `or`, `values`, `args`, `list`, `value`, a list - nested up to sixty
    levels around a random value, at a random place of a valid tree."""
    random = Random(906)
    wraps = (
        lambda inner: {"not": inner},
        lambda inner: {"and": [inner]},
        lambda inner: {"or": [_leaf("status", "=", value="todo"), inner]},
        lambda inner: [inner],
        lambda inner: _leaf("number", "in", values=[inner]),
        lambda inner: _leaf("created", ">", value=inner),
        lambda inner: _leaf("task", "in", list={"fn": "linkedTasks", "args": [inner]}),
        lambda inner: {"fn": "currentUser", "args": [inner]},
        lambda inner: {"fn": "startOfDay", "args": [{"fn": "now", "args": [inner]}]},
    )
    parsed = refused = 0
    for _round in range(3000):
        value = _fuzzed(random)
        wrap = random.choice(wraps)
        for _level in range(random.choice((1, 2, 3, 8, 9, 30, 60))):
            value = wrap(value) if random.random() < 0.8 else random.choice(wraps)(value)
        seed = random.choice(FUZZ_SEEDS)
        tree = _replaced(seed, random.choice(_places(seed)), value, drop=False)
        if random.random() < 0.2:
            # a tree in form, nested by the three keys of a node to the bound of its depth and beyond
            tree = {"where": _leaf("task", "in", list={"fn": "linkedTasks", "args": [{"number": 1}]})}
            for _level in range(random.choice((1, 3, 6, 7, 8, 9))):
                tree = {"where": random.choice(wraps[:3])(tree["where"])}
        with _little_stack(160):
            found, refusal = _checked(json.dumps(tree))
            if found is not None:
                query.condition(found, Reader(UUID(A_USER), NOW))
        parsed += found is not None
        refused += refusal is not None
        assert refusal is None or refusal.code == "request_invalid", tree
    assert parsed > 20, parsed
    assert refused > 2500, refused


# --- the cost of a statement: sub-selects once, never per task and clause ---


def test_the_list_of_a_function_names_no_task_of_the_row(desk: Desk) -> None:
    """A list function's sub-select names no task of the row, so the database runs it once per request: both forms
    of `linkedTasks`, and a registered function whose sub-select does is refused where it is written."""
    reader = Reader(UUID(A_USER), NOW, UTC, lambda: [UUID(desk.wg)])
    for raw in ({"number": 3}, A_USER):
        for more in ([], ["blocks"]):
            tree = {"where": _leaf("task", "not_in", list={"fn": "linkedTasks", "args": [raw, *more]})}
            (clause,), params = query.condition(query.parse(json.dumps(tree)), reader)
            inner = clause[clause.index("NOT IN (") :]
            assert query.ROW_RE.search(inner) is None, inner
            assert "x.org_id" not in inner
            assert params[1] == [UUID(desk.wg)]
    assert query.ROW_RE.search("x.wg_id = t.wg_id") is not None
    assert query.ROW_RE.search("(t.id)") is not None
    assert query.ROW_RE.search("att.id = x.id AND st.id = 1 AND a_t.x = 2") is None

    def of_the_row(_reader: Reader, _args: tuple[Any, ...]) -> tuple[str, list[Any]]:
        return "SELECT x.id FROM hub.task x WHERE x.wg_id = t.wg_id", []

    query.configure(query.registered(), {**query.functions(), "sameWg": QueryFunction(TASK, members=of_the_row)})
    tree = {"where": _leaf("task", "in", list={"fn": "sameWg", "args": []})}
    with pytest.raises(RegistryError, match="refers to the task of the row"):
        query.condition(query.parse(json.dumps(tree)), reader)


def test_a_null_among_the_members_of_a_list_is_no_member(desk: Desk) -> None:
    """A registered list function whose sub-select answers a NULL beside its tasks: the writer of the statement
    leaves the NULL out of the list, so `not_in` passes the tasks the list does not hold - with the NULL in the list
    it would pass none - and `in` those it holds."""
    first, second = _capture(desk), _capture(desk)

    def or_nothing(_reader: Reader, args: tuple[Any, ...]) -> tuple[str, list[Any]]:
        return "SELECT x.id FROM hub.task x WHERE x.id = %s UNION ALL SELECT NULL::uuid", [args[0].id]

    calls = {**query.functions(), "orNothing": QueryFunction(TASK, args=(TASK,), members=or_nothing)}
    query.configure(query.registered(), calls)
    listed = {"fn": "orNothing", "args": [second]}
    assert _ids(_list(desk, {"where": _leaf("task", "in", list=listed)})) == [second]
    assert _ids(_list(desk, {"where": _leaf("task", "not_in", list=listed)})) == [first]
    assert _ids(_list(desk, {"where": {"not": _leaf("task", "not_in", list=listed)}})) == [second]
    reader = Reader(UUID(A_USER), NOW, UTC, lambda: [UUID(desk.wg)])
    for name, args in (("orNothing", [second]), ("linkedTasks", [first])):
        tree = {"where": _leaf("task", "not_in", list={"fn": name, "args": args})}
        (clause,), _params = query.condition(query.parse(json.dumps(tree)), reader)
        assert clause.count("WHERE member IS NOT NULL") == 1, clause


def test_a_derived_value_is_joined_once_whatever_the_clauses(desk: Desk) -> None:
    """`overview` and `situation` read the attention record of a task: one join per task for the whole tree, and
    the clauses compare its columns - fifty clauses cost fifty comparisons, not fifty sub-selects, and a clause the
    group already holds is compared once."""
    reader = Reader(UUID(A_USER), NOW)
    leaves = [
        _leaf("situation", "empty"),
        _leaf("overview", "=", value="waiting"),
        {"not": _leaf("situation", "in", values=["answer", "merge"])},
        _leaf("overview", "not_empty"),
    ]
    tree = {"where": {"or": leaves * 12}}
    (clause,), params = query.condition(query.parse(json.dumps(tree)), reader)
    assert clause.count("hub.task_attention") == 1
    assert clause.count("LEFT JOIN LATERAL") == 1
    assert clause.startswith("(SELECT (")
    assert clause.endswith("att ON TRUE)")
    # the twelve copies of the four clauses are the four clauses once: one list of codes per distinct clause that
    # names codes (`overview =` and `situation in`)
    assert len(params) == 2
    assert clause.count("COALESCE(") == 4
    # only a code in form is ever written into the text of the source
    assert query_fields._text("done") == "'done'"
    with pytest.raises(ValueError, match="not a code"):
        query_fields._text("x' OR '1")
    # a tree without such a field is written as before, without the sub-select
    (plain,), _params = query.condition(query.parse(json.dumps({"where": _leaf("status", "=", value="todo")})), reader)
    assert "LATERAL" not in plain
    # and it selects what the clauses say, on the route
    first, second = _capture(desk), _capture(desk)
    _set(desk, second, status="completed")
    open_ones = {"where": {"and": [_leaf("situation", "not_empty"), _leaf("overview", "not_empty")] * 20}}
    assert _ids(_list(desk, open_ones)) == [first]
    assert _ids(_list(desk, {"where": {"or": [_leaf("situation", "empty")] * 50}})) == [second]


def _apart(tree: Json) -> Json:
    """The same tree with each child of its top group in a group of its own: the writer then checks every list
    function on its own, the form before lists of one group were merged."""
    ((joiner, children),) = tree["where"].items()
    return {"where": {joiner: [{"and": [child]} for child in children]}}


def _counted(desk: Desk, tree: Json) -> int:
    response = _get(desk.scene.writer, f"/v1/orgs/{desk.org}/tasks/counts", query=json.dumps(tree))
    assert response.status_code == 200, response.text
    return cast(int, response.json()["total"])


def test_the_lists_of_a_group_are_one_membership_test(desk: Desk) -> None:
    """Distinct list functions of one field in one group - `in` under `or`, `not in` under `and` - are one test with
    the union of their members, among them a list without members; the route selects and counts what the clauses
    checked one by one select."""
    first, second, third, fourth, alone = (_capture(desk) for _index in range(5))
    for source, target in ((first, second), (third, fourth)):
        body = {"link_id": new_id(), "to_task_id": target, "kind": "blocks"}
        assert desk.scene.writer.browser.post(f"/v1/tasks/{source}/links", json=body).status_code == 200
    reader = Reader(UUID(A_USER), NOW, UTC, lambda: [UUID(desk.wg)])
    linked = [_leaf("task", "in", list={"fn": "linkedTasks", "args": [ref]}) for ref in (first, third, alone)]
    any_of = {"where": {"or": [*linked, _leaf("number", "=", value=99)]}}
    none_of = {"where": {"and": [*({**leaf, "op": "not_in"} for leaf in linked), _leaf("status", "=", value="todo")]}}
    for tree, test in ((any_of, "t.id IN ("), (none_of, "t.id NOT IN (")):
        (clause,), params = query.condition(query.parse(json.dumps(tree)), reader)
        assert clause.count(test) == 1, clause
        # one select of the three calls (`QueryFunction.batch`): its part of tasks by ID and its part by handle
        assert clause.count(" UNION ALL ") == 1, clause
        assert clause.count("unnest(") == 2, clause
        # the batch's IDs, kinds, workgroups, numbers, kinds, workgroups twice (organizations, tasks); the plain value
        assert len(params) == 8
        (apart,), _params = query.condition(query.parse(json.dumps(_apart(tree))), reader)
        assert apart.count(test) == 3
        assert " UNION ALL " not in apart
    assert sorted(_ids(_list(desk, any_of))) == sorted([second, fourth])
    assert sorted(_ids(_list(desk, none_of))) == sorted([first, third, alone])
    for tree in (any_of, none_of):
        assert sorted(_ids(_list(desk, tree))) == sorted(_ids(_list(desk, _apart(tree))))
        assert _counted(desk, tree) == _counted(desk, _apart(tree)) == len(_ids(_list(desk, tree)))
    # the call of one task twice is one call of the batch; a single list is no batch and no union
    twice = {"where": {"or": [linked[0], linked[0], linked[2]]}}
    (clause,), params = query.condition(query.parse(json.dumps(twice)), reader)
    assert clause.count(" UNION ALL ") == 1
    assert params[0] == [UUID(first), UUID(alone)]
    assert sorted(_ids(_list(desk, twice))) == [second]
    (single,), _params = query.condition(query.parse(json.dumps({"where": {"or": [linked[0]]}})), reader)
    assert " UNION ALL " not in single
    # a function without a batch is one select per call, and the same call twice is one select
    children = _leaf("task", "in", list={"fn": "childrenOf", "args": [first]})
    (clause,), _params = query.condition(query.parse(json.dumps({"where": {"or": [children, children]}})), reader)
    assert clause.count("t.id IN (") == 1, clause
    assert " UNION ALL " not in clause, clause
    assert _ids(_list(desk, {"where": {"or": [children, children]}})) == []


def test_pairs_of_a_list_and_a_clause_stand_behind_one_test_of_their_lists(desk: Desk) -> None:
    """A list function beside another clause in several alternatives (`and` in `or`, and the opposite lists in `or` in
    `and`): one membership test of all the lists comes before the pairs, and what a statement needs to know first of
    the task is that test alone. The routes answer what the pairs answer one by one."""
    first, second, third, fourth, alone = (_capture(desk) for _index in range(5))
    for source, target in ((first, second), (third, fourth)):
        body = {"link_id": new_id(), "to_task_id": target, "kind": "blocks"}
        assert desk.scene.writer.browser.post(f"/v1/tasks/{source}/links", json=body).status_code == 200
    for task in (third, fourth):
        _set(desk, task, status="inProgress")
    reader = Reader(UUID(A_USER), NOW, UTC, lambda: [UUID(desk.wg)])
    of_first, of_third, of_fourth, of_alone = (
        _leaf("task", "in", list={"fn": "linkedTasks", "args": [ref]}) for ref in (first, third, fourth, alone)
    )
    todo, doing = _leaf("status", "=", value="todo"), _leaf("status", "=", value="inProgress")
    any_of = [
        {"and": [of_first, todo]},
        {"and": [doing, of_third]},
        {"and": [of_fourth, todo]},  # its list holds a task the clause refuses
        {"and": [{"or": [of_alone, of_first]}, doing]},
    ]
    all_of = [
        {"or": [{**of_first, "op": "not_in"}, doing]},
        {"or": [todo, {**of_third, "op": "not_in"}]},
    ]
    tree: dict[str, Any]  # the trees of both loops below, which nest differently
    for tree, test, tests in (({"or": any_of}, "t.id IN (", 5), ({"and": all_of}, "t.id NOT IN (", 3)):
        (clause,), _params = query.condition(query.parse(json.dumps({"where": tree})), reader)
        assert clause.count(test) == tests, clause  # the one of all lists and one per pair
        assert clause.startswith(f"(COALESCE(({test}"), clause
    every = {first, second, third, fourth, alone}
    either = [set(_ids(_list(desk, {"where": pair}))) for pair in any_of]
    assert either == [{second}, {fourth}, set(), set()]
    both = [set(_ids(_list(desk, {"where": pair}))) for pair in all_of]
    assert both == [every - {second}, every - {fourth}]
    merge = _leaf("situation", "in", values=["merge"])
    merging = set(_ids(_list(desk, {"where": merge})))
    for tree, expected in (
        ({"or": any_of}, {second, fourth}),
        ({"or": [*any_of, merge]}, {second, fourth} | merging),
        ({"not": {"and": [{"not": pair} for pair in any_of]}}, {second, fourth}),
        ({"and": all_of}, every - {second, fourth}),
        ({"not": {"or": [{"not": pair} for pair in all_of]}}, every - {second, fourth}),
    ):
        assert set(_ids(_list(desk, {"where": tree}))) == expected, tree
        assert _counted(desk, {"where": tree}) == len(expected), tree
        listed = _get(desk.scene.writer, f"/v1/orgs/{desk.org}/tasks", query=json.dumps({"where": tree}))
        assert listed.status_code == 200, listed.text
        assert {row["task_id"] for row in listed.json()["tasks"]} == expected, tree
        assert listed.json()["total"] == len(expected), tree
    required = query.required_of(
        query.parse(json.dumps({"where": {"or": [*any_of, merge]}})), reader, read.COUNTED_SOURCES
    )
    assert required is not None
    assert required.beside is not None
    assert (required.beside[0].count("t.id IN ("), required.beside[0].count("t.status")) == (1, 0)


def test_the_organization_s_list_reads_every_list_function_once(desk: Desk) -> None:
    """The organization's list reads the lists of a query in one statement of its own (`query.lists_of`), each distinct
    call once: a function with a batch is one select of its calls and one without is a select per call. The clauses
    then hold the members, and a group looks at the task's other columns before a list. The route answers what the
    counters answer, which read each list where it stands."""
    first, second, third, fourth, child = (_capture(desk) for _index in range(5))
    for source, target, kind in ((first, second, "blocks"), (third, fourth, "relates")):
        body = {"link_id": new_id(), "to_task_id": target, "kind": kind}
        assert desk.scene.writer.browser.post(f"/v1/tasks/{source}/links", json=body).status_code == 200
    _set(desk, fourth, status="inProgress")
    number = desk.rows("SELECT number FROM hub.task WHERE id = %s", third)[0][0]

    def linked(*args: Any, op: str = "in") -> Json:
        return _leaf("task", op, list={"fn": "linkedTasks", "args": list(args)})

    todo, doing = _leaf("status", "=", value="todo"), _leaf("status", "=", value="inProgress")
    empty = _leaf("situation", "empty")
    none = _leaf("situation", "not_in", values=list(SITUATIONS))
    children = _leaf("task", "in", list={"fn": "childrenOf", "args": [child]})
    pairs = [{"and": [linked(first), todo]}, {"and": [linked({"number": number}), doing]}]
    for tree, expected in (
        ({"or": [*pairs, none]}, {second, fourth}),
        ({"or": [*pairs, children, none]}, {second, fourth}),
        ({"or": [linked(first), linked({"number": number}, "blocks"), none]}, {second}),
        ({"and": [linked(first, op="not_in"), linked({"number": number}, op="not_in")]}, {first, third, child}),
        ({"or": [{"and": [linked(first), doing]}, {"and": [linked(first), todo]}]}, {second}),
        ({"not": {"or": [linked(first), linked(third, "relates")]}}, {first, third, child}),
        ({"or": [linked(child), children]}, set()),
        (
            {"or": [none, {"and": [linked(first), linked(second)]}, {"and": [linked(first), linked(first, "blocks")]}]},
            {second},
        ),
        ({"and": [linked(first), linked(third, op="not_in"), todo]}, {second}),
        ({"and": [{"or": [linked(first, op="not_in"), linked(third, op="not_in")]}, doing]}, {fourth}),
        (
            {"and": [{"or": [linked(first, op="not_in"), doing]}, {"or": [linked(third, op="not_in"), todo]}]},
            {first, third, child},
        ),
    ):
        listed = _get(desk.scene.writer, f"/v1/orgs/{desk.org}/tasks", query=json.dumps({"where": tree}))
        assert listed.status_code == 200, listed.text
        assert {row["task_id"] for row in listed.json()["tasks"]} == expected, tree
        assert listed.json()["total"] == len(expected) == _counted(desk, {"where": tree}), tree
    reader = Reader(UUID(desk.scene.writer.id), NOW, UTC, lambda: [UUID(desk.wg)])
    parsed = query.parse(json.dumps({"where": {"or": [*pairs, *pairs, children, linked(first), empty]}}))
    asked: list[str] = []

    class Seen:
        """The connection, noting each statement."""

        def __init__(self, connection: Any) -> None:
            self.connection = connection

        def execute(self, sql: str, *args: Any, **options: Any) -> Any:
            asked.append(sql)
            return self.connection.execute(sql, *args, **options)

    with desk.hub.pool.connection() as connection:
        lists = query.lists_of(cast(Any, Seen(connection)), parsed, reader)
        assert len(asked) == 1
        assert asked[0].count("unnest(") == 2  # the batch: its part by ID and its part by handle
        plain = query.parse(json.dumps({"where": {"or": [todo, empty]}}))
        assert query.lists_of(cast(Any, Seen(connection)), plain, reader)._calls == []
        assert len(asked) == 1  # no list, no statement

        def members(listed: query.Members) -> list[UUID]:
            """As a parameter the members are a `uuid[]`, also those of an empty list."""
            return cast(list[UUID], connection.execute("SELECT %s", [listed]).fetchall()[0][0])

        of = {call[2][0].number or str(call[2][0].id): members(lists.of(call)) for call in lists._calls}
        union = members(query.union([lists.of(call) for call in lists._calls]))
    assert of == {first: [UUID(second)], number: [UUID(fourth)], child: []}
    assert sorted(union) == sorted([UUID(second), UUID(fourth)])
    clauses, params, _joins = query.joined_condition(parsed, replace(reader, lists=lists), read.COUNTED_SOURCES)
    assert "hub.task_link" not in clauses[0]
    assert "SELECT" not in clauses[0]
    column, member = "COALESCE((t.status = ANY(%s::text[])), FALSE)", "COALESCE((t.id = ANY(%s::uuid[])), FALSE)"
    assert f"({column} AND {member})" in clauses[0]
    assert f"({member} AND {column})" not in clauses[0]
    assert query.Members(UUID(second).bytes) in params


def test_lists_read_already_are_joined_by_their_members() -> None:
    """`_together` answers what the lists answer one by one, for every `and` and `or` of up to three lists, each inside
    or outside, among them an empty one and two that overlap."""
    ids = [UUID(int=number) for number in range(1, 7)]
    separator = query._LENGTH
    lists = [query.Members(separator.join(ids[n].bytes for n in held)) for held in ((), (0, 1, 2), (2, 1, 3), (4,))]
    assert [len(members.ids) for members in lists] == [0, 3, 3, 1]
    every = [(inside, members) for inside in (True, False) for members in lists]

    def holds(membership: tuple[bool, query.Members], one: UUID) -> bool:
        return (one.bytes in membership[1].ids) == membership[0]

    for size in (1, 2, 3):
        for parts in itertools.product(every, repeat=size):
            for op, decide in (("and", all), ("or", any)):
                joined = query._together(op, list(parts))
                assert [holds(joined, one) for one in ids] == [
                    decide(holds(part, one) for part in parts) for one in ids
                ]


def test_a_later_page_of_the_organization_s_list_follows_the_one_before(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page behind a cursor is the same with every matching task counted, where the walk of the total holds it, and
    with more tasks than the total counts, where a walk of its own starts at the cursor."""
    tasks = {_capture(desk) for _index in range(7)}
    path = f"/v1/orgs/{desk.org}/tasks"
    todo = json.dumps({"where": _leaf("status", "=", value="todo")})

    def pages(**params: Any) -> tuple[list[str], set[int]]:
        found: list[str] = []
        totals: set[int] = set()
        before: dict[str, Any] = {}
        while True:
            response = _get(desk.scene.writer, path, limit="2", **params, **before)
            found += _ids(response)
            body = response.json()
            totals.add(body["total"])
            if body["next_before"] is None:
                return found, totals
            before = {"before": body["next_before"]}

    whole = {name: pages(**params) for name, params in (("all", {}), ("query", {"query": todo}))}
    monkeypatch.setattr(read, "ORG_TOTAL_MAX", 3)
    for name, params in (("all", {}), ("query", {"query": todo})):
        found, totals = whole[name]
        assert (len(found), set(found), totals) == (7, tasks, {7}), name
        assert pages(**params) == (found, {4}), name


def test_what_a_query_requires_beside_the_record_checks_its_lists_together() -> None:
    """`query.required_of` writes the ways of a tree flat: the list functions of its alternatives are one membership
    test, however the tree groups them and also under `not`. A list under `not` is the opposite list only for a field
    that always has a value."""
    reader = Reader(UUID(A_USER), NOW, UTC, lambda: [UUID(A_USER)])
    linked = [_leaf("task", "in", list={"fn": "linkedTasks", "args": [{"number": n}]}) for n in range(1, 6)]
    without = [{**leaf, "op": "not_in"} for leaf in linked]
    merge, todo = _leaf("situation", "in", values=["merge"]), _leaf("status", "=", value="todo")

    def beside(tree: Json) -> tuple[str, list[Any]]:
        required = query.required_of(query.parse(json.dumps({"where": tree})), reader, read.COUNTED_SOURCES)
        assert required is not None
        assert required.beside is not None
        return required.beside

    together = beside({"or": [*linked, merge]})
    assert (together[0].count("t.id IN ("), together[0].count("unnest(")) == (1, 2)
    for tree in (
        {"or": [*({"and": [leaf]} for leaf in linked), merge]},
        {"or": [{"or": linked[:2]}, merge, {"or": [{"or": linked[2:4]}, linked[4]]}]},
        {"not": {"and": [*({"not": leaf} for leaf in linked), {"not": merge}]}},
        {"not": {"and": [*without, {"not": merge}]}},
    ):
        assert beside(tree) == together, tree
    # beside a clause all alternatives need, too: the lists are not split over them
    clause, _params = beside({"and": [todo, {"or": [*linked[:3], {"or": [merge, *linked[3:]]}]}]})
    assert (clause.count("t.id IN ("), clause.count("t.status")) == (1, 1)
    clause, _params = beside({"or": [{"not": {"or": [*linked, todo]}}, merge]})
    assert (clause.count("t.id NOT IN ("), clause.count("t.id IN ("), clause.count("NOT COALESCE(")) == (1, 0, 1)
    listed = query.parse(json.dumps({"where": linked[0]})).where
    assert isinstance(listed, query.Leaf)
    assert query._flat(query.Not(listed)) == replace(listed, op="not_in")
    maybe = replace(listed, field=replace(listed.field, nullable=True))
    assert query._flat(query.Not(maybe)) == query.Not(maybe)


def test_the_clauses_without_a_derived_value_stay_outside_the_sub_select(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sub-select per task holds only clauses that read a derived value, at every level of the tree - in the top
    group, under `not` and in a nested group: the plain children of a group are one group outside it, so its list
    functions are one membership test (one select of their batch, `QueryFunction.batch`). The route selects and counts
    what the clauses say."""
    first, second, third, fourth, alone = (_capture(desk) for _index in range(5))
    for source, target in ((first, second), (third, fourth)):
        body = {"link_id": new_id(), "to_task_id": target, "kind": "blocks"}
        assert desk.scene.writer.browser.post(f"/v1/tasks/{source}/links", json=body).status_code == 200
    _set(desk, alone, status="completed")
    reader = Reader(UUID(A_USER), NOW, UTC, lambda: [UUID(desk.wg)])
    one, three = (_leaf("task", "in", list={"fn": "linkedTasks", "args": [ref]}) for ref in (first, third))
    empty, todo = _leaf("situation", "empty"), _leaf("status", "=", value="todo")
    joined: list[Any] = []
    real = query._with_sources

    def recorded(node: Any, given: Reader, *more: Any) -> tuple[str, list[Any]]:
        joined.append(node)
        return real(node, given, *more)

    monkeypatch.setattr(query, "_with_sources", recorded)
    shapes: list[tuple[Json, list[str], int]] = [
        ({"or": [one, three, empty]}, [second, fourth, alone], 1),
        ({"not": {"or": [one, empty]}}, [first, third, fourth], 0),
        ({"and": [{"or": [one, empty]}, todo]}, [second], 0),
        ({"and": [{"or": [one, three, empty]}, todo]}, [second, fourth], 1),
        ({"not": {"and": [{"not": one}, {"not": three}, {"not": empty}]}}, [second, fourth, alone], 0),
        ({"or": [{"and": [{"not": one}, _leaf("overview", "not_empty")]}, empty]}, [first, third, fourth, alone], 0),
    ]
    for where, selected, unions in shapes:
        joined.clear()
        (clause,), _params = query.condition(query.parse(json.dumps({"where": where})), reader)
        assert joined, where
        assert all(not query._reads_plain(node) for node in joined), where
        assert clause.count(" UNION ALL ") == unions, clause
        assert sorted(_ids(_list(desk, {"where": where}))) == sorted(selected), where
        assert _counted(desk, {"where": where}) == len(selected), where


def test_a_mixed_child_twice_is_checked_once(desk: Desk) -> None:
    """A group whose children read both plain and derived values, twice the same, is split once: the copy is the
    same part and is checked once, so the condition is the one of the child alone, on the route and in the
    counters."""
    first, second, other = (_capture(desk) for _index in range(3))
    body = {"link_id": new_id(), "to_task_id": second, "kind": "blocks"}
    assert desk.scene.writer.browser.post(f"/v1/tasks/{first}/links", json=body).status_code == 200
    reader = Reader(UUID(A_USER), NOW, UTC, lambda: [UUID(desk.wg)])
    mixed = {
        "and": [
            _leaf("task", "in", list={"fn": "linkedTasks", "args": [first]}),
            _leaf("situation", "not_empty"),
        ]
    }
    twice = query.condition(query.parse(json.dumps({"where": {"or": [mixed, mixed]}})), reader)
    assert twice == query.condition(query.parse(json.dumps({"where": mixed})), reader)
    (clause,), _params = twice
    assert clause.count("(SELECT 1) one") == 1, clause
    assert _ids(_list(desk, {"where": {"or": [mixed, mixed]}})) == [second]
    assert _ids(_list(desk, {"where": mixed})) == [second]
    assert _counted(desk, {"where": {"or": [mixed, mixed]}}) == 1
    assert other not in _ids(_list(desk, {"where": {"or": [mixed, mixed]}}))


def test_the_counters_join_the_derived_sources_and_batch_the_lists(desk: Desk) -> None:
    """The counters' statement reads `situation` and `overview` from its own join of the attention record
    (`query.joined_condition` with `read.COUNTED_SOURCES`) instead of a sub-select per task, and the calls of
    `linkedTasks` of one group are one select of its batch - by ID and by handle, with and without a kind, a call twice
    and a task without links: every counter equals what the sub-select per task and the calls one by one answer."""
    first, second, third, fourth, alone = (_capture(desk) for _index in range(5))
    for source, target, kind in ((first, second, "blocks"), (third, fourth, "relates"), (fourth, first, "duplicates")):
        body = {"link_id": new_id(), "to_task_id": target, "kind": kind}
        assert desk.scene.writer.browser.post(f"/v1/tasks/{source}/links", json=body).status_code == 200
    _set(desk, alone, status="completed")
    _set(desk, second, status="inProgress")
    number = desk.rows("SELECT number FROM hub.task WHERE id = %s", third)[0][0]
    reader = Reader(UUID(desk.scene.writer.id), NOW, UTC, lambda: [UUID(desk.wg)])

    def linked(*args: Any) -> Json:
        return _leaf("task", "in", list={"fn": "linkedTasks", "args": list(args)})

    calls = [linked(first), linked({"number": number}), linked(first, "blocks"), linked({"number": number}, "blocks")]
    calls += [linked(alone), linked(first)]
    empty, todo, none = _leaf("situation", "empty"), _leaf("status", "=", value="todo"), _leaf("overview", "empty")
    trees: list[dict[str, Any]] = [
        {"or": [*calls, empty]},
        {"and": [*({**call, "op": "not_in"} for call in calls), _leaf("situation", "not_empty")]},
        {"not": {"and": [{"or": [*calls, empty]}, todo]}},
        {"or": [{"and": [{"or": calls}, none]}, {"and": [{"not": {"or": calls[2:4]}}, todo]}]},
        {"or": calls},
    ]
    today = datetime(2026, 11, 21, tzinfo=UTC)
    with desk.hub.pool.connection() as connection:

        def counted(**where: Any) -> dict[str, Any]:
            return read.count_tasks(
                connection, [UUID(desk.wg)], state=None, ticket=read.TicketFilter(), today=today, **where
            )

        for tree in trees:
            parsed = query.parse(json.dumps({"where": tree}))
            clauses, params, joins = query.joined_condition(parsed, reader, read.COUNTED_SOURCES)
            reads_derived = "situation" in json.dumps(tree) or "overview" in json.dumps(tree)
            assert joins == ([f"CROSS JOIN LATERAL ({query_fields.ATTENTION_CODES}) att"] if reads_derived else [])
            assert "(SELECT 1) one" not in clauses[0]
            # the six calls of a group are one select of the batch: one part by ID, one by handle
            assert clauses[0].count("FROM unnest(%s::uuid[], %s::text[])") == (2 if tree is trees[3] else 1)
            # without a source the statement provides, the condition is `condition`'s, joins none
            bare = query.joined_condition(parsed, reader, {})
            assert (bare[0], bare[1], bare[2]) == (*query.condition(parsed, reader), [])
            found = counted(joined=(clauses, params, joins))
            assert found == counted(where=query.condition(parsed, reader)), tree
            apart = {"where": {key: [{"and": [child]} for child in children] for key, children in tree.items()}}
            if "not" not in tree:
                assert found == counted(where=query.condition(query.parse(json.dumps(apart)), reader)), tree
    assert _counted(desk, {"where": trees[0]}) == len(_ids(_list(desk, {"where": trees[0]})))
    # a derived source the statement does not hold (`epic`) stays a sub-select per task beside the joined one
    mixed = query.parse(json.dumps({"where": {"or": [_leaf("epic", "empty"), empty, calls[0]]}}))
    (clause,), _params, joins = query.joined_condition(mixed, reader, read.COUNTED_SOURCES)
    assert joins == [f"CROSS JOIN LATERAL ({query_fields.ATTENTION_CODES}) att"]
    assert clause.count("(SELECT 1) one") == 1
    assert "hub.task_attention" not in clause
    with desk.hub.pool.connection() as connection:
        found = read.count_tasks(
            connection,
            [UUID(desk.wg)],
            state=None,
            ticket=read.TicketFilter(),
            today=today,
            joined=([clause], _params, joins),
        )
        assert found == read.count_tasks(
            connection,
            [UUID(desk.wg)],
            state=None,
            ticket=read.TicketFilter(),
            today=today,
            where=query.condition(mixed, reader),
        )
    # a function with a batch needs its members
    batch_only = QueryFunction(TASK, args=(TASK,), value=lambda _reader, _args: None, batch=lambda _r, _c: ("", []))
    with pytest.raises(RegistryError, match="batch but no members"):
        query.configure(query.registered(), {**query.functions(), "batchOnly": batch_only})


def test_the_tasks_a_clause_names_are_two_arrays() -> None:
    """A hundred tasks named in a clause are one comparison with their IDs and one with their numbers."""
    reader = Reader(UUID(A_USER), NOW)
    numbers = [{"number": index} for index in range(1, 61)]
    ids = [f"0193a000-0000-7000-8000-{index:012x}" for index in range(40)]
    (clause,), params = query.condition(
        query.parse(json.dumps({"where": _leaf("task", "in", values=[*numbers, *ids])})), reader
    )
    assert clause == "COALESCE((t.id = ANY(%s::uuid[]) OR t.number = ANY(%s::bigint[])), FALSE)"
    assert [len(found) for found in params] == [40, 60]
    (only_numbers,), params = query.condition(
        query.parse(json.dumps({"where": _leaf("task", "not_in", values=numbers)})), reader
    )
    assert only_numbers == "COALESCE((NOT (t.number = ANY(%s::bigint[]))), FALSE)"
    (one,), params = query.condition(query.parse(json.dumps({"where": _leaf("task", "!=", value=ids[0])})), reader)
    assert (one, params) == ("COALESCE((NOT (t.id = ANY(%s::uuid[]))), FALSE)", [[UUID(ids[0])]])


# --- a statement that takes too long is stopped and refused ---

TOO_EXPENSIVE = {"error": "quota_exceeded", "detail": {"quota": {"scope": "query", "limit": 50, "used": 50}}}


def test_a_statement_over_its_time_is_refused_and_the_connection_stays_usable(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A statement of a request with a query that runs longer than `STATEMENT_TIMEOUT_MS` is stopped by the database
    and answered `413 quota_exceeded` with the quota of the scope `query` - on the list and on both counters, never
    a failure. The connection goes back to the pool without the setting and answers the next request; a request
    without a query is not bounded.

    The slow statement takes 75 ms: above the 50 ms of the test's bound, and below the 100 ms budget of every hub
    statement, which the unbounded request runs in full (a sleep of 400 ms there was a hub statement over the budget,
    `tests/platform/hub/statement_budget.py`)."""
    task = _capture(desk)
    writer = desk.scene.writer
    monkeypatch.setattr(query, "STATEMENT_TIMEOUT_MS", 50)
    real_count, real_list = read.count_tasks, read.list_tasks

    def slow_count(connection: Any, *args: Any, **options: Any) -> Any:
        connection.execute("SELECT pg_sleep(0.075)")
        return real_count(connection, *args, **options)

    def slow_list(connection: Any, *args: Any, **options: Any) -> Any:
        connection.execute("SELECT pg_sleep(0.075)")
        return real_list(connection, *args, **options)

    monkeypatch.setattr(read, "count_tasks", slow_count)
    monkeypatch.setattr(read, "list_tasks", slow_list)
    tree = json.dumps({"where": _leaf("status", "=", value="todo")})
    paths = (f"/v1/workgroups/{desk.wg}/tasks", f"/v1/orgs/{desk.org}/tasks/counts", "/v1/me/tasks/counts")
    for _round in range(4):  # more requests than one connection: every connection of the pool meets it
        for path in paths:
            named: list[dict[str, Any]] = [{"query": tree}, {"tz": "Europe/Zurich"}]
            for asked in (*named, *([{"group": "status"}] if path != paths[0] else [])):
                response = _get(writer, path, **asked)
                assert (response.status_code, response.json()) == (413, TOO_EXPENSIVE), (path, asked)
    # without a query the same slow statement is not bounded: the route answers as before
    assert _get(writer, paths[1]).json()["total"] == 1
    assert _ids(_get(writer, paths[0])) == [task]
    monkeypatch.setattr(read, "count_tasks", real_count)
    monkeypatch.setattr(read, "list_tasks", real_list)
    for _round in range(12):
        assert _ids(_list(desk, tree)) == [task]
        assert _get(writer, paths[1], query=tree, group="status").json()["total"] == 1
    held = []
    for _connection in range(10):
        with desk.hub.pool.connection() as connection:
            held.append(connection.execute("SHOW statement_timeout").fetchone())
    assert set(held) == {("0",)}


def test_the_time_of_a_statement_is_set_for_a_request_with_a_query_only(desk: Desk) -> None:
    """`bounded`: the setting is local to the transaction of the request, and absent without a query."""
    with desk.hub.pool.connection() as connection:
        with query.bounded(connection, asked=False):
            assert connection.execute("SHOW statement_timeout").fetchone() == ("0",)
        with query.bounded(connection, asked=True):
            assert connection.execute("SHOW statement_timeout").fetchone() == (
                f"{query.STATEMENT_TIMEOUT_MS // 1000}s",
            )

        def stopped() -> None:
            with query.bounded(connection, asked=True):
                connection.execute("SELECT pg_catalog.set_config('statement_timeout', '20ms', true)")
                connection.execute("SELECT pg_sleep(2)")

        with pytest.raises(HubError) as refused:
            stopped()
        assert refused.value.code == "quota_exceeded"
        assert cast(dict[str, Any], refused.value.detail)["quota"]["scope"] == "query"
    with desk.hub.pool.connection() as connection:
        connection.execute("SELECT pg_catalog.set_config('jit', 'on', false)")  # whatever the server's setting is
        jit = connection.execute("SHOW jit").fetchone()
        connection.commit()
        for asked in (False, True):
            with connection.transaction(), query.bounded(connection, asked=asked):
                assert (connection.execute("SHOW statement_timeout").fetchone() != ("0",)) == asked
                # and every statement runs without JIT compilation, with a query and without one (ADR-1191)
                assert connection.execute("SHOW jit").fetchone() == ("off",)
            assert connection.execute("SHOW jit").fetchone() == jit
            connection.commit()
        # local to the transaction: gone with it, before the pool resets anything of the session
        assert connection.execute("SHOW statement_timeout").fetchone() == ("0",)
        assert connection.execute("SHOW jit").fetchone() == jit
    schema = json.loads((CONTRACTS / "common.json").read_text(encoding="utf-8"))
    assert '"query"' in json.dumps(schema)  # the scope is one of the contract's (`detail.quota.scope`)


# --- switched off: a write of the kind is refused where an unknown kind is refused ---


@switched_off
def test_switched_off_a_write_of_the_kind_is_refused_like_an_unknown_kind_for_every_caller(desk: Desk) -> None:
    """Off: an event of `filter.profile` meets the checks of a write in the order and with the answers of an event
    of a kind the matrix does not have - for a member who may write the scope, one who may only read it, the admin
    and a person of another organization, with and without the notify flag, and in a batch after a valid event. A
    caller who is refused for another reason first is refused for that reason, whatever the kind."""
    scene = desk.scene
    assert "filter.profile" in event_store.switched_off()
    answers: set[tuple[int, bytes]] = set()
    free: dict[str, Any] = {"extensions": {"contract": False}}

    def other_scope(who: Actor, kind: str) -> Json:
        return scene.wg_event(who, kind, ref=new_id())

    def other_author(who: Actor, kind: str) -> Json:
        return scene.org_event(scene.admin if who is not scene.admin else scene.writer, kind, ref=new_id())

    for author in (scene.writer, scene.reader, scene.admin, scene.stranger):
        for notify in (None, [True], [False]):
            named = scene.post(author, scene.org_event(author, "filter.profile", ref=new_id()), notify=notify, **free)
            unknown = scene.post(author, scene.org_event(author, "nope.kind", ref=new_id()), notify=notify, **free)
            assert (named.status_code, named.content) == (unknown.status_code, unknown.content), (author.id, notify)
            assert named.status_code != 200
            answers.add((named.status_code, named.content))
        # a scope the kind does not have, and an event that names another author
        for build in (other_scope, other_author):
            named, unknown = (
                scene.post(author, build(author, kind), **free) for kind in ("filter.profile", "nope.kind")
            )
            assert (named.status_code, named.content) == (unknown.status_code, unknown.content), author.id
            answers.add((named.status_code, named.content))
        valid = scene.org_event(author, "view.profile", ref=new_id())
        named, unknown = (
            scene.post(author, valid, scene.org_event(author, kind, ref=new_id()), **free)
            for kind in ("filter.profile", "nope.kind")
        )
        assert (named.status_code, named.content) == (unknown.status_code, unknown.content), author.id
    # the callers differ among themselves: not every one of them is told about the kind
    assert len(answers) > 1, answers
    assert (400, b'{"error":"kind_not_allowed"}') in answers
    assert desk.rows("SELECT count(*) FROM hub.event WHERE kind IN ('filter.profile', 'nope.kind')")[0][0] == 0


def test_the_counters_across_take_a_query_for_the_workgroups_the_caller_reads(desk: Desk) -> None:
    """`GET /v1/me/tasks/counts` with a query: over a chosen workgroup the caller reads, and `404 not_found` for one
    the caller cannot read - as without a query."""
    _capture(desk)
    writer = desk.scene.writer
    tree = json.dumps({"where": _leaf("status", "=", value="todo")})
    assert _get(writer, "/v1/me/tasks/counts", wg=desk.wg, query=tree).json()["total"] == 1
    elsewhere = Desk(Scene.build(desk.scene.world))
    forms: list[dict[str, Any]] = [{"query": tree}, {}]
    for asked in forms:
        refused = _get(writer, "/v1/me/tasks/counts", wg=elsewhere.wg, **asked)
        assert (refused.status_code, refused.json()) == (404, {"error": "not_found"})
