"""U-HUB-workflowruns (timing, ADR-1191): every route of the starts and re-runs answers each call within 100 ms in the
hub's process, on a real PostgreSQL, at a volume far above the real one, and so does every statement of the routes and
of the job `workflowruns.send`.

The estate is `support.Estate` with

- `RUNS` ended runs of `AGENT` over 2,000 branches, every 20th on develop, and `STALE` unfinished ones whose end was
  lost (older than `slots.ENDED_AFTER`, which the slot must pass over by its index);
- `FORKS` unfinished runs of a fork's develop, newer than those, which are never develop's own;
- `OTHERS` runs of another repository;
- `REASONS` reasons of the mirror about runs of `AGENT`, which hide none: every 40th an open tie, every other one
  closed;
- `REQUESTS` ended requests of the organization, every fourth on develop, and `RECENT` refused ones on develop within
  the last two hours, which the slot's read must pass over.

Measured, `CALLS` calls each, by the auto-fix timing test's timer around the hub app's whole ASGI stack (`Timer`,
`Bench`), every one below 100 ms: a start stored, a start refused `run_active` with its audit row in a transaction of
its own, a start on the branch of a pull request, a re-run stored, a request shown with the run it made, and the newest
runs of the repository and of develop. A slow call writes the hub's line `hub.slow`, here from 100 ms on, with its
database, pool, thread and outbound time, and the test prints the slowest statements of the starts, `COMMIT` among them.
The job's statements are timed one by one on a connection of the hub's role. The plans of the reads are asserted to go
by index, never by a sequential scan."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits, timing
from agent_hub.workflowruns import jobs, slots, store, target
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.quiet import quiet

from .support import AGENT, APP, FORK, GITHUB, LEAD, SUITE, Estate

RUNS, STALE, FORKS, OTHERS, REQUESTS, RECENT = 300_000, 5_000, 5_000, 100_000, 100_000, 500
REASONS = 20_000
CALLS = 100
RUN = (
    "INSERT INTO hub.gh_workflow_run (id, owner, repository_id, head_sha, attempt, workflow_file, status, conclusion,"
    " linked_numbers, created_at, head_branch, head_repository_id, fact_digest, as_of, written_at, source)"
)
VOLUME = f"""
INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, owner, cause, seq, opened_at, closed_at,
  closed_seq, head_sha)
SELECT gen_random_uuid(), 'workflow_run', 1000000 + n, %(agent)s, 'dfxswiss',
  CASE WHEN n %% 40 = 0 THEN 'tie' ELSE 'failed' END, n, %(now)s - interval '1 hour',
  CASE WHEN n %% 40 = 0 THEN NULL ELSE %(now)s END, CASE WHEN n %% 40 = 0 THEN NULL ELSE n + 1 END,
  lpad(to_hex(n), 40, '0')
  FROM generate_series(1, %(reasons)s) n;
{RUN} SELECT 1000000 + n, 'dfxswiss', %(agent)s, lpad(to_hex(n), 40, '0'), 1, '.github/workflows/{SUITE}', 'completed',
  'failure', '{{}}', %(now)s - interval '1 hour' - n * interval '10 seconds',
  CASE WHEN n %% 20 = 0 THEN 'develop' ELSE 'feature-' || n %% 2000 END, %(agent)s, sha256('a'),
  %(now)s - interval '1 hour' - n * interval '10 seconds', %(now)s, 'read' FROM generate_series(1, %(runs)s) n;
{RUN} SELECT 2000000 + n, 'dfxswiss', %(agent)s, lpad(to_hex(n), 40, '0'), 1, '.github/workflows/{SUITE}', 'queued',
  NULL, '{{}}', %(now)s - interval '80 hours' - n * interval '10 seconds', 'develop', %(agent)s, sha256('a'),
  %(now)s - interval '80 hours' - n * interval '10 seconds', %(now)s, 'read' FROM generate_series(1, %(stale)s) n;
{RUN} SELECT 4000000 + n, 'dfxswiss', %(agent)s, lpad(to_hex(n), 40, '0'), 1, '.github/workflows/{SUITE}', 'queued',
  NULL, '{{}}', %(now)s - n * interval '1 second', 'develop', {FORK}, sha256('a'), %(now)s - n * interval '1 second',
  %(now)s, 'read' FROM generate_series(1, %(forks)s) n;
{RUN} SELECT 3000000 + n, 'dfxswiss', %(app)s, lpad(to_hex(n), 40, '0'), 1, '.github/workflows/pr.yml', 'in_progress',
  NULL, '{{}}', %(now)s - n * interval '1 second', 'develop', %(app)s, sha256('a'), %(now)s - n * interval '1 second',
  %(now)s, 'read' FROM generate_series(1, %(others)s) n;
INSERT INTO hub.workflow_run_request (id, org_id, repo, action, workflow, branch, head_sha, heavy, actor_id,
  idempotency_key, state, reason, created_at, claimed_at, ended_at)
SELECT gen_random_uuid(), %(org)s, '{AGENT}', 'start', '{SUITE}', CASE WHEN n %% 4 = 0 THEN 'develop' ELSE 'main' END,
  '{LEAD}', true, %(user)s, 'volume-' || n, 'sent', NULL, %(now)s - interval '3 hours' - n * interval '1 minute',
  %(now)s - interval '3 hours', %(now)s - interval '3 hours' FROM generate_series(1, %(requests)s) n;
INSERT INTO hub.workflow_run_request (id, org_id, repo, action, workflow, branch, head_sha, heavy, actor_id,
  idempotency_key, state, reason, created_at, ended_at)
SELECT gen_random_uuid(), %(org)s, '{AGENT}', 'start', '{SUITE}', 'develop', '{LEAD}', true, %(user)s, 'recent-' || n,
  'refused', 'runs_unknown', %(now)s - n * interval '5 seconds', %(now)s FROM generate_series(1, %(recent)s) n
"""
FREE = (
    "UPDATE hub.workflow_run_request SET state = 'refused', reason = 'expired', ended_at = now(), claimed_at = NULL"
    " WHERE state = 'queued'"
)
SEEDED = ("hub.gh_workflow_run", "hub.workflow_run_request", "hub.gh_sync_reason")


def prepare(
    estate: Estate, owner: psycopg.Connection[Any], database: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> Bench:
    """Seed the volume, one shown request with its run, and put the timer around the app (module docstring). The volume
    gets its statistics before the first request reads it, as a served table has them."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    monkeypatch.setattr(timing, "SLOW_SECONDS", BOUND_SECONDS)
    now, admin = estate.hub.clock(), estate.scene.admin
    values = {"agent": GITHUB[AGENT], "app": GITHUB[APP], "now": now, "org": estate.org, "user": admin.id}
    counts = {"runs": RUNS, "stale": STALE, "forks": FORKS, "others": OTHERS, "requests": REQUESTS, "recent": RECENT}
    counts |= {"reasons": REASONS}
    for statement in VOLUME.split(";\n"):
        owner.execute(statement, values | counts)
    quiet(database, *SEEDED)
    shown = estate.start(admin, branch="staging")[1]["id"]
    owner.execute(
        "UPDATE hub.workflow_run_request SET state = 'sent', claimed_at = %s, ended_at = %s WHERE id = %s",
        (now, now, shown),
    )
    made, active = estate.run(branch="staging", ago=timedelta(0)), estate.run(branch="main", status="in_progress")
    failed = estate.run()
    estate.pull(7, name=AGENT)
    owner.execute("UPDATE hub.core_pull SET read_at = %s", (now + timedelta(days=1),))  # the clock moves with each call

    def started() -> None:
        assert ok(_post({"action": "start", "workflow": SUITE, "branch": "develop"}))["state"] == "queued"

    def on_a_pull() -> None:
        body = ok(_post({"action": "start", "workflow": "platform-static.yml", "branch": "feature"}))
        assert (body["state"], body["number"]) == ("queued", 7)

    def refused() -> None:
        answer = _post({"action": "start", "workflow": SUITE, "branch": "main"})
        assert answer.json()["detail"] == {"reason": "run_active", "run_id": active}, answer.text

    def reran() -> None:
        assert ok(_post({"action": "rerun", "run_id": failed}))["run_id"] == failed

    def _post(body: dict[str, Any]) -> Any:
        estate.hub.clock.advance(1)  # no two signed requests carry the same time
        key = f"timing-{estate.hub.clock().timestamp():.0f}"
        sent = {"repo": AGENT, "idempotency_key": key, **body}
        return admin.browser.post(f"/v1/orgs/{estate.org}/workflow-run-requests", json=sent, extensions=NOT_CONTRACT)

    def request() -> None:
        estate.hub.clock.advance(1)
        assert ok(admin.browser.get(f"/v1/orgs/{estate.org}/workflow-run-requests/{shown}"))["run"]["id"] == made

    def listed(**query: str) -> Any:
        def call() -> None:
            estate.hub.clock.advance(1)
            path = f"/v1/orgs/{estate.org}/workflow-runs"
            body = ok(admin.browser.get(path, params={"repo": AGENT, **query}, extensions=NOT_CONTRACT))
            assert (len(body["runs"]), body["cut"], body["current"]) == (store.SHOWN, True, True)

        return call

    timer = Timer(estate.hub.app.middleware_stack)
    monkeypatch.setattr(estate.hub.app, "middleware_stack", timer)
    bench = Bench(estate.checkpoints, timer)
    path = "/v1/orgs/{org}/workflow-run"
    bench.routes = {
        f"POST {path}-requests (start)": started,
        f"POST {path}-requests (start, pull request)": on_a_pull,
        f"POST {path}-requests (run_active)": refused,
        f"POST {path}-requests (rerun)": reran,
        f"GET {path}-requests/{{request}}": request,
        f"GET {path}s": listed(),
        f"GET {path}s (branch)": listed(branch="develop"),
    }
    bench.resets = dict.fromkeys(bench.routes, lambda: owner.execute(FREE))
    return bench


def slowest(route: str, count: int = 5) -> list[tuple[str, int, float]]:
    """The statements of the requests of `route` with the longest single run: text, count and that run in ms."""
    found = [item for item in timing.TIMINGS.snapshot().statements if item.owner.endswith(route)]
    found.sort(key=lambda item: item.largest, reverse=True)
    return [(item.shape.text, item.count, round(item.largest * 1000, 1)) for item in found[:count]]


def reopened(owner: psycopg.Connection[Any], now: datetime) -> tuple[Any, Any]:
    """A request that waits and one whose claim is older than `jobs.STUCK`: the rows the job's statements change."""
    found = owner.execute("SELECT id FROM hub.workflow_run_request WHERE state = 'sent' LIMIT 2").fetchall()
    queued, claimed = found[0][0], found[1][0]
    reopen = "UPDATE hub.workflow_run_request SET state = %s, claimed_at = %s, ended_at = NULL WHERE id = %s"
    owner.execute(reopen, ("queued", None, queued))
    owner.execute(reopen, ("claimed", now - 2 * jobs.STUCK, claimed))
    return queued, claimed


def statements(estate: Estate, owner: psycopg.Connection[Any], now: datetime) -> dict[str, tuple[str, Any]]:
    """The statements on the two tables with the parameters the routes and the job give them."""
    of = {"github": GITHUB[AGENT], "owner": "dfxswiss", "branch": "develop"}
    asked = {"org": estate.org, "repo": AGENT, "branch": "develop", "without": slots.NOBODY, "file": SUITE}
    files = [slots.PATH + SUITE, slots.PATH + "test.yml"]
    run = {"run": 1_000_500, "attempt": 0}
    queued, claimed = reopened(owner, now)
    return {
        "STARTED": (
            slots.STARTED,
            {**of, "since": now - timedelta(minutes=5), "until": now, "file": slots.PATH + SUITE},
        ),
        "MADE": (slots.MADE, {**of, "made": run["run"]}),
        "UNSETTLED": (slots.UNSETTLED, {**of, "since": now - slots.ENDED_AFTER}),
        "RERUN": (slots.RERUN, {**of, **run}),
        "REQUESTS": (
            slots.REQUESTS,
            {**asked, "since": now - slots.REQUESTS_SINCE, "heavy": True, "limit": slots.REQUESTS_MAX},
        ),
        "RUNS": (slots.RUNS, {**of, "since": now - slots.ENDED_AFTER, "files": files}),
        "KEPT": (store.KEPT, (AGENT, run["run"], "dfxswiss", GITHUB[AGENT])),
        "RUN_BRANCH": (target.RUN_BRANCH, (run["run"], "dfxswiss", GITHUB[AGENT], GITHUB[AGENT])),
        "NEWEST": (store.NEWEST, {**of, "limit": store.SHOWN + 1}),
        "NEWEST_OF_BRANCH": (store.NEWEST_OF_BRANCH, {**of, "limit": store.SHOWN + 1}),
        "REPEATED": (store.REPEATED, (estate.org, estate.scene.admin.id, "volume-77")),
        "ONE": (store.ONE, (queued, estate.org)),
        "QUEUED": (jobs.QUEUED, (jobs.LIMIT,)),
        "HELD": (jobs.HELD, (queued,)),
        "CLAIM": (jobs.CLAIM, (now, LEAD, queued)),
        "END": (jobs.END, ("sent", None, 1_000_500, now, claimed, "claimed")),
        "SETTLE": (jobs.SETTLE, {"now": now, "before": now - jobs.STUCK, "limit": jobs.LIMIT}),
    }


@pytest.mark.timing
def test_every_route_and_statement_stays_below_100_ms(
    estate: Estate, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = prepare(estate, owner, migrated_db, monkeypatch)
    quiet(migrated_db, *SEEDED)
    over: dict[str, list[float]] = {}
    for name in bench.routes:
        durations = bench.measure(name, calls=CALLS)
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
        over[name] = [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
    print("slowest statements of the starts", slowest("/workflow-run-requests"))
    with estate.hub.pool.connection() as connection:
        for name, (sql, params) in statements(estate, owner, estate.hub.clock()).items():
            plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + sql, params).fetchall())
            print(f"plan {name}\n{plan}")
            assert "Seq Scan" not in plan, (name, plan)
            assert name != "RUNS" or "gh_workflow_run_open" in plan, plan  # never the whole primary key
            taken = []
            for _ in range(CALLS):
                with connection.transaction(force_rollback=True):
                    begun = time.perf_counter()
                    connection.execute(sql, params)
                    taken.append(time.perf_counter() - begun)
            print("ms max", name, round(max(taken) * 1000, 1))
            over[name] = [round(value * 1000, 1) for value in taken if value >= BOUND_SECONDS]
    assert not any(over.values()), {name: found for name, found in over.items() if found}
