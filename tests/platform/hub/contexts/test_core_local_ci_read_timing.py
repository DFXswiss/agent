"""ADR-1191: `GET /v1/device/core-local-ci/{owner}/{name}/{number}?head=<sha>` answers every single call within the
maximum in the hub's process, and every database statement of it stays within the maximum, on a real PostgreSQL
(docs/platform/pull-request-records.md, "The local CI record"). No volume is seeded (owner's decision of 2026-12-23):
the head read holds one more local CI record than an answer names.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`); every statement of the route is taken from the hub's own figures (`agent_hub.http.timing.TIMINGS`, a
fresh instance for the test): its largest single duration under the route's owner. The 99th percentile and the median
are printed only as an aid for reports (`docs/platform/hub-call-inventory.md`). Marked `timing`: it runs only in a
measuring run (CONTRIBUTING, "Tests marked `timing`")."""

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
RECORDS = """
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, base_sha,
  ran_at, runner_version, ci_private, ci_jobs, ci_outcomes, ci_exits, ci_durations_ms, ci_timeouts_ms,
  ci_digests)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(repo)s, 7, 'local_ci', repeat('a', 40), gen_random_uuid(),
  gen_random_uuid(), %(now)s - make_interval(mins => k), repeat('e', 40), %(now)s - make_interval(mins => k), 47, true,
  ARRAY['job-1'], ARRAY['pass'], ARRAY[0], ARRAY[1000], ARRAY[600000],
  ARRAY[repeat('d', 64)]
  FROM generate_series(1, %(runs)s) k
"""
"""One more local CI record on the head the hub keeps than an answer names (`MAX_RUNS`)."""


@pytest.mark.timing
def test_the_local_ci_records_of_a_head_and_each_statement_stay_below_the_maximum(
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
    values = {"org": ops.scene.org, "wg": ops.desk.wg, "repo": repo_id, "now": ops.hub.clock()}
    owner.execute(RECORDS, {**values, "runs": device_local_ci.MAX_RUNS + 1})
    quiet(migrated_db, "hub.pull_record")
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    client = ops.fleet.client(ops.device)

    def call() -> float:
        """One call: the head the hub keeps (`MAX_RUNS` records named)."""
        before = len(timer.seen)
        response = client.get(path(head="a" * 40))
        assert response.status_code == 200, response.text
        found = response.json()
        assert found["records"] is True
        assert len(found["local_ci"]) == device_local_ci.MAX_RUNS
        assert len(timer.seen) == before + 1
        return timer.seen[-1]

    for _ in range(WARM):
        call()
    gc.collect()
    durations = [call() for _ in range(CALLS)]
    print("ms max/p99/median", [round(value, 1) for value in figures(durations)])
    statements = [item for item in figures_now.snapshot().statements if "core-local-ci" in item.owner]
    assert statements, [item.owner for item in figures_now.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    assert [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS] == []
    slow = [(item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements]
    assert [found for found, item in zip(slow, statements, strict=True) if item.largest >= BOUND_SECONDS] == []
