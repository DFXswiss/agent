"""ADR-1191 section 6 for the statements that read the rows of the measuring runs (ADR-2852): the changed lines of a
pull request (`publish._CHANGES`, `publish._PUSHED_OUT`), what open pull requests hold (`publish._CARRIED`,
`publish._LEFT_OUT`) and the rows that had renewals (`renewal._TRIED`).

The volume: one repository with `ROWS` rows in its two lists, more than any has, the runs of `NIGHTS` nights with all of
them, and `RENEWALS` runs of `RENEWED` rows each since the last night. The pull request holds the newest `HELD` nights
and every renewal. No test judges a time (ADR-3753): each call goes to `tests/platform/hub/measured.py`, and the rows
`WORK measuring.changes`, `WORK measuring.carried` and `WORK measuring.tried` of the list take the slowest."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.dfx_app.pending import SERVES
from agent_hub.dfx_app.results import BASE, BRANCH
from agent_hub.measuring import publish, renewal
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.measuring.support import CORE
from tests.platform.hub.measuring.test_publish import NOW, ORG, TEST, TIME, Scene, scene
from tests.platform.hub.quiet import quiet

__all__ = ["scene"]
CALLS = 10
NIGHTS, HELD = 180, publish.RUNS
RENEWALS, RENEWED = 12, 100
ENDPOINTS, ROWS = 1500, 1900
LEAD = timedelta(hours=24)
_ISO = "to_char({} AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')"
_NIGHTS = (
    "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, night, state, commit_sha, number, created_at, ended_at,"
    " left_out) SELECT gen_random_uuid(), %(org)s, %(repo)s, repeat('a', 40), %(now)s::date - n, 'done',"
    " repeat('a', 40), CASE WHEN n < %(held)s THEN 7 ELSE 100 + n END, %(now)s - make_interval(days => n, hours => 7),"
    " %(now)s - make_interval(days => n, hours => 7), '{}' FROM generate_series(0, %(nights)s - 1) AS n"
)
_RENEWALS = (
    "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, state, commit_sha, number, created_at, ended_at,"
    " left_out) SELECT gen_random_uuid(), %(org)s, %(repo)s, repeat('a', 40), 'done', repeat('a', 40), 7,"
    " %(now)s - make_interval(mins => 30 * n), %(now)s - make_interval(mins => 30 * n), '{}'"
    " FROM generate_series(1, %(renewals)s) AS n"
)
_JOBS = (
    "INSERT INTO hub.measuring_job (id, org_id, run_id, kind, state, attempts, cores, seconds, waits_since, ended_at)"
    " SELECT id, org_id, id, 'enter', 'done', 1, 2, 60, created_at, ended_at FROM hub.measuring_run"
    " WHERE repo_id = %(repo)s"
)
_ROWS = (
    "INSERT INTO hub.measuring_row (org_id, run_id, list, entry, job_id, enter_job_id, report, verdict, at,"
    " milliseconds, was, becomes) SELECT x.org_id, x.id, x.list, x.entry, x.id, x.id, repeat('x', 100), 'pass',"
    " x.created_at, CASE WHEN x.times THEN 20.0 END,"
    f" x.entry || CASE WHEN x.times THEN ',10.0,' || {_ISO.format('%(old)s::timestamptz')} || ',,500,'"
    f" ELSE ',' || {_ISO.format('%(old)s::timestamptz')} || ',1.5,2,pass,' END,"
    f" x.entry || CASE WHEN x.times THEN ',20.0,' || {_ISO.format('x.created_at')} || ',,500,'"
    f" ELSE ',' || {_ISO.format('x.created_at')} || ',1.5,2,pass,' END"
    " FROM (SELECT m.org_id, m.id, m.created_at, k <= %(endpoints)s AS times,"
    " CASE WHEN k <= %(endpoints)s THEN 'response-times' ELSE 'test-results' END AS list,"
    " CASE WHEN k <= %(endpoints)s THEN 'GET /v1/volume/' || k ELSE 'hub/volume ' || k END AS entry"
    " FROM (SELECT *, CASE WHEN night IS NULL THEN row_number() OVER (PARTITION BY night ORDER BY created_at) END AS n"
    " FROM hub.measuring_run WHERE repo_id = %(repo)s) m CROSS JOIN generate_series(1, %(rows)s) AS k"
    " WHERE m.n IS NULL OR (k > (m.n - 1) * %(renewed)s AND k <= m.n * %(renewed)s)) x"
)
_LISTS = (
    "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at, blob_sha, written_at)"
    " SELECT %(org)s, %(repo)s, b, l, l || '.csv', repeat('d', 40), %(now)s, repeat('d', 40), %(now)s"
    " FROM unnest(ARRAY['develop', 'staging']) b, unnest(ARRAY['test-results', 'response-times']) l"
    " ON CONFLICT DO NOTHING"
)
_DEVELOP = (
    "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, duration, result, maximum)"
    " SELECT %(org)s, %(repo)s, b, CASE WHEN k <= %(endpoints)s THEN 'response-times' ELSE 'test-results' END,"
    " CASE WHEN k <= %(endpoints)s THEN 'GET /v1/volume/' || k ELSE 'hub/volume ' || k END, 'run', %(old)s,"
    " CASE WHEN k <= %(endpoints)s THEN 10.0 ELSE 1.5 END, CASE WHEN k > %(endpoints)s THEN 'pass' END,"
    " CASE WHEN k <= %(endpoints)s THEN 500.0 END"
    " FROM unnest(ARRAY['develop', 'staging']) b, generate_series(1, %(rows)s) AS k"
)
TABLES = ("hub.measuring_run", "hub.measuring_job", "hub.measuring_row", "hub.core_list", "hub.core_list_row")


@pytest.mark.timing
def test_the_rows_of_the_runs_are_read_at_volume(scene: Scene, migrated_db: HubDatabase) -> None:
    values: dict[str, Any] = {"org": ORG, "repo": scene.repo, "now": NOW, "old": NOW - timedelta(hours=60)}
    values |= {"nights": NIGHTS, "held": HELD, "renewals": RENEWALS, "renewed": RENEWED}
    values |= {"endpoints": ENDPOINTS, "rows": ROWS}
    with statement_budget.fixture_setup("volume"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for statement in (_NIGHTS, _RENEWALS, _JOBS, _ROWS, _LISTS, _DEVELOP):
            admin.execute(statement, values)
    scene.github.refs[BRANCH] = "a" * 40
    scene.pull()
    quiet(migrated_db, *TABLES)
    connection = scene.connection
    newest = connection.execute(
        "SELECT id FROM hub.measuring_run WHERE repo_id = %s AND night IS NOT NULL ORDER BY created_at DESC LIMIT 1",
        (scene.repo,),
    ).fetchone()
    assert newest is not None
    run = publish.Run(newest[0], ORG, scene.repo, CORE, "a" * 40, True, NOW, NOW)
    earlier = connection.execute(publish._OF_PULL, (ORG, scene.repo, 7, run.id, publish.RUNS - 1)).fetchall()
    runs: list[UUID] = [run.id, *(row[0] for row in earlier)]
    assert len(runs) == HELD + RENEWALS
    of_pull = HELD * ROWS + RENEWALS * RENEWED
    asked = (scene.repo, BASE, BASE, BASE, runs)
    for _ in range(CALLS):
        started = time.perf_counter()
        lines = connection.execute(publish._CHANGES, asked).fetchall()
        measured("measuring.changes", time.perf_counter() - started, f"{of_pull} lines")
        assert len(lines) == of_pull
    # as if two whole runs within `SERVES` no longer counted, which takes `RUNS` newer ones in that time: so none counts
    since = NOW - SERVES
    beyond = (ORG, scene.repo, 7, run.id, since, 0, since)
    for _ in range(CALLS):
        started = time.perf_counter()
        pushed_out = connection.execute(publish._PUSHED_OUT, beyond).fetchall()
        measured("measuring.changes", time.perf_counter() - started, f"_PUSHED_OUT, {2 * ROWS} lines")
        assert len(pushed_out) == ROWS
    assert publish._pushed_out(connection, run, 7, NOW) == set()
    found = publish.changes(connection, run, 7)
    assert (sum(map(len, found.lines.values())), len(found.earlier)) == (ROWS, RENEWALS * RENEWED)
    assert len(found.rows) == ROWS

    entries = [(TIME, f"GET /v1/volume/{k}") for k in range(1, ENDPOINTS + 1)]
    entries += [(TEST, f"hub/volume {k}") for k in range(ENDPOINTS + 1, ROWS + 1)]
    names, rows = (list(column) for column in zip(*entries, strict=True))
    merged = NOW - renewal.TAKEN_OVER
    wanted = (since, names, rows, scene.repo, BASE, ORG, scene.repo, merged, merged)
    for _ in range(CALLS):
        started = time.perf_counter()
        held = connection.execute(publish._CARRIED, wanted).fetchall()
        measured("measuring.carried", time.perf_counter() - started, f"_CARRIED, {len(held)} lines")
        started = time.perf_counter()
        kept = connection.execute(publish._LEFT_OUT, (ORG, scene.repo, [7])).fetchall()
        measured("measuring.carried", time.perf_counter() - started, "_LEFT_OUT")
        assert kept == [(7, {})]
    of_pulls = publish.carried(connection, ORG, scene.repo, entries, since=since, merged=merged)
    assert of_pulls == dict.fromkeys(entries, 7)

    for _ in range(CALLS):
        started = time.perf_counter()
        tried = renewal.tried(connection, ORG, scene.repo, LEAD, NOW)
        measured("measuring.tried", time.perf_counter() - started, f"{RENEWALS} renewals")
        assert len(tried) == RENEWALS * RENEWED
