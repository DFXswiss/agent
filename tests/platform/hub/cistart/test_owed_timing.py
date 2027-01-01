"""U-HUB-cistart (timing, ADR-1191): the statements of the jobs `cistart.owed` and `cistart.ended`, each start ordered
and each one ended stay within the maximum on every single call, on a real PostgreSQL, at a volume far above the real
one.

The estate is that of the routes' timing test (`test_routes_timing.seed`: 50 repositories with 1,000 pull requests each
and the starts of `VOLUME`), its measured repository made one whose light checks the platform runs, with `OPEN` open
pull requests reviewed clean, `CHECKS` checks on every head and the status `agent/ci` pending on every second one and
final from before the review on every fourth one, whose starts are then read too, so a pass finds more owed heads than
it takes (`jobs.PASS_LIMIT`). Every head has `CHECKS` check runs in the mirror as well, half of them of the aggregate's
name and the newest of those queued, so none of them says that the checks began, among 200,000 of other commits."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from agent_hub.cistart import jobs, store
from agent_hub.coordinator import light, light_begun
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import display
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS
from tests.platform.hub.cistart.test_routes_timing import REPO, SEEDED, seed
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.quiet import quiet

OPEN, CHECKS, CALLS = 500, 40, 20
MINE = "(SELECT id FROM hub.core_repo WHERE org_id = %(org)s AND full_name = %(repo)s)"
OWING = (
    "UPDATE hub.core_pull SET state = 'open', head_sha = 'e' || lpad(to_hex(number), 39, '0'), review1_count = 1,"
    " review1_result = 'no_defect', review1_head_sha = 'e' || lpad(to_hex(number), 39, '0'), mergeable = 'clean'"
    f" WHERE repo_id = {MINE} AND number <= %(pulls)s",
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at) SELECT gen_random_uuid(),"
    " org_id, repo_id, number, %(task)s, 'title', %(now)s FROM hub.core_pull"
    f" WHERE repo_id = {MINE} AND number <= %(pulls)s",
    "WITH r AS (INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id,"
    " at, run, passes, models, blockers, todos, hints) SELECT gen_random_uuid(), org_id, gen_random_uuid(), repo_id,"
    " number, 'review', head_sha, gen_random_uuid(), gen_random_uuid(), %(now)s, 1, 1, ARRAY['model-one'], 0, 0, 0"
    f" FROM hub.core_pull WHERE repo_id = {MINE} AND number <= %(pulls)s RETURNING id, org_id, repo_id, number,"
    " head_sha) INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects,"
    " author, at,"
    " read_at) SELECT gen_random_uuid(), org_id, repo_id, number, id, 1, head_sha, 'no_defect', 0, 'dev-one',"
    " %(now)s - interval '1 hour', %(now)s FROM r",
    "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, github_id, read_at)"
    " SELECT gen_random_uuid(), org_id, repo_id, head_sha, 'check_run', 'check-' || k, 'completed', k, %(now)s"
    f" FROM hub.core_pull, generate_series(1, %(checks)s) AS k WHERE repo_id = {MINE} AND number <= %(pulls)s",
    "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, github_id, read_at)"
    " SELECT gen_random_uuid(), org_id, repo_id, head_sha, 'status', %(status)s, 'pending', 1, %(now)s"
    f" FROM hub.core_pull WHERE repo_id = {MINE} AND number <= %(pulls)s AND number %% 2 = 0",
    "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
    " SELECT gen_random_uuid(), org_id, repo_id, head_sha, 'status', %(status)s, 'completed', 'success', 1,"
    f" %(now)s - interval '2 hours' FROM hub.core_pull WHERE repo_id = {MINE} AND number <= %(pulls)s"
    " AND number %% 4 = 1",
    f"UPDATE hub.core_repo SET github_id = 7 WHERE id = {MINE}",
    "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, status, fact_digest, seq,"
    " as_of, written_at, source, owner) SELECT number * 1000 + k, 7, head_sha, CASE WHEN k %% 2 = 0 THEN %(status)s"
    " ELSE 'check-' || k END, 3, %(app)s, CASE WHEN k = 2 THEN 'in_progress' ELSE 'queued' END, sha256('f'), 1,"
    " %(now)s, %(now)s, 'delivery', lower(split_part(%(repo)s, '/', 1)) FROM hub.core_pull,"
    f" generate_series(1, %(checks)s) AS k WHERE repo_id = {MINE} AND number <= %(pulls)s",
    "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, status, fact_digest, seq, as_of,"
    " written_at, source, owner) SELECT 10000000 + k, 8, md5(k::text) || '00000000', %(status)s, %(app)s, 'completed',"
    " sha256('f'), 1, %(now)s, %(now)s, 'delivery', 'other' FROM generate_series(1, 200000) AS k",
)


def _each_call(label: str, call: Callable[[], object]) -> None:
    took = []
    for _index in range(CALLS):
        started = time.perf_counter()
        call()
        took.append(time.perf_counter() - started)
    print(f"ms max {max(took) * 1000:.1f} {label}")
    assert max(took) < BOUND_SECONDS, (label, [round(value * 1000, 1) for value in took])


@pytest.mark.timing
def test_the_job_and_each_start_it_orders_stay_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = checkpoints.outbox.hub
    values = seed(checkpoints, owner) | {"pulls": OPEN, "checks": CHECKS, "status": light.STATUS}
    values |= {"app": display.app()[0]}
    for statement in OWING:
        owner.execute(statement, values)
    monkeypatch.setattr(light, "PLATFORM", {REPO: ("checks", "format")})
    quiet(migrated_db, *SEEDED, "hub.core_check", "hub.core_review", "hub.gh_check_run")
    now = hub.clock()

    def planned(statement: str, asked: dict[str, Any]) -> None:
        plan = "\n".join(str(row[0]) for row in owner.execute("EXPLAIN " + statement, asked).fetchall())
        print(plan)
        assert "seq scan on ci_start" not in plan.lower(), plan
        assert "seq scan on core_check" not in plan.lower(), plan
        assert "seq scan on gh_check_run" not in plan.lower(), plan

    planned(jobs.OWED[True], jobs.params(now))

    def owed() -> list[Any]:
        with transaction(hub.pool) as connection:
            return connection.execute(jobs.OWED[True], jobs.params(now)).fetchall()

    found = owed()
    assert len(found) == jobs.PASS_LIMIT
    _each_call("the heads owed a start", owed)
    org, wg, repo, number, head = found[0]
    one = {"org": org, "wg": wg, "repo": repo, "number": number, "head": head}
    planned(jobs.ORDER[True], jobs.params(now) | one | {"ident": uuid4(), "checks": ["checks"], "at": now})
    heads = iter(found)

    def ordered() -> None:
        with transaction(hub.pool) as connection:
            assert jobs.order(connection, next(heads), now, records=True)

    _each_call("a start ordered", ordered)
    [(kept,)] = owner.execute(f"SELECT {MINE}", values).fetchall()

    def begun() -> None:
        with transaction(hub.pool) as connection:
            assert light_begun.has_begun(connection, kept, 2, now, records=True)

    _each_call("whether the light checks of a head have begun", begun)
    owner.execute(
        "UPDATE hub.gh_check_run SET status = 'in_progress' WHERE repository_id = 7 AND id = %s", (3 * 1000 + CHECKS,)
    )

    def begun_by_run() -> None:
        with transaction(hub.pool) as connection:
            assert light_begun.has_begun(connection, kept, 3, now, records=True)

    _each_call("the same by the head's newest check run", begun_by_run)


@pytest.mark.timing
def test_the_end_of_outdated_starts_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The job `cistart.ended`: the search at its first pass, with `EXPIRED` starts that wait, and at rest, where it
    reads every open start of a current head and finds none; and the end of one start."""
    hub = checkpoints.outbox.hub
    seed(checkpoints, owner)
    quiet(migrated_db, *SEEDED)
    now = hub.clock()

    def search() -> list[Any]:
        with transaction(hub.pool) as connection:
            return store.outdated(connection, now, jobs.PASS_LIMIT)

    since = now - timedelta(seconds=store.OPEN_FOR_S)
    plan = "\n".join(
        str(row[0]) for row in owner.execute("EXPLAIN " + store.OUTDATED, (since, jobs.PASS_LIMIT)).fetchall()
    )
    print(plan)
    for table in ("ci_start", "core_pull"):
        assert f"seq scan on {table}" not in plan.lower(), plan
    found = search()
    assert len(found) == jobs.PASS_LIMIT
    _each_call("the outdated starts, many waiting", search)
    starts = iter(found)

    def ended() -> None:
        with transaction(hub.pool) as connection:
            assert store.end_outdated(connection, next(starts), now) == "not_open"

    _each_call("a start ended", ended)
    owner.execute(
        "UPDATE hub.ci_start SET state = 'expired', ended_at = %s WHERE state = 'open' AND id NOT IN"
        " (SELECT s.id FROM hub.ci_start s JOIN hub.core_repo r ON r.org_id = s.org_id AND r.full_name = s.repo"
        " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = s.number AND p.state = 'open'"
        " AND p.head_sha = s.head_sha WHERE s.state = 'open' AND s.created_at > %s)",
        (now, since),
    )
    quiet(migrated_db, "hub.ci_start")
    assert search() == []
    _each_call("the outdated starts, none waiting", search)
