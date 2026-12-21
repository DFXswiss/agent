"""E-87 (ADR-1417 addendum of 2026-12-21): `GET /v1/device/core-pulls/{owner}/{name}/{number}` within 100 ms at the hub,
with the core repositories and pull requests of a large organization. A module of its own: its seeding is heavy.
Marked `timing`: CI runs it without coverage tracing (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import pytest

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, rounds_within
from tests.platform.hub.contexts.test_core_pull_read import PATH, kept
from tests.platform.hub.contexts.test_core_pull_task import (  # the fixtures by name, as pytest finds them here
    CoreOrg,
    core_org,  # noqa: F401
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
    repo,
)
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.contexts.test_pr_who import BOUND_S
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

WARMUP, RUNS = 5, 40
SEEDED = ("hub.core_repo", "hub.core_pull")
"""The tables the seed fills, quieted before the first timed read (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""


@pytest.mark.timing
def test_the_hub_s_state_of_a_core_pull_request_answers_within_100_ms_at_the_95th_percentile(
    ops: Ops,  # noqa: F811
    core_org: CoreOrg,  # noqa: F811
    migrated_db: HubDatabase,
) -> None:
    """p95 over `RUNS` reads after `WARMUP`: 50 core repositories with 200 pull requests each besides the one read; a
    round slowed by the other workers of the parallel CI run is measured again (`rounds_within`), the budget
    unchanged."""
    repo_id = repo(ops, REPO.lower())
    kept(ops, repo_id)
    core_org(ops.scene.org)
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, reconciled_at)"
        " SELECT gen_random_uuid(), %s, 'example-org/repo-' || i, now(), 'ok', 60, now()"
        " FROM generate_series(1, 50) i",
        ops.scene.org,
    )
    for group in range(10):  # about 1000 rows a statement: every statement of a hub test stays within the budget
        ops.desk.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
            " SELECT gen_random_uuid(), r.org_id, r.id, n, 'A pull request', 'someone', false, 'open', 'develop',"
            " 'feature-' || n, repeat('a', 40), now(), now(), 'waiting', true, false, false, now(), 'read'"
            " FROM hub.core_repo r, generate_series(1, 200) n"
            " WHERE r.full_name IN (SELECT 'example-org/repo-' || i FROM generate_series(%s::int, %s::int) i)",
            group * 5 + 1,
            group * 5 + 5,
        )
    ops.desk.execute("ANALYZE hub.core_repo")
    ops.desk.execute("ANALYZE hub.core_pull")
    quiet(migrated_db, *SEEDED)
    client = ops.fleet.client(ops.device)

    def read() -> None:
        response = client.get(PATH, extensions=NOT_CONTRACT)
        assert response.status_code == 200
        assert response.json()["kept"] is True

    took = rounds_within(read, BOUND_S * 1000, warmup=WARMUP, runs=RUNS)
    assert took[-1] <= BOUND_S * 1000, f"p95 per round {took} ms"
