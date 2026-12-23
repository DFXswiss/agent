"""ADR-1191: `GET /v1/device/core-local-ci/{owner}/{name}/{number}?head=<sha>` answers every single call within 100 ms
in the hub's process, and every database statement of it stays within 100 ms, on a real PostgreSQL with the core
repositories, pull requests and local CI records of a large organization (docs/platform/pull-request-records.md, "The
local CI record").

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`); every statement of the route is taken from the hub's own figures (`agent_hub.http.timing.TIMINGS`, a
fresh instance for the test): its largest single duration under the route's owner. The 99th percentile and the median
are printed only as an aid for reports (`docs/platform/hub-call-inventory.md`). Marked `timing`: CI runs it without
coverage tracing (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import gc
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits, timing
from agent_hub.records import device_local_ci
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_core_local_ci_read import path
from tests.platform.hub.contexts.test_core_pull_read import kept
from tests.platform.hub.contexts.test_core_pull_task import (  # the fixtures by name, as pytest finds them here
    CoreOrg,
    core_org,  # noqa: F401
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
    repo,
)
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

CALLS, WARM = 200, 20
REPOS, PULLS, HEADS, RUNS, JOBS = 50, 200, 200, 30, 12
"""50 core repositories with 200 pull requests each besides the one read; on 200 heads of the pull request read 30
local CI records of 12 jobs each, so the head read holds more records than an answer names (`MAX_RUNS`)."""
VOLUME = """
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, reconciled_at)
SELECT gen_random_uuid(), %(org)s, 'example-org/repo-' || i, %(now)s, 'ok', 60, %(now)s
  FROM generate_series(1, %(repos)s) i;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT gen_random_uuid(), r.org_id, r.id, n, 'A pull request', 'someone', false, 'open', 'develop', 'feature-' || n,
  repeat('a', 40), %(now)s, %(now)s, 'waiting', true, false, false, %(now)s, 'read'
  FROM hub.core_repo r, generate_series(1, %(pulls)s) n WHERE r.full_name LIKE 'example-org/repo-%%';
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, base_sha,
  ran_at, runner_version, ci_private, ci_jobs, ci_outcomes, ci_exits, ci_durations_ms, ci_timeouts_ms)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(repo)s, 7, 'local_ci',
  CASE WHEN h = 1 THEN repeat('a', 40) ELSE lpad(to_hex(h), 40, '0') END, gen_random_uuid(), gen_random_uuid(),
  %(now)s - make_interval(mins => h * 60 + k), repeat('e', 40), %(now)s - make_interval(mins => h * 60 + k), 47, true,
  ARRAY(SELECT 'job-' || j FROM generate_series(1, %(jobs)s) j), array_fill('pass'::text, ARRAY[%(jobs)s]),
  array_fill(0, ARRAY[%(jobs)s]), array_fill(1000, ARRAY[%(jobs)s]), array_fill(600000, ARRAY[%(jobs)s])
  FROM generate_series(1, %(heads)s) h CROSS JOIN generate_series(1, %(runs)s) k;
ANALYZE hub.core_repo, hub.core_pull, hub.pull_record
"""


@pytest.mark.timing
def test_the_local_ci_records_of_a_head_and_each_statement_stay_below_100_ms(
    ops: Ops,  # noqa: F811
    core_org: CoreOrg,  # noqa: F811
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    repo_id = repo(ops, REPO.lower())
    kept(ops, repo_id)
    core_org(ops.scene.org)
    values = {
        "org": ops.scene.org,
        "wg": ops.desk.wg,
        "repo": repo_id,
        "now": ops.hub.clock(),
        "repos": REPOS,
        "pulls": PULLS,
        "heads": HEADS,
        "runs": RUNS,
        "jobs": JOBS,
    }
    for statement in VOLUME.split(";"):  # the seed through the owner's own connection, outside the hub's figures
        if statement.strip():
            owner.execute(statement, values)
    quiet(migrated_db, "hub.core_repo", "hub.core_pull", "hub.pull_record")
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    client = ops.fleet.client(ops.device)

    def call(index: int) -> float:
        """One call: the head the hub keeps (`MAX_RUNS` records named) or an earlier one."""
        before = len(timer.seen)
        head = "a" * 40 if index % 2 == 0 else f"{1 + index % HEADS:040x}"
        response = client.get(path(head=head))
        assert response.status_code == 200, response.text
        found = response.json()
        assert found["records"] is True
        assert len(found["local_ci"]) == device_local_ci.MAX_RUNS
        assert len(timer.seen) == before + 1
        return timer.seen[-1]

    for index in range(WARM):
        call(index)
    gc.collect()
    durations = [call(index) for index in range(CALLS)]
    print("ms max/p99/median", [round(value, 1) for value in figures(durations)])
    statements = [item for item in figures_now.snapshot().statements if "core-local-ci" in item.owner]
    assert statements, [item.owner for item in figures_now.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    assert [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS] == []
    slow = [(item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements]
    assert [found for found, item in zip(slow, statements, strict=True) if item.largest >= BOUND_SECONDS] == []
