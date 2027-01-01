"""U-HUB-attention (timing of the list, ADR-1191 sections 2 and 6): `GET /v1/orgs/{org}/attention` answers within the
maximum in every single call at a volume like production's, for a reader of `READABLE` workgroups, and its statement
reads the tasks of the page alone.

Until #2832 the statement joined every record of the category with its task before it cut the page, so it scanned
`hub.task` of the whole platform for ten rows (inventory V-PR2832). The page is now chosen from the attention records;
the plans of the hub's own statement hold that for a list in each order and one of two categories (`PLANNED`), with the
planner's custom plan and its generic plan, which a statement prepared by the pool may run.

Measured (`QUERIES`): every category, overview and situation, and five lists with `mine`, `since` or both; each with 10
and with 100 rows, the first page, which counts the list up to its bound (`read.TOTAL_MAX`), and the second. Beside
these full pages the ones that end early: the last page of every category, with `LAST` records left, and the lists
`mine` of a member of as many workgroups who owns `FEW_OWN` of the tasks, all closed (`FEW`): the page is never full,
so the statement reads every record of the category. So does the reader's own list of one situation in `SINCE`
(`SHORT`). Every request the test sends stays below the bound, also the first of each list and the `WARM` ones the
printed figures leave out (`Timer.over`).

Volume (synthetic): `TASKS` tasks in the scene's organization over `WORKGROUPS` workgroups, half of them in the first
one, of which the reader reads `READABLE`, and as many tasks in another organization; each with a main session and an
attention record, every third with a link and those of `LINKED` with `LINKS` links. Every seventh task is the reader's
own and every task captured for a person is captured for the reader, so `mine` has more than one page too.
"""

from __future__ import annotations

from datetime import timedelta
from functools import partial
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.attention import read
from agent_hub.attention.derive import ASCENDING, CATEGORIES, OVERVIEW
from agent_hub.crypto.encoding import format_time
from agent_hub.device.tasks import encode_cursor
from agent_hub.http import limits
from tests.platform.hub import statement_budget
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.auth.test_approval_passkeys_timing import BOUND_SECONDS, Bench, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.quiet import quiet

TASKS = 40_000
WORKGROUPS = 450
READABLE = 400
LINKS = 1_000
LINKED = (3, 9, 12, 18, 27, TASKS - 4)
"""The tasks with `LINKS` links, by their place in the seed (1: the newest): on the first page of `done`, `working`,
`pending`, `blocked`, `unknown` and, longest waiting first, `needs_decision`."""
CALLS, WARM = 15, 3
ROWS = 11
"""The rows a page of 10 asks for: one more tells whether a page follows."""
SEEDED = ("hub.wg_access", "hub.task", "hub.session", "hub.pr_link", "hub.task_attention")
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
"""A random UUID with the version digit of a UUIDv7 (the contracts accept only those IDs)."""
_VOLUME = f"""
CREATE TEMP TABLE seed AS SELECT i, {V7} AS id, k.org,
  k.wgs[1 + CASE WHEN i %% 2 = 0 THEN 0 ELSE (i / 2) %% cardinality(k.wgs) END] AS wg,
  %(now)s - i * interval '97 seconds' AS at,
  (ARRAY['closed','closed','idle','working','pending','idle','failed','closed','idle','unknown'])[1 + (i / 3) %% 10]
    AS state,
  CASE WHEN i %% 3000 = 1 THEN %(few)s::uuid WHEN i %% 7 = 0 THEN %(reader)s::uuid ELSE %(writer)s::uuid END AS owner
FROM generate_series(1, %(tasks)s) i, (VALUES (%(org)s::uuid, %(wgs)s::uuid[]), (%(other)s::uuid, %(others)s::uuid[]))
  AS k(org, wgs);
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at, number,
  status, status_at, rank)
SELECT id, org, wg, owner, state, at, at, at, CASE WHEN state = 'closed' THEN at END, 1000000 + i,
  CASE WHEN state = 'closed' THEN 'completed' ELSE 'inProgress' END, at, 'a' || lpad(i::text, 8, '0') || '1' FROM seed;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)
SELECT {V7}, id, org, wg, owner, 0, CASE state WHEN 'closed' THEN 'stopped' WHEN 'pending' THEN 'requested'
  WHEN 'unknown' THEN 'working' ELSE state END, at FROM seed;
INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, ref_kind, ref_id, since, seq,
  subagents_total, subagents_active, updated_at)
SELECT id, org, wg, owner,
  CASE state WHEN 'closed' THEN 'done' WHEN 'working' THEN 'working' WHEN 'failed' THEN 'blocked'
    WHEN 'pending' THEN 'pending' WHEN 'unknown' THEN 'unknown'
    ELSE CASE WHEN i %% 2 = 0 THEN 'needs_decision' ELSE 'done' END END,
  reason, CASE WHEN reason = 'assigned' THEN 'user' END, CASE WHEN reason = 'assigned' THEN %(reader)s::uuid END,
  at, 1, 0, 0, at
FROM seed CROSS JOIN LATERAL (SELECT CASE state WHEN 'closed' THEN 'closed' WHEN 'working' THEN 'working'
  WHEN 'pending' THEN 'queued' WHEN 'unknown' THEN 'device_silent'
  WHEN 'failed' THEN (ARRAY['session_failed','quota_wait'])[1 + (i / 2) %% 2]
  ELSE CASE WHEN i %% 2 = 0 THEN (ARRAY['question','assigned','merge','credit_empty'])[1 + (i / 2) %% 4]
    ELSE (ARRAY['idle','unstarted','pull_draft'])[1 + (i / 2) %% 3] END END AS reason) why;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at)
SELECT wg, 1, rpad(md5(id::text || n), 42, 'x') || 'A', id, owner, at
FROM seed CROSS JOIN LATERAL generate_series(1, CASE WHEN i = ANY(%(linked)s::int[]) THEN %(links)s ELSE 1 END) n
WHERE i %% 3 = 0
"""
SINCE = timedelta(days=7)
QUERIES: dict[str, dict[str, str]] = {
    **{f"category {name}": {"category": name} for name in CATEGORIES},
    **{f"overview {name}": {"overview": name} for name in OVERVIEW},
    **{f"situation {name}": {"situation": name} for name in read.LIST_SITUATIONS},
    "needs_decision mine": {"category": "needs_decision", "mine": "1"},
    "no_agent mine": {"overview": "no_agent", "mine": "1"},
    "closed mine": {"situation": "closed", "mine": "1"},
    "done since": {"category": "done", "since": "SINCE"},
    "closed mine since": {"situation": "closed", "mine": "1", "since": "SINCE"},
}
"""The measured lists; the value of `since` is the time `SINCE` before the hub's clock."""
LAST = 5
FEW_OWN = 14
FEW: dict[str, tuple[dict[str, str], int]] = {
    "done": ({"category": "done"}, FEW_OWN),
    "needs_decision": ({"category": "needs_decision"}, 0),
    "no_agent": ({"overview": "no_agent"}, 0),
}
"""The lists `mine` of the member with few tasks and how many tasks each holds."""
SHORT = {"situation": "pull", "mine": "1", "since": "SINCE"}
"""A list with three filters whose first page holds all of it, more than `ROWS` and less than 100 records."""
PLANNED: tuple[dict[str, str | None], ...] = (
    {"category": "needs_decision"},
    {"category": "done"},
    {"category": None, "overview": "no_agent"},
)


@pytest.fixture
def volume(situation: Situation, migrated_db: HubDatabase) -> Situation:
    """The module's volume, seeded as marked fixture setup and quieted before the first measured call."""
    scene, org, other = situation.scene, situation.desk.org, new_id()
    wgs, others = [new_id() for _ in range(WORKGROUPS)], [new_id()]
    values = {
        "now": situation.hub.clock(),
        "tasks": TASKS,
        "links": LINKS,
        "linked": list(LINKED),
        "org": org,
        "wgs": wgs,
        "other": other,
        "others": others,
        "writer": scene.writer.id,
        "reader": scene.reader.id,
        "few": scene.admin.id,
    }
    with statement_budget.fixture_setup("volume"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        # rows of the past, not writes of the hub: no trigger runs for them (as `test_inputs_timing.py`)
        admin.execute("SET LOCAL session_replication_role = replica")
        for name, owned in ((org, wgs), (other, others)):
            admin.execute(
                "INSERT INTO hub.wg (id, org_id, is_default, created_seq)"
                " SELECT id, %s, false, 0 FROM unnest(%s::uuid[]) id",
                (name, owned),
            )
        for person in (scene.reader, scene.admin):
            admin.execute(
                "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)"
                " SELECT id, %s, 'read', 0 FROM unnest(%s::uuid[]) id",
                (person.id, wgs[:READABLE]),
            )
        for statement in _VOLUME.split(";"):
            admin.execute(statement, values)
        admin.execute("DROP TABLE seed")
    quiet(migrated_db, *SEEDED)
    return situation


def _nodes(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Every node of a plan."""
    return [node, *(found for child in node.get("Plans", ()) for found in _nodes(child))]


def _plan(connection: psycopg.Connection[Any], mode: str, statement: str, values: list[Any]) -> list[dict[str, Any]]:
    """The nodes of the executed plan of the statement under `plan_cache_mode = mode`, by `PREPARE` and `EXECUTE`: only
    so the setting decides the plan (not in an `EXPLAIN` with values)."""
    numbered = statement
    for index in range(len(values)):
        numbered = numbered.replace("%s", f"${index + 1}", 1)
    with connection.transaction():
        connection.execute(f"SET LOCAL plan_cache_mode = {mode}")
        connection.execute(f"PREPARE list_page AS {numbered}", prepare=False)
        execute = psycopg.ClientCursor(connection).mogrify(
            f"EXPLAIN (ANALYZE, FORMAT JSON) EXECUTE list_page ({', '.join(['%s'] * len(values))})", values
        )
        [(plan,)] = connection.execute(execute, prepare=False).fetchall()
        connection.execute("DEALLOCATE list_page", prepare=False)
    return _nodes(plan[0]["Plan"])


class _Recorded:
    """A connection that keeps the statement it ran last, with its values."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection
        self.statement = ""
        self.values: list[Any] = []

    def execute(self, statement: str, values: Any) -> Any:
        self.statement, self.values = statement, list(values)
        return self.connection.execute(cast(Any, statement), values)


def _reads_the_page_alone(situation: Situation) -> None:
    """The statement `read.list_attention` runs for the lists of `PLANNED`: no scan of the whole table of the tasks,
    sessions or links, and never more tasks than the page has rows."""
    org, reader = UUID(situation.desk.org), UUID(situation.scene.reader.id)
    with situation.hub.pool.connection() as connection:
        assert len(read.readable_workgroups(connection, org, reader)) >= READABLE
        for asked in PLANNED:
            ran = _Recorded(connection)
            options: dict[str, Any] = {"mine": False, "since": None, "before": None, "limit": ROWS - 1, **asked}
            read.list_attention(cast(Any, ran), org, reader, **options)
            for mode in ("force_custom_plan", "force_generic_plan"):
                nodes = _plan(connection, mode, ran.statement, ran.values)
                assert nodes[0]["Actual Rows"] == ROWS
                scanned = {node["Relation Name"] for node in nodes if node["Node Type"] == "Seq Scan"}
                assert not {"task", "session", "pr_link"} & scanned, (asked, mode, scanned)
                tasks = [node["Actual Rows"] * node["Actual Loops"] for node in nodes if node.get("Alias") == "t"]
                assert tasks, (asked, mode)
                assert max(tasks) <= ROWS, (asked, mode, tasks)


def _near_the_end(situation: Situation, category: str) -> str:
    """The cursor of the reader's list of the category that leaves its last `LAST` records."""
    org, reader = UUID(situation.desk.org), UUID(situation.scene.reader.id)
    backwards = "DESC" if CATEGORIES[category][0] == ASCENDING else "ASC"
    with situation.hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT since, task_id FROM hub.task_attention WHERE org_id = %s AND category = %s AND wg_id = ANY(%s)"
            f" ORDER BY since {backwards}, task_id {backwards} LIMIT 1 OFFSET %s",
            (org, category, read.readable_workgroups(connection, org, reader), LAST),
        ).fetchone()
    assert found is not None
    return encode_cursor(*found)


@pytest.mark.timing
def test_every_list_answers_within_the_maximum_from_the_tasks_of_its_page(
    volume: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, reader, few, org = volume.hub, volume.scene.reader, volume.scene.admin, volume.desk.org
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    timed = Bench(timer)

    def page(params: dict[str, str], actor: Actor = reader) -> dict[str, Any]:
        response = actor.browser.get(f"/v1/orgs/{org}/attention", params=params)
        assert response.status_code == 200, response.text
        return dict(response.json())

    since = format_time(hub.clock() - SINCE)
    for name, params in QUERIES.items():
        for limit in ("10", "100"):
            asked = {**params, "limit": limit, **({"since": since} if "since" in params else {})}
            first = page(asked)
            assert len(first["items"]) == int(limit), name
            assert int(limit) < first["total"] <= read.TOTAL_MAX + 1, name
            assert first["next_before"] is not None, name  # without a cursor the second page would be the first again
            if name.startswith("category"):  # counted to the bound; the task with the many links is on the page
                assert first["total"] == read.TOTAL_MAX + 1, name
                assert max(item["task"]["pr_links"] for item in first["items"]) == LINKS, name
            timed.routes[f"{name}, {limit} rows"] = partial(page, asked)
            timed.routes[f"{name}, {limit} rows, the second page"] = partial(
                page, {**asked, "before": first["next_before"]}
            )
    for category in CATEGORIES:
        asked = {"category": category, "limit": "10", "before": _near_the_end(volume, category)}
        ended = page(asked)
        assert (len(ended["items"]), ended["next_before"], "total" in ended) == (LAST, None, False), category
        timed.routes[f"category {category}, the last page"] = partial(page, asked)
    for name, (params, own) in FEW.items():
        asked = {**params, "mine": "1", "limit": "100"}
        found = page(asked, few)
        assert (len(found["items"]), found["next_before"], found["total"]) == (own, None, own), name
        timed.routes[f"{name} mine, of a member with few tasks"] = partial(page, asked, few)
    for limit in ("10", "100"):
        asked = {**SHORT, "since": since, "limit": limit}
        timed.routes[f"pull mine since, {limit} rows"] = partial(page, asked)
    short = page({**SHORT, "since": since, "limit": "100"})
    assert ROWS < len(short["items"]) == short["total"] < 100
    measured = {name: timed.measure(name, calls=CALLS, warm=WARM) for name in timed.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: max(times) for name, times in measured.items() if max(times) >= BOUND_SECONDS}
    assert not over, over
    assert not timer.over()
    _reads_the_page_alone(volume)
