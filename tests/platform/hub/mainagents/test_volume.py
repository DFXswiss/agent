"""U-HUB-mainagents (volume, E-02/E-19): 3 000 open and 12 000 closed tasks of 150 people in 50 workgroups, each open
task with 4 subagents (2 of them running), read page by page - the people of the caller complete and in order without
duplicates, their counters equal to the stored records, a person's main agents complete and newest first, and the
plans of both reads use a partial index of the open tasks: `task_open_owner`
(ADR-095 section 5; KOR-52) or, for the reads of the other people, `task_wg_open`. The test marked `timing` does the
same with 6 000 open tasks of 300 people (`LARGE`) and holds each page to a generous time bound.

The seed is vacuumed and analyzed before the reads (for the measurement by `tests/platform/hub/quiet.py`,
CONTRIBUTING), so the plans are judged on fresh statistics, as production's analyzed tables give them. Production keeps
every closed task (E-66), so most of an organization's tasks are closed; the seeds hold four closed tasks for every open
one, or two in `LARGE`. With fewer closed tasks the reads of the other people need so large a share of the table that
a sequential scan is the cheaper plan on fresh statistics: with 6 000 open and 3 000 closed tasks the planner chose one
for `OTHERS` and `OTHERS_AFTER` (4.9 and 4.6 ms against 8.9 and 3.3 ms through the index on the stale statistics of the
seed), with 6 000 closed ones it still did, from 9 000 on it took `task_open_owner` for all four reads (measured on a
4-core work VM, PostgreSQL 16).

Since #2892 `task_wg_open` holds the open tasks by workgroup. For `OTHERS` and `OTHERS_AFTER` the planner's costs of the
two indexes lie 4 % apart, so either may win: a page took 1.3 ms by `task_open_owner` and 2.8 ms by `task_wg_open`
(1-core work VM, PostgreSQL 16.16). Neither reads a closed task, which is what the plans are judged for."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.mainagents import read
from tests.platform.hub import statement_budget
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.quiet import quiet


@dataclass(frozen=True)
class Size:
    """The seed: open and closed tasks, their people with 20 open tasks each - more than one page of `read.LIST_MAX` -,
    and the session events of each open task of the busy person, whose name event lies far behind them."""

    open: int
    closed: int
    people: int
    events: int


SMALL = Size(open=3000, closed=12000, people=150, events=200)
LARGE = Size(open=6000, closed=12000, people=300, events=1000)
"""For the measurement marked `timing`, with the smallest production-like share of closed tasks measured with a margin
(module docstring)."""
PAGE_SECONDS = 5.0
"""Generous: the work device runs other suites in parallel; a page takes milliseconds on an idle machine."""
SEEDED = ("hub.wg", "hub.wg_access", "hub.task", "hub.session", "hub.task_attention", "hub.event")
"""The tables `_estate` fills, vacuumed and analyzed before the first read."""
WORKGROUPS = 50
CHILDREN = 4
INDEX = "task_open_owner"
OPEN_INDEXES = (INDEX, "task_wg_open")
"""The partial indexes of the open tasks; the reads of the other people may take either (module docstring)."""
NAME_INDEX = "event_task_agent_name"
CATEGORIES = ("needs_decision", "blocked", "working", "done")

V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
"""A random UUID with the version digit of a UUIDv7 (the contracts accept only those IDs)."""
_TASKS = """
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)
SELECT {V7}, %(org)s, (%(wgs)s::uuid[])[1 + (i + i / %(people)s) %% %(groups)s],
  (%(owners)s::uuid[])[1 + i %% %(people)s],
  CASE WHEN i < %(open)s THEN 'working' ELSE 'closed' END,
  %(now)s - i * interval '1 second', %(now)s - i * interval '1 second', %(now)s - (i %% 997) * interval '1 second',
  CASE WHEN i >= %(open)s THEN %(now)s END
FROM generate_series(0, %(last)s) i
""".replace("{V7}", V7)
_MAIN = """
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)
SELECT {V7}, t.id, t.org_id, t.wg_id, t.owner_id, 0, 'working', t.created_at
FROM hub.task t WHERE t.org_id = %(org)s AND t.state <> 'closed'
""".replace("{V7}", V7)
_CHILDREN = """
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, created_at)
SELECT {V7}, p.task_id, p.org_id, p.wg_id, p.owner_id, p.id, 1, CASE WHEN c <= 2 THEN 'working' ELSE 'stopped' END,
  p.created_at + c * interval '1 millisecond'
FROM hub.session p CROSS JOIN generate_series(1, %(count)s) c WHERE p.org_id = %(org)s AND p.depth = 0
""".replace("{V7}", V7)
_RECORDS = """
INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,
  subagents_active, updated_at)
SELECT t.id, t.org_id, t.wg_id, t.owner_id, (%(categories)s::text[])[1 + abs(hashtext(t.id::text)) %% 4], 'working',
  t.last_activity_at, 1, %(count)s, 2, t.last_activity_at
FROM hub.task t WHERE t.org_id = %(org)s AND t.state <> 'closed'
"""


_EVENTS = """
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind, kind, ref,
  epoch, ts, lh, header_text, ct, sig, size, received_at)
SELECT t.wg_id, row_number() OVER (PARTITION BY t.wg_id ORDER BY t.id, e) + 1000000, {V7}, 'wg', t.org_id, t.wg_id,
  t.id, t.owner_id, 'user', CASE WHEN e = 0 THEN 'task.agent_name' ELSE 'session.output' END, '', 1, %(now)s, 0, '{}',
  '\\x00'::bytea, decode(repeat('00', 64), 'hex'), 1, %(now)s
FROM hub.task t CROSS JOIN generate_series(0, %(events)s) e
WHERE t.org_id = %(org)s AND t.owner_id = %(busy)s AND t.state <> 'closed'
""".replace("{V7}", V7)


def _estate(situation: Situation, size: Size) -> tuple[list[str], list[str]]:
    """The workgroups (every other one read by `reader`) and the people; `reader` is the first of them. Each person's
    open tasks lie in 20 consecutive workgroups, so half of them are readable."""
    scene, desk = situation.scene, situation.desk
    wgs = [new_id() for _ in range(WORKGROUPS)]
    owners = [scene.reader.id, *(new_id() for _ in range(size.people - 1))]
    with situation.hub.pool.connection() as connection, connection.transaction():
        for index, wg in enumerate(wgs):
            connection.execute(
                "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", (wg, desk.org)
            )
            if index % 2 == 0:
                connection.execute(
                    "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'read', 0)",
                    (wg, scene.reader.id),
                )
        values: dict[str, Any] = {
            "org": desk.org,
            "wgs": wgs,
            "groups": WORKGROUPS,
            "owners": owners,
            "people": size.people,
            "open": size.open,
            "now": situation.hub.clock() - timedelta(seconds=1),
            "last": size.open + size.closed - 1,
            "count": CHILDREN,
            "categories": list(CATEGORIES),
        }
        connection.execute(_TASKS, values)
        connection.execute(_MAIN, values)
        connection.execute(_CHILDREN, values)
        connection.execute(_RECORDS, values)
        connection.execute(_EVENTS, {**values, "busy": owners[2], "events": size.events})
        connection.execute(
            "ANALYZE hub.task, hub.session, hub.task_attention, hub.event"
        )  # what autovacuum does after a load
    return wgs, owners


def _page(actor: Actor, path: str, params: dict[str, str]) -> dict[str, Any]:
    response = actor.browser.get(path, params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _timed(actor: Actor, path: str, params: dict[str, str]) -> dict[str, Any]:
    started = time.monotonic()
    body = _page(actor, path, params)
    assert time.monotonic() - started < PAGE_SECONDS
    return body


def _expected(situation: Situation, wgs: list[str]) -> list[dict[str, Any]]:
    rows = situation.desk.rows(
        "SELECT t.owner_id::text, count(*), count(*) FILTER (WHERE a.category = 'needs_decision'),"
        " count(*) FILTER (WHERE a.category = 'blocked'), count(*) FILTER (WHERE a.category = 'working'),"
        " sum(a.subagents_active), count(*) FILTER (WHERE a.category = 'pending'),"
        " count(*) FILTER (WHERE a.category = 'unknown') FROM hub.task t JOIN hub.task_attention a ON a.task_id = t.id"
        " WHERE t.state <> 'closed' AND t.wg_id = ANY(%s::uuid[]) GROUP BY t.owner_id",
        wgs,
    )
    return [dict(zip(read.PERSON_FIELDS, (row[0], *map(int, row[1:])), strict=True)) for row in rows]


def _plan(situation: Situation, statement: str, params: Any) -> str:
    with situation.hub.pool.connection() as connection:
        found = connection.execute(f"EXPLAIN {statement}", params).fetchall()
    return "\n".join(str(row[0]) for row in found)


def _load(situation: Situation, size: Size) -> tuple[list[str], list[str]]:
    """`_estate` before the test's call as marked fixture setup (`tests/platform/hub/statement_budget.py`): its bulk
    inserts are the test's own SQL, reported with the test, not hub work."""
    with statement_budget.fixture_setup("estate"):
        return _estate(situation, size)


@pytest.fixture
def estate(situation: Situation, migrated_db: HubDatabase) -> tuple[list[str], list[str]]:
    """The seed of the test of every run: fresh statistics for the plans, and no wait for autovacuum, whose deadline
    (`tests/platform/hub/quiet.py`) serves a measurement alone."""
    found = _load(situation, SMALL)
    with migrated_db.admin() as admin:
        admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {', '.join(SEEDED)}")
    return found


@pytest.fixture
def large_estate(situation: Situation, migrated_db: HubDatabase) -> tuple[list[str], list[str]]:
    found = _load(situation, LARGE)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the timed reads; fresh statistics
    return found


Page = Callable[[Actor, str, dict[str, str]], dict[str, Any]]
"""How a page is read: `_page`, or `_timed` within the bound."""


def test_many_people_with_thousands_of_main_agents(situation: Situation, estate: tuple[list[str], list[str]]) -> None:
    _complete_and_by_index(situation, estate, SMALL, _page)


@pytest.mark.timing
def test_hundreds_of_people_with_thousands_of_main_agents(
    situation: Situation, large_estate: tuple[list[str], list[str]]
) -> None:
    _complete_and_by_index(situation, large_estate, LARGE, _timed)


def _by_index(situation: Situation, owners: list[str]) -> None:
    """Both reads use a partial index of the open tasks."""
    reader, org = situation.scene.reader, situation.desk.org
    with situation.hub.pool.connection() as connection:
        values = read.people_values(connection, UUID(org), UUID(reader.id), UUID(owners[1]))
        statement, arguments = read.main_agents_query(
            connection, UUID(org), UUID(reader.id), owner=UUID(owners[2]), before=None, limit=read.LIST_MAX
        )
    for condition, indexes in ((read.OWN, (INDEX,)), (read.OTHERS, OPEN_INDEXES), (read.OTHERS_AFTER, OPEN_INDEXES)):
        plan = _plan(situation, read.people_statement(condition), {**values, "limit": read.LIST_MAX + 1})
        assert any(index in plan for index in indexes), plan
    plan = _plan(situation, statement, arguments)
    assert INDEX in plan, plan
    # the name of a task is found by the task, without walking its event history or the names of every task
    lines = plan.splitlines()
    probes = [lines[place + 1] for place, line in enumerate(lines[:-1]) if NAME_INDEX in line]
    assert probes, plan
    assert all("Index Cond: (task_id = " in line for line in probes), plan


def _complete_and_by_index(situation: Situation, estate: tuple[list[str], list[str]], size: Size, page: Page) -> None:
    """Every page of both reads and their plans, as the module docstring says."""
    wgs, owners = estate
    reader, org = situation.scene.reader, situation.desk.org
    readable = wgs[::2]
    expected = _expected(situation, readable)
    mine = next(row for row in expected if row["owner_id"] == reader.id)
    ordered = [mine, *sorted((row for row in expected if row is not mine), key=lambda row: row["owner_id"])]
    found: list[dict[str, Any]] = []
    query = {"limit": str(read.LIST_MAX)}
    while True:
        body = page(reader, f"/v1/orgs/{org}/people/agents", query)
        assert len(body["people"]) <= read.LIST_MAX
        found.extend(body["people"])
        if body["next_after"] is None:
            break
        assert len(body["people"]) == read.LIST_MAX
        query["after"] = body["next_after"]
    assert found == ordered
    assert len(found) == size.people  # every person has open tasks in the readable half
    assert sum(row["agents"] for row in found) == size.open // 2
    assert sum(row["subagents_active"] for row in found) == size.open // 2 * 2
    # the main agents of the caller and of another person, page by page
    for owner in (reader.id, owners[-1]):
        items: list[dict[str, Any]] = []
        params = {"owner": owner, "limit": "7"}
        while True:
            body = page(reader, f"/v1/orgs/{org}/main-agents", params)
            items.extend(body["items"])
            if body["next_before"] is None:
                break
            params["before"] = body["next_before"]
        keys = [(item["task"]["last_activity_at"], item["task"]["task_id"]) for item in items]
        assert keys == sorted(keys, reverse=True)
        assert len(set(keys)) == len(keys)
        assert {item["task"]["wg_id"] for item in items} <= set(readable)
        listed = next(row for row in found if row["owner_id"] == owner)
        assert len(items) == listed["agents"]
        assert all(item["attention"] is not None for item in items)
    _by_index(situation, owners)
    # the busy person's main agents name their (oldest) name event
    busy = page(reader, f"/v1/orgs/{org}/main-agents", {"owner": owners[2], "limit": str(read.LIST_MAX)})
    names = situation.desk.rows(
        "SELECT task_id::text, id::text FROM hub.event WHERE kind = 'task.agent_name' AND task_id = ANY(%s::uuid[])",
        [item["task"]["task_id"] for item in busy["items"]],
    )
    assert busy["items"]
    assert {item["task"]["task_id"]: item["task"]["name_event_id"] for item in busy["items"]} == dict(names)
