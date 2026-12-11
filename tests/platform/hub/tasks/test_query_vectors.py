"""U-HUB-tasks (ADR-906 section 6; work package WM-10): the hub part of a query against the shared vectors of the
query language - the same files the agent tool's parser, splitter and evaluator are tested against
(`tests/platform/tool/test_queryplan.py`), so that the hub over its tables and a client over the rows the hub answers
select the same tasks.

- `contracts/vectors/query/evaluate.json`: its rows are created in the real hub (`query_scene.build`) and compared
  with the rows the hub answers; every case marked `hub` selects the same rows through the task list and counts the
  same number through the counters, in the time zone of the case; every order marked `hub` is the order of the list,
  page by page.
- `contracts/vectors/query/split.json`: every hub tree a client sends is one the hub takes.
- `contracts/vectors/query/days.json`: the one rule of days (`agent_hub.tasks.days`).
- `contracts/query/fields.json`: its hub part is the hub's registry (`agent_hub.tasks.query.described`).
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from random import Random
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.http import limits
from agent_hub.tasks import days, query
from agent_platform import queryplan, taskquery
from tests.platform.contracts import harness as contracts
from tests.platform.hub.tasks import query_scene
from tests.platform.hub.tasks.support import Desk

EVALUATE = query_scene.load("evaluate.json")
SPLIT = query_scene.load("split.json")
DAYS = query_scene.load("days.json")
VALUES = query_scene.load("values.json")
TASKS = [item["row"]["task_id"] for item in EVALUATE["rows"]]
TREE = contracts.StrictValidator(
    {"$ref": contracts.ID_BASE + "api/objects.json#/$defs/query_tree"}, registry=contracts.Contracts.load().registry
)
"""The schema of the hub's tree (`query_tree` of `contracts/api/objects.json`)."""


@pytest.fixture
def scene(desk: Desk) -> Desk:
    """The rows of the vector file in the test hub, at the time of the file."""
    found = query_scene.build(desk, EVALUATE["scene"])
    hub_rows = query_scene.placeholders(desk, [query_scene.carried(row) for row in found])
    assert hub_rows == [item["row"] for item in EVALUATE["rows"]]
    query_scene.at(desk, EVALUATE["reader"]["now"])
    return desk


def _listed(desk: Desk, tree: dict[str, Any], zone: str, **more: str) -> dict[str, Any]:
    params = {"query": json.dumps(query_scene.real(desk, tree)), "tz": zone, **more}
    response = desk.scene.writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params=params)
    assert response.status_code == 200, (tree, response.text)
    return dict(response.json())


def test_the_vector_cases_name_what_they_are() -> None:
    assert len(EVALUATE["cases"]) > 150
    assert any(case["hub"] and not case["client"] for case in EVALUATE["cases"])
    assert any(not case["hub"] for case in EVALUATE["cases"])
    assert {case["tz"] for case in EVALUATE["cases"]} >= {"UTC", "Europe/Zurich", "America/New_York"}
    assert EVALUATE["reader"]["user"] == query_scene.U1


def test_the_hub_selects_the_rows_of_every_hub_case(scene: Desk) -> None:
    """The list and the counters of the hub select exactly the rows the clients select from the file's rows."""
    checked = 0
    for case in EVALUATE["cases"]:
        if not case["hub"]:
            continue
        tree = {"where": case["where"]}
        listed = _listed(scene, tree, case["tz"], limit="200")
        assert sorted(TASKS.index(row["task_id"]) for row in listed["tasks"]) == case["matches"], case["text"]
        params = {"query": json.dumps(query_scene.real(scene, tree)), "tz": case["tz"]}
        counted = scene.scene.writer.browser.get(f"/v1/orgs/{scene.org}/tasks/counts", params=params)
        assert counted.status_code == 200, counted.text
        assert counted.json()["total"] == len(case["matches"]), case["text"]
        checked += 1
    assert checked >= 90


def test_the_hub_lists_in_every_hub_order(scene: Desk) -> None:
    """`ORDER BY` over hub fields is the order of the list, also across pages (two rows a page)."""
    checked = 0
    for order in EVALUATE["orders"]:
        if not order["hub"]:
            continue
        tree = {"order": order["order"]}
        found: list[str] = []
        more: dict[str, str] = {}
        while True:
            page = _listed(scene, tree, "UTC", limit="2", **more)
            found += [row["task_id"] for row in page["tasks"]]
            if page["next_before"] is None:
                break
            more = {"before": page["next_before"]}
        assert [TASKS.index(task) for task in found] == order["tasks"], order["text"]
        checked += 1
    assert checked >= 8


def test_the_hub_takes_every_hub_tree_of_the_split_vectors(scene: Desk) -> None:
    """What a client sends after resolving and splitting is a tree of the hub's form."""
    checked = 0
    for case in SPLIT["cases"]:
        if "error" in case or not case["hub"]:
            continue
        assert not list(TREE.iter_errors(case["hub"])), case["text"]
        _listed(scene, case["hub"], "Europe/Zurich", limit="1")
        checked += 1
    assert checked >= 15


def _instant(case: dict[str, Any]) -> datetime:
    zone = ZoneInfo(case["tz"])
    if case["rule"] == "day_start":
        return days.day_start(date.fromisoformat(case["day"]), zone)
    now = datetime.fromisoformat(case["now"])
    if case["rule"] == "shifted":
        duration = days.parse_duration(case["duration"])
        assert duration is not None
        return days.shifted(now, zone, duration)
    return (days.start_of if case["rule"] == "start_of" else days.end_of)(case["unit"], now, zone)


def test_the_rule_of_days_follows_the_shared_vectors() -> None:
    assert {case["rule"] for case in DAYS["cases"]} == {"day_start", "shifted", "start_of", "end_of"}
    for case in DAYS["cases"]:
        assert format_time(_instant(case)) == case["instant"], case


# --- the values at their edges: what is accepted where it enters can be computed everywhere after ---


@pytest.fixture
def unlimited(monkeypatch: pytest.MonkeyPatch) -> None:
    """No rate limit: the tests below send thousands of requests of one session while the hub's clock stands."""
    monkeypatch.setattr(limits.RateLimiter, "hit", lambda _self, _kind, _identity: None)


def _taken(tree: dict[str, Any]) -> bool:
    """Whether the hub's check takes the tree; any exception but its own refusal fails the test that asked."""
    try:
        query.parse(json.dumps(tree))
    except HubError:
        return False
    return True


def _zone_taken(name: str) -> bool:
    try:
        days.zone_of(name)
    except HubError:
        return False
    return True


def test_the_hub_takes_the_values_the_shared_vectors_say() -> None:
    """`values.json`: every value at an edge is taken or refused by the hub's check exactly as the file says, which
    the agent tool's resolver is tested against as well - both accept the same values."""

    def clause(field: str, value: Any) -> dict[str, Any]:
        return {"where": {"field": field, "op": "=", "value": value}}

    for row in VALUES["instants"]:
        assert _taken(clause("created", row["text"])) is row["ok"], row
        assert (days.parse_instant(row["text"]) is not None) is row["ok"], row
    for row in VALUES["days"]:
        assert _taken(clause("created", row["text"])) is row["ok"], row
    for row in VALUES["durations"]:
        assert _taken(clause("created", {"duration": row["text"]})) is row["ok"], row
        assert _taken(clause("created", {"fn": "endOfWeek", "args": [{"duration": row["text"]}]})) is row["ok"], row
    for row in VALUES["integers"]:
        assert _taken(clause("number", row["value"])) is row["ok"], row
    for row in VALUES["task_numbers"]:
        assert _taken(clause("task", {"number": row["value"]})) is row["ok"], row
    for row in VALUES["zones"]:
        assert _zone_taken(row["name"]) is row["ok"], row
    assert sum(row["ok"] for row in VALUES["zones"]) >= 15
    assert sum(not row["ok"] for row in VALUES["zones"]) >= 20
    assert {row["ok"] for key in ("instants", "days", "durations", "integers") for row in VALUES[key]} == {True, False}


def test_a_value_the_hub_takes_runs_through_the_statement_at_its_edges(
    scene: Desk, caplog: pytest.LogCaptureFixture, unlimited: None
) -> None:
    """Every accepted value of `values.json`, with every operator its field takes and in zones at both ends of the
    offsets, is a request the hub answers `200` on the list and on the counters; every refused one is `400` at the
    value's pointer - never a failure of the route, and nothing is logged as an error. Among them the last instant
    of the calendar, which has no end of its millisecond."""
    writer = scene.scene.writer
    paths = (f"/v1/workgroups/{scene.wg}/tasks", f"/v1/orgs/{scene.org}/tasks/counts")
    zones = ("UTC", "Pacific/Kiritimati", "Etc/GMT+12", "America/St_Johns", "Asia/Kolkata")
    moved = [({"duration": row["text"]}, row["ok"]) for row in VALUES["durations"]]
    values: list[tuple[str, Any, bool]] = [
        *(("created", row["text"], row["ok"]) for row in VALUES["instants"]),
        *(("closed", row["text"], row["ok"]) for row in VALUES["days"]),
        *(("updated", duration, ok) for duration, ok in moved),
        *(("closed", {"fn": "endOfWeek", "args": [duration]}, ok) for duration, ok in moved),
        *(("created", {"fn": "startOfWeek", "args": [duration]}, ok) for duration, ok in moved),
        *(("number", row["value"], row["ok"]) for row in VALUES["integers"]),
        *(("task", {"number": row["value"]}, row["ok"]) for row in VALUES["task_numbers"]),
    ]
    caplog.set_level(logging.WARNING)
    answered = refused = 0
    for index, (field, value, ok) in enumerate(values):
        for op in ("=", "!=", "<", "<=", ">", ">=") if field != "task" else ("=", "!="):
            tree = {"where": {"field": field, "op": op, "value": value}}
            params = {"query": json.dumps(tree), "tz": zones[(index + len(op)) % len(zones)]}
            for path in paths:
                response = writer.browser.get(path, params=params, extensions={"contract": False})
                if ok:
                    assert response.status_code == 200, (tree, params["tz"], response.text)
                    answered += 1
                else:
                    assert response.status_code == 400, (tree, response.text)
                    body = response.json()
                    assert body["error"] == "request_invalid", tree
                    assert body["detail"]["pointers"][0].startswith("/query/where/value"), (tree, body)
                    refused += 1
    # a list function with the largest number of a handle, and every list at its bound
    linked = {"where": {"field": "task", "op": "in", "list": {"fn": "linkedTasks", "args": [{"number": 2**53 - 1}]}}}
    many = {"where": {"field": "number", "op": "in", "values": [2**53 - 1, -(2**53 - 1), *range(98)]}}
    for tree in (linked, many):
        for path in paths:
            assert writer.browser.get(path, params={"query": json.dumps(tree)}).status_code == 200
    assert answered > 400
    assert refused > 400
    assert [record for record in caplog.records if record.levelno >= logging.ERROR] == []


# --- across the stages: text -> resolver -> splitter -> hub tree -> statement on PostgreSQL, and the evaluator ---

P_TIME = (
    "2026-11-21", "2026-11-20", "1900-01-01", "2999-12-31", "1899-12-31", "3000-01-01", "0001-01-01", "9999-12-31",
    "2024-02-29", "2026-02-29", "2026-02-28", "2026-03-29", "2026-10-25", "2026-12-31", "2027-01-01",
    '"2026-11-21T12:00:00.000Z"', '"2026-11-21T12:00:00.123Z"', '"2026-11-20T23:30:00.000Z"',
    '"1900-01-01T00:00:00.000Z"', '"2999-12-31T23:59:59.999Z"', '"9999-12-31T23:59:59.999Z"',
    '"0001-01-01T00:00:00.000Z"', '"2026-02-31T00:00:00.000Z"', '"2026-03-29T01:30:00.000Z"',
    '"1899-12-31T23:59:59.999Z"', '"3000-01-01T00:00:00.000Z"', '"2026-11-21"',
    "-7d", "+1w", "0d", "-1h", "+30m", "-99999w", "+99999w", "-99999d", "+99999d", "99999h", "-99999m", "100000d",
    "now()", "now(-99999w)", "now(+99999w)", "startOfDay()", "endOfDay()", "startOfWeek()", "endOfWeek()",
    "startOfDay(-1d)", "endOfDay(+99999d)", "startOfWeek(-99999w)", "endOfWeek(+99999w)", "endOfDay(100000d)", "x",
)  # fmt: skip
P_NUMBER = (
    "0", "1", "-1", "3", "8", "2147483647", "2147483648", "-2147483649", "9007199254740991", "9007199254740992",
    "-9007199254740991", "9223372036854775808", "10000000000000000000000000000", "1.5", "#1", "#0", "#3", "x",
    "#9007199254740991", "#9007199254740992",
)  # fmt: skip
P_TASK = (
    "#1",
    "#8",
    "#0",
    "#9007199254740991",
    "#9007199254740992",
    TASKS[0],
    TASKS[5],
    "0193a000-0000-7000-8000-00000000ffff",
    "x",
)
P_LINKED = (
    "linkedTasks(#1)",
    "linkedTasks(#6, blocks)",
    "linkedTasks(#9007199254740991)",
    "linkedTasks(#0)",
    "linkedTasks()",
)
P_PERSON = ("Ada", "bob", "currentUser()", "nobody", query_scene.U1, "now()")
P_TEXT = (
    '"login"',
    "x",
    '""',
    '"%"',
    '"_"',
    '"\\\\"',
    '"a\\"b"',
    '"\U0001f600"',
    "2026-11-21",
    "#1",
    "-7d",
    "5",
    '"' + "y" * 300 + '"',
)
P_CUSTOM = ('cf["Ref"]', 'cf["Phase"]', 'cf["Tags"]', 'cf["Active"]', 'cf["Nope"]')
P_FIELDS: tuple[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = (
    (("created", "updated", "closed", "activity"), ("=", "!=", "<", "<=", ">", ">="), P_TIME),
    (("number",), ("=", "!=", "<", "<=", ">", ">=", "IN", "NOT IN"), P_NUMBER),
    (("task",), ("=", "!=", "IN", "NOT IN"), P_TASK),
    (("status",), ("=", "!=", "IN", "NOT IN"), ("todo", "inProgress", "COMPLETED", "nope", "5")),
    (("priority", "urgency"), ("=", "!=", "<", "<=", ">", ">=", "IN"), ("low", "normal", "high", "urgent", "x")),
    (("state",), ("=", "!=", "IN"), ("idle", "closed", "working", "x")),
    (("overview", "situation"), ("=", "!=", "IN"), ("no_agent", "todo", "person", "x")),
    (("assignee", "reporter", "owner"), ("=", "!=", "IN", "NOT IN"), P_PERSON),
    (("topic", "project", "workgroup"), ("=", "!=", "IN"), ("Security", "ops", "Research", "x", query_scene.WG)),
    (("title", "summary", "description", "text", "repository", "github_org"), ("~", "!~", "=", "!=", "IN"), P_TEXT),
    (("label",), ("=", "!=", "IN", "NOT IN"), ("security", "ops", "TWIN", "x")),
    (('cf["Score"]',), ("=", "!=", "<", ">=", "IN"), P_NUMBER),
    (('cf["Due"]',), ("=", "!=", "<", ">="), P_TIME),
    (P_CUSTOM, ("=", "!=", "~"), ("Fix", "red", "yes", "SEC", "x")),
)  # fmt: skip
P_ORDER = ("number", "priority", "created", "updated", "closed", "title", 'cf["Score"]', 'cf["Due"]', "status", "x")
P_ZONE = (
    "UTC",
    "Europe/Zurich",
    "America/New_York",
    "Pacific/Kiritimati",
    "Etc/GMT+12",
    "Asia/Kolkata",
    "America/St_Johns",
)


def _random_clause(random: Random) -> str:
    names, ops, pool = random.choice(P_FIELDS)
    name = random.choice(names)
    choice = random.random()
    if choice < 0.08:
        return f"{name} IS {random.choice(('', 'NOT '))}EMPTY"
    if name == "task" and choice < 0.3:
        return f"task {random.choice(('IN', 'NOT IN'))} {random.choice(P_LINKED)}"
    op = random.choice(ops)
    if op.endswith("IN"):
        return f"{name} {op} ({', '.join(random.choice(pool) for _value in range(random.randint(1, 3)))})"
    return f"{name} {op} {random.choice(pool)}"


def _random_query(random: Random) -> str:
    text = _random_clause(random)
    for _more in range(random.choice((0, 0, 1, 1, 2))):
        text = (
            f"{random.choice(('NOT ', '', ''))}({text}) {random.choice(('AND', 'AND', 'OR'))} {_random_clause(random)}"
        )
    if random.random() < 0.25:
        fields = random.sample(P_ORDER, random.randint(1, 2))
        text += " ORDER BY " + ", ".join(f"{name} {random.choice(('ASC', 'DESC', ''))}".strip() for name in fields)
    return text


def _client_plan(text: str, names: queryplan.Names) -> tuple[dict[str, Any], queryplan.Plan] | None:
    """The resolved tree and the plan of a text, None for the parser's or the resolver's own refusal; any other
    exception is not caught here and fails the test that asked."""
    try:
        resolved = queryplan.resolve(taskquery.parse(text), names)
        return resolved, queryplan.split(resolved)
    except (taskquery.QueryError, queryplan.PlanError):
        return None


def test_what_a_client_accepts_runs_through_the_hub_and_the_evaluator(
    scene: Desk, caplog: pytest.LogCaptureFixture, unlimited: None
) -> None:
    """A property over the stages, with a fixed seed: 3000 queries are built from the grammar, their values drawn
    from the edges - the ends of the calendar and of a query's years, month ends and leap days, clock changes, the
    largest durations, the limits of the integers, the bounds of a handle, texts of any character. For each:

    - the client's parser, resolver and splitter answer a plan or their own refusal;
    - the hub part of an accepted plan is a tree of the contract's form that the hub takes, and its statement runs
      on PostgreSQL: the list and the counters answer `200`, in zones at both ends of the offsets;
    - the client's evaluator applies the client part and the order to the rows without a failure;
    - a condition over hub fields alone selects the same rows at the hub as the client's evaluator selects from the
      rows the hub answers - also at the edges.

    Nothing is logged as an error by the hub."""
    random = Random(906)
    names = queryplan.Names(EVALUATE["names"]["tables"], EVALUATE["names"]["fields"])
    rows = EVALUATE["rows"]
    now = datetime.fromisoformat(EVALUATE["reader"]["now"])
    writer = scene.scene.writer
    caplog.set_level(logging.WARNING)
    plans = refusals = compared = hub_parts = 0
    for round_ in range(3000):
        text, zone = _random_query(random), random.choice(P_ZONE)
        found = _client_plan(text, names)
        if found is None:
            refusals += 1
            continue
        resolved, plan = found
        plans += 1
        reader = queryplan.Reader(query_scene.U1, now, ZoneInfo(zone))
        kept = [item for item in rows if queryplan.matches(plan.client, item, reader)]
        order = plan.client_order or plan.hub.get("order") or []
        assert len(queryplan.sort_rows(kept, order)) == len(kept), text
        if not plan.hub:
            continue
        hub_parts += 1
        assert not list(TREE.iter_errors(plan.hub)), text
        listed = _listed(scene, plan.hub, zone, limit="200")
        if round_ % 4 == 0:
            counted = {key: value for key, value in plan.hub.items() if key != "order"}
            params = {"query": json.dumps(query_scene.real(scene, counted)), "tz": zone}
            answer = writer.browser.get(f"/v1/orgs/{scene.org}/tasks/counts", params=params)
            assert answer.status_code == 200, (text, answer.text)
            assert answer.json()["total"] == len(listed["tasks"]), text
        where = resolved["where"]
        if (
            plan.client is None
            and where is not None
            and all(queryplan._carried(leaf) for leaf in queryplan._leaves(where))
        ):
            # the hub over its tables and the client over the rows: the same tasks
            selected = sorted(TASKS.index(row["task_id"]) for row in listed["tasks"])
            assert selected == [index for index, item in enumerate(rows) if queryplan.matches(where, item, reader)], (
                text,
                zone,
            )
            compared += 1
    assert plans > 700, plans
    assert refusals > 700, refusals
    assert hub_parts > 500, hub_parts
    assert compared > 250, compared
    assert [record for record in caplog.records if record.levelno >= logging.ERROR] == []


def test_the_registry_is_the_hub_part_of_the_field_lists() -> None:
    """The contract file every parser reads says of the hub's fields and functions what the hub's registry says."""
    stated = json.loads((contracts.CONTRACTS / "query" / "fields.json").read_text(encoding="utf-8"))
    query.configure()
    assert query.described() == stated["hub"]
    # a field a list is ordered by or a count grouped by is in the rows, so a client can do the same with its scan
    for entry in stated["hub"]["fields"]:
        assert entry["row"] is not None or not (entry["order"] or entry["group"]), entry["name"]
