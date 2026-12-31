"""U-HUB-coordinator (timing, ADR-1191 section 6): the statement that sets the red checks of a head beside the same
checks at the tip of its base (`agent_hub.coordinator.basered.read`), which a pass of the job `coordinator.sweep` runs
for each pull request with red checks of a hub that leads, on a real PostgreSQL.

The volume is that of the core pull requests' own timing test (`test_pulls_read_timing.py`): 50 repositories with 1,000
open pull requests each and 500,000 checks of older heads in `hub.core_check`. The measured head has `RED` red checks
in `WORKFLOWS` workflows, far more than a head has, the tip of its base has the same ones, and further `TIP` checks of
that tip belong to no check of the head. Timed are the first, cold call after the seed, `CALLS` calls, `CALLS` calls
while another transaction replaces the results of the tip, and a head without a red check.

No test judges a time (ADR-3753): every figure goes to `tests/platform/hub/measured.py` as the row `WORK
coordinator.base_checks` of the list of the response times. The answer and the plan are checked: both sides are read by
an index, never by a sequential scan of `hub.core_check`."""

from __future__ import annotations

import time
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.coordinator import basered
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls.routes.test_pulls_read_timing import ROUTE_SEED, SEED
from tests.platform.hub.quiet import quiet

WORK = "coordinator.base_checks"
"""The row `WORK coordinator.base_checks` of the list of the response times (`measured-work.csv` names this test)."""
CALLS = 200
RED, WORKFLOWS, TIP = 300, 3, 600
HEAD, CLEAN, BASE = "1" * 40, "2" * 40, "3" * 40
"""The measured head, one without a red check, and the tip of the base branch of both."""
KEPT: dict[str, Any] = {"check_details": None}
CHECK = (
    "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id,"
    " read_at) SELECT gen_random_uuid(), %(org)s, %(repo)s, %(sha)s, 'check_run', 'workflow-' || (k %% %(flows)s),"
    " %(name)s || lpad(k::text, 4, '0'), 'completed', %(result)s, k, now() FROM generate_series(1, %(count)s) k"
)
"""`count` checks of the commit `sha` with one result, spread over `WORKFLOWS` workflows."""
REPLACED = "UPDATE hub.core_check SET read_at = now() WHERE repo_id = %s AND head_sha = %s"


class Asked:
    """A connection that keeps the statement `basered.read` ran and its values, for the plan of just that one."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection
        self.query, self.params = "", dict[str, Any]()

    def execute(self, query: str, params: dict[str, Any]) -> Any:
        self.query, self.params = query, params
        return self.connection.execute(query, params)


def _timed(call: Any, what: str, calls: int = CALLS) -> None:
    for _ in range(calls):
        started = time.perf_counter()
        call()
        measured(WORK, time.perf_counter() - started, what)


@pytest.mark.timing
def test_the_checks_of_a_red_base_are_read_by_index_at_production_volume(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    org, reader, now = ops.scene.org, ops.scene.reader.id, ops.hub.clock()
    volume = ROUTE_SEED.split(";")[0]  # the checks of older heads alone; the rest of that seed is of other statements
    for statement in (*SEED.split(";"), volume):
        if statement.strip():
            values = {"org": org, "user": reader, "now": now} if "%(" in statement else None
            owner.execute(statement, values)
    [(repo,)] = owner.execute("SELECT id FROM hub.core_repo WHERE full_name = 'dfxswiss/repo-25'").fetchall()
    owner.execute("UPDATE hub.core_branch SET head_sha = %s WHERE repo_id = %s AND name = 'develop'", (BASE, repo))
    for sha, name, result, count in (
        (HEAD, "red-", "failure", RED),
        (BASE, "red-", "failure", RED),
        (BASE, "other-", "success", TIP),
        (CLEAN, "red-", "success", RED),
    ):
        row = {"org": org, "repo": repo, "sha": sha, "name": name, "result": result, "count": count}
        owner.execute(CHECK, {**row, "flows": WORKFLOWS})
    quiet(migrated_db, "hub.core_repo", "hub.core_branch", "hub.core_pull", "hub.core_check")
    [(checks,)] = owner.execute("SELECT count(*) FROM hub.core_check").fetchall()
    assert checks >= 500_000
    expected = tuple((f"red-{k:04d}", basered.RED) for k in range(1, RED + 1))
    key = UUID(str(repo))
    with ops.hub.pool.connection() as connection:

        def read() -> None:
            assert basered.read(connection, key, HEAD, "develop", KEPT) == expected

        def nothing_red() -> None:
            assert basered.read(connection, key, CLEAN, "develop", KEPT) == ()

        _timed(read, "the first call after the seed", 1)
        _timed(read, f"{RED} red checks of {checks:,}")
        _timed(nothing_red, "a head without a red check")
        with owner.transaction():
            owner.execute(REPLACED, (repo, BASE))
            _timed(read, "beside a transaction that replaces the tip's results")
        asked = Asked(connection)
        assert basered.read(asked, key, HEAD, "develop", KEPT) == expected
        plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + asked.query, asked.params))
        print(plan)
        assert "Seq Scan on core_check" not in plan, plan
