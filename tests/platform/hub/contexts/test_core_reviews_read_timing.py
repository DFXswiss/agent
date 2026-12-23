"""ADR-1191 (pull request records, switch `records_decide`): `GET /v1/device/core-reviews/{owner}/{name}/{head}`
answers every single call within 100 ms in the hub's process, and every database statement of it stays within 100 ms,
on a real PostgreSQL with the core repositories, pull requests and review records of a large organization.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`); every statement of the route is taken from the hub's own figures (`agent_hub.http.timing.TIMINGS`, a
fresh instance for the test): its largest single duration under the route's owner. The calls alternate the form with
`number` (the pull request by its key) and the form without it (by the head). The 99th percentile and the median are
printed only as an aid for reports (`docs/platform/hub-call-inventory/P-PR2345.md`). A module of its own: its seeding is
heavy. Marked `timing`: CI runs it without coverage tracing (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import gc
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits, timing
from agent_hub.pulls import store
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_core_pull_task import (  # the fixtures by name, as pytest finds them here
    SHA,
    CoreOrg,
    core_org,  # noqa: F401
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
    pull_row,
    repo,
)
from tests.platform.hub.contexts.test_core_reviews_read import NUMBER, path, record
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

CALLS, WARM = 200, 20
REPOS, PULLS = 50, 200
"""50 core repositories with 200 pull requests each besides the one read, each pull request with its own head and a
review record of Review 1 and of Review 2 of that head (20,000 rows of `hub.pull_record` and of `hub.core_review`)."""
VOLUME = """
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, reconciled_at)
SELECT gen_random_uuid(), %(org)s, 'example-org/repo-' || i, %(now)s, 'ok', 60, %(now)s
  FROM generate_series(1, %(repos)s) i;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT gen_random_uuid(), r.org_id, r.id, n, 'A pull request', 'someone', false, 'open', 'develop', 'feature-' || n,
  left(encode(sha256(convert_to(r.id::text || '/' || n, 'UTF8')), 'hex'), 40), %(now)s, %(now)s, 'waiting', true,
  false, false, %(now)s, 'read'
  FROM hub.core_repo r, generate_series(1, %(pulls)s) n WHERE r.full_name LIKE 'example-org/repo-%%';
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT gen_random_uuid(), p.org_id, %(wg)s, p.repo_id, p.number, 'review', p.head_sha, gen_random_uuid(),
  gen_random_uuid(), %(now)s, run, 1, ARRAY['model-lane'], 0, 0, 0
  FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id, generate_series(1, 2) run
 WHERE r.full_name LIKE 'example-org/repo-%%';
INSERT INTO hub.core_review (id, org_id, repo_id, number, run, head_sha, result, defects, author, at, read_at,
  record_id)
SELECT gen_random_uuid(), x.org_id, x.repo_id, x.number, x.run, x.head_sha, 'no_defect', 0, 'someone', x.at, x.at, x.id
  FROM hub.pull_record x WHERE x.kind = 'review';
ANALYZE hub.core_repo, hub.core_pull, hub.pull_record, hub.core_review
"""


@pytest.mark.timing
def test_the_review_facts_of_a_head_and_each_statement_stay_below_100_ms(
    ops: Ops,  # noqa: F811
    core_org: CoreOrg,  # noqa: F811
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    # the policy names a model the Review 2 of the head does not name: every call asks for the fallback too
    monkeypatch.setattr(store, "review2_model", lambda repo_name, base: "model-policy")
    repo_id = repo(ops, REPO.lower())
    pull_row(ops, repo_id, NUMBER, "01a2a474 - Records decide")
    record(ops, repo_id, SHA, 1)
    record(ops, repo_id, SHA, 2, model="model-other")
    core_org(ops.scene.org)
    values = {"org": ops.scene.org, "wg": ops.desk.wg, "now": ops.hub.clock(), "repos": REPOS, "pulls": PULLS}
    for statement in VOLUME.split(";"):  # the seed through the owner's own connection, outside the hub's figures
        if statement.strip():
            owner.execute(statement, values)
    quiet(migrated_db, "hub.core_repo", "hub.core_pull", "hub.pull_record", "hub.core_review")
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    client = ops.fleet.client(ops.device)

    def call(by_head: bool) -> float:
        """One call: by the number of the pull request, or by the head alone."""
        before = len(timer.seen)
        response = client.get(path(number=None if by_head else NUMBER))
        assert response.status_code == 200, response.text
        answer = response.json()
        assert answer["records"] is True
        assert answer["pull"] == {"number": NUMBER, "head_sha": SHA}
        assert (answer["review1"]["clean"], answer["review2"]["counts"]) == (True, False)
        assert len(timer.seen) == before + 1
        return timer.seen[-1]

    for index in range(WARM):
        call(index % 2 == 1)
    gc.collect()
    durations = [call(index % 2 == 1) for index in range(CALLS)]
    print("ms max/p99/median", [round(value, 1) for value in figures(durations)])
    statements = [item for item in figures_now.snapshot().statements if "core-reviews" in item.owner]
    assert statements, [item.owner for item in figures_now.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    assert [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS] == []
    slow = [(item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements]
    assert [found for found, item in zip(slow, statements, strict=True) if item.largest >= BOUND_SECONDS] == []
