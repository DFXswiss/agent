"""E-87 (ADR-1417 addendum of 2026-12-21, ADR-1191): `GET /v1/device/core-pulls/{owner}/{name}/{number}?session=<id>`
answers every single call within the maximum in the hub's process, and every database statement of it stays within the
maximum, on a real PostgreSQL with the core repositories, pull requests and operations of a large organization.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`); every statement of the route is taken from the hub's own figures (`agent_hub.http.timing.TIMINGS`, a
fresh instance for the test): its largest single duration under the route's owner. The 99th percentile and the median
are printed only as an aid for reports (`docs/platform/hub-call-inventory.md`). A module of its own: its seeding is
heavy. Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import gc
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits, timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_core_pull_read import kept, path
from tests.platform.hub.contexts.test_core_pull_task import (  # the fixtures by name, as pytest finds them here
    CoreOrg,
    core_org,  # noqa: F401
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
    repo,
)
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

CALLS, WARM = 200, 20
REPOS, PULLS, OTHERS, OWN = 50, 200, 50_000, 500
"""50 core repositories with 200 pull requests each besides the one read; 50,000 operations of other tasks and 500 of
the session's task (the hub's `operation_task` index), every one finished long before the hub's state."""
VOLUME = """
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, reconciled_at)
SELECT gen_random_uuid(), %(org)s, 'example-org/repo-' || i, %(now)s, 'ok', 60, %(now)s
  FROM generate_series(1, %(repos)s) i;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT gen_random_uuid(), r.org_id, r.id, n, 'A pull request', 'someone', false, 'open', 'develop', 'feature-' || n,
  repeat('a', 40), %(now)s, %(now)s, 'waiting', true, false, false, %(now)s, 'read'
  FROM hub.core_repo r, generate_series(1, %(pulls)s) n WHERE r.full_name LIKE 'example-org/repo-%%';
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at,
  finished_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, gen_random_uuid(), gen_random_uuid(), %(device)s, %(actor)s,
  'github.push', 'succeeded', %(now)s - interval '2 hours', %(now)s - interval '2 hours'
  FROM generate_series(1, %(others)s);
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at,
  finished_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(task)s, %(session)s, %(device)s, %(actor)s,
  (ARRAY['github.push', 'github.comment', 'github.update_pull_request'])[1 + i %% 3], 'succeeded',
  %(now)s - interval '1 hour' + make_interval(secs => i), %(now)s - interval '1 hour' + make_interval(secs => i)
  FROM generate_series(1, %(own)s) i;
ANALYZE hub.core_repo, hub.core_pull, hub.operation
"""


@pytest.mark.timing
def test_the_hub_s_state_of_a_core_pull_request_and_each_statement_stay_below_the_maximum(
    ops: Ops,  # noqa: F811
    core_org: CoreOrg,  # noqa: F811
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    task, session = ops.session()
    repo_id = repo(ops, REPO.lower())
    kept(ops, repo_id)
    core_org(ops.scene.org)
    values = {
        "org": ops.scene.org,
        "wg": ops.desk.wg,
        "device": ops.device.id,
        "actor": ops.scene.writer.id,
        "task": task,
        "session": session,
        "now": ops.hub.clock(),
        "repos": REPOS,
        "pulls": PULLS,
        "others": OTHERS,
        "own": OWN,
    }
    for statement in VOLUME.split(";"):  # the seed through the owner's own connection, outside the hub's figures
        if statement.strip():
            owner.execute(statement, values)
    quiet(migrated_db, "hub.core_repo", "hub.core_pull", "hub.operation")
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    client = ops.fleet.client(ops.device)
    asking = new_id()

    def call(facts: bool) -> float:
        """One call: the brief read, or (ADR-2032 pull request B) the facts of the write of `asking`."""
        before = len(timer.seen)
        response = client.get(path(session) + (f"&operation={asking}" if facts else ""))
        assert response.status_code == 200, response.text
        assert response.json()["kept"] is True
        assert ("facts" in response.json()) is facts
        assert len(timer.seen) == before + 1
        return timer.seen[-1]

    for index in range(WARM):
        call(index % 2 == 1)
    gc.collect()
    durations = [call(index % 2 == 1) for index in range(CALLS)]
    print("ms max/p99/median", [round(value, 1) for value in figures(durations)])
    statements = [item for item in figures_now.snapshot().statements if "core-pulls" in item.owner]
    assert statements, [item.owner for item in figures_now.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    assert [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS] == []
    slow = [(item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements]
    assert [found for found, item in zip(slow, statements, strict=True) if item.largest >= BOUND_SECONDS] == []
