"""U-HUB-operations (timing, ADR-1191, ADR-4681 section 4): the statements by which an event names the resting tasks it
may have finished (`agent_hub.tasks.signals`: `DEVICE_TASKS`, `PULL_TASKS`, `LINK_TASKS`), each for one key and for a
batch of them, beside `TASKS` idle tasks with a session each, `LINKS` links to ended core pull requests and as many
parts in pull requests of any repository. Of four tasks two rested for a moment only, and one of each two has an open
to-do: only a task without one that did not rest yet is left out."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.http import maximum
from agent_hub.tasks import signals
from agent_hub.tasks.pending import REST
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

TASKS = 100_000
DEVICES = 200
LINKS = 100_000
OF_ONE = 20
"""The tasks linked to one pull request."""
KEYS = 50
"""The keys of one batch: the events that came while the worker was busy."""
CALLS = 50
BOUND_S = maximum.DEFAULT_SECONDS
SEED = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number, rank,"
    " open_todos) SELECT md5('t' || g)::uuid, md5('org-' || (g %% 200))::uuid, md5('wg-' || (g %% 200))::uuid,"
    " md5('owner-' || (g %% 200))::uuid, 'idle', %(now)s - interval '2 days', s.at, s.at, 1 + g / 200,"
    " hub.rank_head(g), g / 2 %% 2 FROM generate_series(0, %(tasks)s - 1) g"
    " CROSS JOIN LATERAL (SELECT %(now)s - CASE g %% 2 WHEN 0 THEN interval '1 minute'"
    " ELSE interval '1 day' END) s(at)",
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
    " SELECT md5('s' || g)::uuid, md5('t' || g)::uuid, md5('org-' || (g %% 200))::uuid,"
    " md5('wg-' || (g %% 200))::uuid, md5('owner-' || (g %% 200))::uuid, md5('d' || (g / 4 %% %(devices)s))::uuid, 0,"
    " CASE g / 4 %% 3 WHEN 0 THEN 'idle' ELSE 'stopped' END, %(now)s - interval '2 days'"
    " FROM generate_series(0, %(tasks)s - 1) g",
    "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
    " VALUES (%(repo)s, %(org)s, 'invented-org/invented-volume', now(), 'ok', 60, false)",
    "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
    " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT gen_random_uuid(),"
    " %(org)s, %(repo)s, n, 'Invented change', 'dfx-agent[bot]', false, 'merged', 'develop', 'feature',"
    " lpad(to_hex(n), 40, '0'), now(), now(), 'waiting', false, false, false, now(), 'reconcile'"
    " FROM generate_series(1, %(links)s / %(of_one)s) n",
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
    " SELECT gen_random_uuid(), %(org)s, %(repo)s, 1 + g / %(of_one)s, md5('t' || (g %% %(tasks)s))::uuid,"
    " gen_random_uuid(), 'read', 'operation', %(now)s - interval '1 day' FROM generate_series(0, %(links)s - 1) g",
    "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
    " SELECT gen_random_uuid(), %(wg)s, 1, lpad((1 + g / %(of_one)s)::text, 42, '0') || 'A',"
    " md5('t' || (g %% %(tasks)s))::uuid, md5('s' || (g %% %(tasks)s))::uuid, 'read', repeat('A', 379),"
    " %(now)s - interval '1 day', %(now)s - interval '1 day' FROM generate_series(0, %(links)s - 1) g",
)
SEEDED = ("task", "session", "core_repo", "core_pull", "core_pull_task", "pr_involvement")


@pytest.mark.timing
def test_the_statements_that_name_resting_tasks_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    now, repo, wg = ops.hub.clock(), str(uuid7()), str(ops.desk.wg)
    counts = {"tasks": TASKS, "devices": DEVICES, "links": LINKS, "of_one": OF_ONE}
    for statement in SEED:
        owner.execute(statement, {**counts, "now": now, "org": ops.desk.org, "wg": wg, "repo": repo})
    quiet(migrated_db, *(f"hub.{table}" for table in SEEDED))
    devices = [
        row[0]
        for row in owner.execute("SELECT md5('d' || n)::uuid FROM generate_series(0, %s - 1) n", (KEYS,)).fetchall()
    ]
    numbers = list(range(1, KEYS + 1))
    tags = [f"{number:042d}A" for number in numbers]
    cases: tuple[tuple[str, str, list[list[Any]]], ...] = (
        ("DEVICE_TASKS", signals.DEVICE_TASKS, [devices]),
        ("PULL_TASKS", signals.PULL_TASKS, [[repo] * KEYS, numbers]),
        ("LINK_TASKS", signals.LINK_TASKS, [[wg] * KEYS, [1] * KEYS, tags]),
    )
    for name, statement, columns in cases:
        for keys in (1, KEYS):
            named = {f"key{index}": column[:keys] for index, column in enumerate(columns)}
            spent: list[float] = []
            for _ in range(CALLS):
                began = time.perf_counter()
                with transaction(ops.hub.pool) as connection:
                    found = connection.execute(statement, {**named, "rested": now - REST}).fetchall()
                spent.append(time.perf_counter() - began)
            assert {todos for _task, todos in found} == {False, True}, name
            spent.sort()
            print(
                f"\n{name}, {keys} keys, {len(found)} tasks: median {spent[CALLS // 2] * 1000:.1f} ms,"
                f" max {spent[-1] * 1000:.1f} ms over {CALLS} calls"
            )
            assert spent[-1] < BOUND_S, f"{name} took {spent[-1] * 1000:.1f} ms"
