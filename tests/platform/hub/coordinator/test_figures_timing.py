"""U-HUB-coordinator (timing, ADR-1191): the figures of the largest question, `TASKS` tasks over 62 days
(`agent_hub.coordinator.figurestore`), on a real PostgreSQL. The job reads every task and pull request in transactions
of its own, so each of them is timed by itself, and the pure computing once; the route shows the stored answer in every
one of `ASKS` requests below the default maximum of an endpoint."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.coordinator import figures, figurestore
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.coordinator.test_coordinator import _now, _on
from tests.platform.hub.coordinator.test_figurestore import GITHUB, _audit, _context, _path
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime

REPO = "invented-org/invented-core"
TASKS = 50
PULLS = 3
"""Pull requests of each task, one after the other over the period."""
HEADS = 4
CHECKS = 40
"""Check runs of each head."""
OTHERS = 200_000
"""Check runs of other heads of the repository."""
IDENTITIES = 20
"""Identities with a row for each of three resources and every hour of the period."""
ASKS = 20
ROUTE_S = 0.5
"""The default maximum of an endpoint."""
READ_S = 1.0
"""One task or pull request in its transaction: several statements, none of them a request."""
COMPUTE_S = 5.0
"""The pure computing of the whole question, in the job alone."""


def _sha(number: int, head: int) -> str:
    return f"{number * 100 + head:040x}"


def _seed(ops: Ops, owner: psycopg.Connection[Any], since: datetime) -> list[str]:
    repo = str(uuid7())
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, %s, now(), 'ok', 60, false)",
        (repo, ops.desk.org, REPO, GITHUB),
    )
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, started_at, completed_at, read_at) SELECT gen_random_uuid(), %s, %s,"
        " md5('o' || n / 40) || 'ffffffff', 'check_run', 'ci', 'check ' || mod(n, 40), 'completed', 'success', n,"
        " %s, %s, now() FROM generate_series(1, %s) n",
        (ops.desk.org, repo, since, since, OTHERS),
    )
    owner.execute(
        "INSERT INTO hub.github_budget_hour (identity, resource, hour, rate_limit, remaining_min, held_write,"
        " held_read, held_background, longest_write, longest_read, longest_background) SELECT 'installation:' || i, r,"
        " h, 5000, 0, 1, 1, 1, 5, 6, 7 FROM generate_series(1, %s) i, unnest(ARRAY['core', 'graphql', 'search']) r,"
        " generate_series(date_trunc('hour', %s::timestamptz, 'UTC'), %s, interval '1 hour') h",
        (IDENTITIES, since, since + figurestore.PERIOD),
    )
    tasks = [_on(ops)[0] for _ in range(TASKS)]
    for place, task in enumerate(tasks):
        for pull in range(PULLS):
            created = since + timedelta(days=20 * pull, hours=place)
            _seed_pull(ops, owner, repo, task, (1 + place * PULLS + pull, created))
    return tasks


def _seed_pull(ops: Ops, owner: psycopg.Connection[Any], repo: str, task: str, known: tuple[int, datetime]) -> None:
    """A merged pull request with `HEADS` heads an hour apart, a job and its delivery and `CHECKS` checks of each."""
    number, created = known
    merged = created + timedelta(hours=HEADS + 1)
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, merged_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (gen_random_uuid(), %s, %s, %s, 'Invented change', 'dev-one', true, 'merged', 'develop', 'feature',"
        " %s, %s, %s, %s, %s, 'draft', true, false, false, now(), 'reconcile')",
        (ops.desk.org, repo, number, _sha(number, HEADS), created, merged, merged, merged),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (gen_random_uuid(), %s, %s, %s, %s, 'title', %s)",
        (ops.desk.org, repo, number, task, created),
    )
    for head in range(1, HEADS + 1):
        arrived, sha = created + timedelta(hours=head), _sha(number, head)
        owner.execute(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
            " VALUES (gen_random_uuid(), %s, %s, %s, %s, 'head', %s, %s, 'reconcile')",
            (ops.desk.org, repo, number, arrived, _sha(number, head - 1), sha),
        )
        owner.execute(
            "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
            " github_id, started_at, completed_at, read_at) SELECT gen_random_uuid(), %s, %s, %s, 'check_run', 'ci',"
            " 'check ' || n, 'completed', 'success', n, %s, %s, now() FROM generate_series(1, %s) n",
            (ops.desk.org, repo, sha, arrived, arrived + timedelta(minutes=5), CHECKS),
        )
        row = {"mode": "coordinator", "step": "review_1", "number": number}
        _audit(ops, task, arrived, "task.mode_driver", **row, job="review_1", head=sha)
        _audit(ops, task, arrived + timedelta(minutes=1), "task.mode_driver", **row, device=True)


@pytest.mark.timing
def test_the_largest_question_stays_within_its_bounds(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    until = _now(ops).replace(microsecond=0) - timedelta(hours=1)
    since = until - figurestore.PERIOD
    tasks = _seed(ops, owner, since)
    tables = ("core_check", "core_pull", "core_pull_change", "core_pull_task", "audit", "session", "github_budget_hour")
    quiet(migrated_db, *(f"hub.{table}" for table in tables))

    reads: list[float] = []

    class Timed:
        """A transaction of the job from its begin to its commit."""

        def __init__(self, pool: Any) -> None:
            self.inner = transaction(pool)
            self.begun = 0.0

        def __enter__(self) -> Any:
            self.begun = time.perf_counter()
            return self.inner.__enter__()

        def __exit__(self, *raised: Any) -> Any:
            left = self.inner.__exit__(*raised)
            reads.append(time.perf_counter() - self.begun)
            return left

    period = figurestore.Period(UUID(ops.desk.wg), since, until)
    monkeypatch.setattr(figurestore, "transaction", Timed)
    found = [figurestore.read_task(ops.hub.pool, period, UUID(task)) for task in tasks]
    monkeypatch.setattr(figurestore, "transaction", transaction)
    assert len(reads) == TASKS * (1 + PULLS)
    begun = time.perf_counter()
    shown = figures.compute(found, until, {})
    computed = time.perf_counter() - begun
    assert (shown["all"]["tasks"], shown["all"]["pulls"]) == (TASKS, TASKS * PULLS)
    assert shown["items_left_out"] > 0  # the answer the route shows is as long as one can be

    # a platform admin's answer runs two statements more: over the hours of the whole period, and for the first one kept
    asker = ops.scene.reader
    ops.desk.execute("INSERT INTO hub.platform_role (user_id, role, granted_seq) VALUES (%s, 'operator', 1)", asker.id)
    body = {"tasks": tasks, "since": format_time(since), "until": format_time(until)}
    assert asker.browser.post(_path(ops), json=body).json()["state"] == "computing"
    assert figurestore.run_pass(_context(ops)) == 1
    stack = ops.hub.app.middleware_stack
    assert stack is not None  # built by the requests of the scene
    hub_time = HubTime(stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", hub_time)
    for _ in range(ASKS):
        answer = asker.browser.post(_path(ops), json=body).json()
        assert answer["state"] == "computed"
        assert answer["figures"]["hub"]["github_waits"]["count"] > IDENTITIES
    print(f"\n{TASKS} tasks, {TASKS * PULLS} pull requests: {len(reads)} transactions, {sum(reads):.2f} s together,"
          f" max {max(reads) * 1000:.1f} ms; computing {computed * 1000:.1f} ms;"
          f" route max {max(hub_time.seconds) * 1000:.1f} ms over {ASKS} requests")  # fmt: skip
    assert len(hub_time.seconds) == ASKS
    assert max(reads) < READ_S
    assert computed < COMPUTE_S
    assert max(hub_time.seconds) < ROUTE_S
