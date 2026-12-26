"""U-HUB-attention (timing of the list, ADR-1191 sections 2 and 6): `GET /v1/orgs/{org}/attention` answers within 100 ms
in every single call at a volume like production's, for a reader of `READABLE` workgroups, and its statement reads the
tasks of the page alone.

Until #2832 the statement joined every record of the category with its task before it cut the page, so it scanned
`hub.task` of the whole platform for ten rows (inventory V-PR2832). The page is now chosen from the attention records;
the plans hold that, the planner's custom plan and its generic plan, which a statement prepared by the pool may run.

Volume (synthetic): `TASKS` tasks in the scene's organization over `WORKGROUPS` workgroups, half of them in the first
one, of which the reader reads `READABLE`, and as many tasks in another organization; each with a main session and an
attention record, every third with a link and one with `LINKS` links.
"""

from __future__ import annotations

from functools import partial
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.attention import read
from agent_hub.http import limits
from tests.platform.hub import statement_budget
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.auth.test_approval_passkeys_timing import BOUND_SECONDS, Bench, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

TASKS = 40_000
WORKGROUPS = 450
READABLE = 400
LINKS = 1_000
CALLS, WARM = 30, 5
ROWS = 11
"""The rows a page of 10 asks for: one more tells whether a page follows."""
SEEDED = ("hub.wg_access", "hub.task", "hub.session", "hub.pr_link", "hub.task_attention")
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
"""A random UUID with the version digit of a UUIDv7 (the contracts accept only those IDs)."""
_VOLUME = f"""
CREATE TEMP TABLE seed AS SELECT i, {V7} AS id, k.org,
  k.wgs[1 + CASE WHEN i %% 2 = 0 THEN 0 ELSE (i / 2) %% cardinality(k.wgs) END] AS wg,
  %(now)s - i * interval '97 seconds' AS at,
  (ARRAY['closed','closed','idle','working','closed','idle','failed','closed','idle','closed'])[1 + (i / 3) %% 10]
    AS state,
  CASE WHEN i %% 40 = 0 THEN %(reader)s::uuid ELSE %(writer)s::uuid END AS owner
FROM generate_series(1, %(tasks)s) i, (VALUES (%(org)s::uuid, %(wgs)s::uuid[]), (%(other)s::uuid, %(others)s::uuid[]))
  AS k(org, wgs);
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at, number,
  status, status_at, rank)
SELECT id, org, wg, owner, state, at, at, at, CASE WHEN state = 'closed' THEN at END, 1000000 + i,
  CASE WHEN state = 'closed' THEN 'completed' ELSE 'inProgress' END, at, 'a' || lpad(i::text, 8, '0') || '1' FROM seed;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)
SELECT {V7}, id, org, wg, owner, 0, CASE state WHEN 'closed' THEN 'stopped' ELSE state END, at FROM seed;
INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,
  subagents_active, updated_at)
SELECT id, org, wg, owner,
  CASE state WHEN 'closed' THEN 'done' WHEN 'working' THEN 'working' WHEN 'failed' THEN 'blocked'
    ELSE CASE WHEN i %% 2 = 0 THEN 'needs_decision' ELSE 'done' END END,
  CASE state WHEN 'closed' THEN 'closed' WHEN 'working' THEN 'working' WHEN 'failed' THEN 'session_failed'
    ELSE CASE WHEN i %% 2 = 0 THEN 'question' ELSE 'idle' END END,
  at, 1, 0, 0, at FROM seed;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at)
SELECT wg, 1, rpad(md5(id::text || n), 42, 'x') || 'A', id, owner, at
FROM seed CROSS JOIN LATERAL generate_series(1, CASE WHEN i = 6 THEN %(links)s ELSE 1 END) n WHERE i %% 3 = 0
"""
QUERIES: dict[str, dict[str, str]] = {
    "needs_decision": {"category": "needs_decision"},
    "needs_decision mine": {"category": "needs_decision", "mine": "1"},
    "blocked": {"category": "blocked"},
    "working": {"category": "working"},
    "done": {"category": "done"},
    "no_agent": {"overview": "no_agent"},
    "answer": {"situation": "answer"},
    "result": {"situation": "result"},
    "closed": {"situation": "closed"},
    "closed mine": {"situation": "closed", "mine": "1"},
}


@pytest.fixture
def volume(situation: Situation, migrated_db: HubDatabase) -> Situation:
    """The module's volume, seeded as marked fixture setup and quieted before the first measured call."""
    scene, org, other = situation.scene, situation.desk.org, new_id()
    wgs, others = [new_id() for _ in range(WORKGROUPS)], [new_id()]
    values = {
        "now": situation.hub.clock(),
        "tasks": TASKS,
        "links": LINKS,
        "org": org,
        "wgs": wgs,
        "other": other,
        "others": others,
        "writer": scene.writer.id,
        "reader": scene.reader.id,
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
        admin.execute(
            "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)"
            " SELECT id, %s, 'read', 0 FROM unnest(%s::uuid[]) id",
            (scene.reader.id, wgs[:READABLE]),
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


def _reads_the_page_alone(situation: Situation) -> None:
    """No scan of the whole table of the tasks, sessions or links, and never more tasks than the page has rows."""
    org, reader = UUID(situation.desk.org), UUID(situation.scene.reader.id)
    with situation.hub.pool.connection() as connection:
        readable = read.readable_workgroups(connection, org, reader)
        assert len(readable) >= READABLE
        for categories, direction in ((["needs_decision"], "ASC"), (["done"], "DESC"), (["blocked", "done"], "DESC")):
            where = "a.org_id = %s AND a.category = %s AND a.wg_id = ANY(%s)"
            statement = read.page_sql(where, direction, len(categories))
            values = [*(value for name in categories for value in (org, name, readable, ROWS)), ROWS]
            for mode in ("force_custom_plan", "force_generic_plan"):
                nodes = _plan(connection, mode, statement, values)
                assert nodes[0]["Actual Rows"] == ROWS
                scanned = {node["Relation Name"] for node in nodes if node["Node Type"] == "Seq Scan"}
                assert not {"task", "session", "pr_link"} & scanned, (categories, mode, scanned)
                tasks = [node["Actual Rows"] * node["Actual Loops"] for node in nodes if node.get("Alias") == "t"]
                assert tasks, (categories, mode)
                assert max(tasks) <= ROWS, (categories, mode, tasks)


@pytest.mark.timing
def test_every_list_answers_within_100_ms_from_the_tasks_of_its_page(
    volume: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, reader, org = volume.hub, volume.scene.reader, volume.desk.org
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    timed = Bench(timer)

    def page(params: dict[str, str]) -> dict[str, Any]:
        response = reader.browser.get(f"/v1/orgs/{org}/attention", params=params)
        assert response.status_code == 200, response.text
        return dict(response.json())

    for name, params in QUERIES.items():
        for limit in ("10", "100"):
            asked = {**params, "limit": limit}
            first = page(asked)
            assert len(first["items"]) == int(limit), name
            timed.routes[f"{name}, {limit} rows"] = partial(page, asked)
            timed.routes[f"{name}, {limit} rows, the second page"] = partial(
                page, {**asked, "before": first["next_before"]}
            )
    measured = {name: timed.measure(name, calls=CALLS, warm=WARM) for name in timed.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: max(found) for name, found in measured.items() if max(found) >= BOUND_SECONDS}
    assert not over, over
    _reads_the_page_alone(volume)
