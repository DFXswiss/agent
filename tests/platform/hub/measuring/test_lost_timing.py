"""ADR-1191 section 6 for the two routes a device loses the VM of a measuring run on (ADR-2852): the start a restarted
runner sends with a new claim, and the report of a loss. Both write the loss (`store._lose`) into `hub.measuring_job`,
whose index `measuring_job_lost` takes the row then. `TRIES` requests run one after the other, beside the runs of
`NIGHTS` nights of the same organization with `JOBS` VMs and `ROWS` rows each, as many as the five repositories have in
one night. The device that reports the loss has finished all but one of the most rows a VM may have, each with the
longest line. The job that looks for a run that stands still runs beside the same volume, and so does the read of the
VMs that wait for a device, with five runs under way. The tests judge no time:
marked `timing`, they run only in a measuring run (CONTRIBUTING, "Tests marked
`timing`"), whose script enters what the hub recorded and fails for a statement over the bound."""

from __future__ import annotations

import time
from datetime import timedelta
from functools import partial
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.measuring import place, renewal, rules, standstill, store
from tests.platform.hub import statement_budget
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.measuring.test_place import later, line, run_of, scene, written
from tests.platform.hub.quiet import quiet

__all__ = ["scene"]
TRIES = 10
NIGHTS, JOBS, ROWS = 180, 420, 1900
_RUNS = (
    "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, night, state, reason, created_at, ended_at)"
    " SELECT gen_random_uuid(), %(org)s, %(repo)s, repeat('a', 40), %(now)s::date - n, 'failed', 'nothing_measured',"
    " %(now)s - make_interval(days => n), %(now)s - make_interval(days => n, hours => -5)"
    " FROM generate_series(1, %(nights)s) AS n"
)
_JOBS = (
    "INSERT INTO hub.measuring_job (id, org_id, run_id, kind, state, attempts, cores, seconds, device_id, session_id,"
    " placed_at, claim, started_at, lost_started_at, losses, waits_since, ended_at)"
    " SELECT gen_random_uuid(), r.org_id, r.id, 'test', 'done', 1, 2, n, %(device)s, %(repo)s, r.created_at,"
    " gen_random_uuid(), r.created_at, CASE WHEN n %% 10 = 0 THEN r.created_at END, (n %% 10 = 0)::integer,"
    " r.created_at, r.ended_at FROM hub.measuring_run r, generate_series(1, %(jobs)s) AS n WHERE r.repo_id = %(repo)s"
)
_SOURCES = (
    "INSERT INTO hub.measuring_source (org_id, job_id, placement, wanted, asked_at)"
    " SELECT org_id, id, 1, false, started_at FROM hub.measuring_job WHERE session_id = %(repo)s"
)
_ROWS = (
    "INSERT INTO hub.measuring_row (org_id, run_id, list, entry, job_id, report, verdict, at)"
    " SELECT j.org_id, j.run_id, 'response-times', 'GET /v1/' || j.n || '/' || k, j.id, repeat('x', 100), 'pass',"
    " j.ended_at FROM (SELECT *, row_number() OVER (PARTITION BY run_id ORDER BY id) AS n FROM hub.measuring_job"
    " WHERE session_id = %(repo)s) j, generate_series(1, %(rows)s) AS k WHERE (j.n - 1) * 5 + k <= %(rows)s AND k <= 5"
)
STOPS = 2000
_STOPPED = (
    "INSERT INTO hub.measuring_job (id, org_id, run_id, kind, state, attempts, cores, seconds, device_id, placed_at,"
    " claim, started_at, waits_since, ended_at, reason)"
    " SELECT gen_random_uuid(), %(org)s, gen_random_uuid(), 'test', 'unfinished', 1, 2, 60, %(device)s, %(now)s,"
    " gen_random_uuid(), %(now)s, %(now)s, %(now)s - make_interval(secs => n), 'stopped'"
    " FROM generate_series(1, %(stops)s) AS n"
)


REPOS = 5
_NIGHT = (
    "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, night, state, created_at)"
    " SELECT gen_random_uuid(), %(org)s, repo, repeat('a', 40), CASE WHEN n > 1 THEN %(now)s::date END, 'measuring',"
    " %(now)s FROM unnest(%(repos)s::uuid[]) WITH ORDINALITY AS t(repo, n)"
)
"""A run under way of each repository, the first one a renewal, whose VMs may be urgent."""
_WAITING = (
    "INSERT INTO hub.measuring_job (id, org_id, run_id, kind, state, cores, seconds, waits_since)"
    " SELECT gen_random_uuid(), r.org_id, r.id, 'test', 'waiting', (ARRAY[2, 4, 8])[1 + n %% 3], n, %(now)s"
    " FROM hub.measuring_run r, generate_series(1, %(jobs)s) AS n WHERE r.repo_id = ANY(%(repos)s::uuid[])"
)
_OPEN = (
    "INSERT INTO hub.measuring_row (org_id, run_id, list, entry, job_id)"
    " SELECT j.org_id, j.run_id, 'test-results', 'run ' || j.n || '/' || k, j.id FROM (SELECT w.*, row_number() OVER"
    " (PARTITION BY w.run_id ORDER BY w.id) AS n FROM hub.measuring_job w JOIN hub.measuring_run r ON r.id = w.run_id"
    " WHERE r.repo_id = ANY(%(repos)s::uuid[])) j, generate_series(1, 5) AS k WHERE (j.n - 1) * 5 + k <= %(rows)s"
)
_LISTED = (
    "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, result)"
    " SELECT r.org_id, r.repo_id, b.branch, w.list, w.entry, 'run',"
    " %(now)s - make_interval(mins => abs(hashtext(w.entry)) %% 4000), 'pass' FROM hub.measuring_row w"
    " JOIN hub.measuring_run r ON r.id = w.run_id, (VALUES ('develop'), ('staging')) AS b(branch)"
    " WHERE r.repo_id = ANY(%(repos)s::uuid[])"
)


@pytest.mark.timing
def test_the_queue_of_the_repositories_at_volume(scene: Moves, migrated_db: HubDatabase) -> None:
    """The read of the waiting VMs, as each pass of `measuring.place` asks it, and the end of a run that lacks a source:
    `REPOS` runs under way with `JOBS` VMs and `ROWS` rows each, five times what production has, beside the nights
    before. The slowest read is the row `WORK measuring.waiting`, the end the row `WORK measuring.unsourced`
    (`tests.platform.hub.measured`)."""
    repos, now = [UUID(uuid7()) for _ in range(REPOS)], scene.now()
    values = {"org": UUID(scene.desk.org), "repo": UUID(uuid7()), "repos": repos, "device": UUID(scene.room.id)}
    counts = {"now": now, "nights": NIGHTS, "jobs": JOBS, "rows": ROWS}
    with statement_budget.fixture_setup("queue"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for statement in (_RUNS, _JOBS, _SOURCES, _ROWS, _NIGHT, _WAITING, _OPEN, _LISTED):
            admin.execute(statement, {**values, **counts})
    quiet(
        migrated_db,
        *("hub.measuring_run", "hub.measuring_job", "hub.measuring_source", "hub.measuring_row", "hub.core_list_row"),
    )
    with transaction(scene.context.pool) as connection:
        for _ in range(TRIES):
            started = time.perf_counter()
            found = store.waiting(connection, place.PER_PASS, now - timedelta(minutes=5), renewal.urgent(now))
            measured("measuring.waiting", time.perf_counter() - started, f"{REPOS * JOBS} VMs of {REPOS} runs wait")
            assert len({job.run_id for job in found}) == REPOS
        placed = store.place(connection, found[0].id, UUID(scene.room.id), now, UUID(uuid7()))
        assert placed is not None
        started = time.perf_counter()
        told = store.unsourced(connection, placed.job_id, placed.number, repos[1], "source_http_404", now=now)
        measured("measuring.unsourced", time.perf_counter() - started, f"a run with {JOBS} VMs lacks a source")
        assert told == [UUID(scene.room.id)]


@pytest.fixture
def lost(scene: Moves, migrated_db: HubDatabase) -> list[store.Placement]:
    """`TRIES` started VMs of one run on the device `scene.room`, beside the volume (written without triggers)."""
    entries = [[("response-times", f"GET /v1/{vm}/{n}") for n in range(rules.MAX_ROWS)] for vm in range(TRIES)]
    run_of(scene, *(store.Planned(rules.TIME, 2, 60, tuple(rows)) for rows in entries))
    device, now = UUID(scene.room.id), scene.now()
    values = {"org": UUID(scene.desk.org), "repo": UUID(uuid7()), "device": device, "now": now}
    counts = {"nights": NIGHTS, "jobs": JOBS, "rows": ROWS}
    with statement_budget.fixture_setup("lost"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for statement in (_RUNS, _JOBS, _SOURCES, _ROWS):
            admin.execute(statement, {**values, **counts})

    def begin(connection: store.Connection) -> list[store.Placement]:
        found = []
        for job in store.waiting(connection, TRIES):
            placed = store.place(connection, job.id, device, now, UUID(uuid7()))
            assert placed is not None
            assert store.claim(connection, placed, UUID(uuid7()), now) == "first"
            found.append(placed)
        return found

    placements = written(scene, begin)
    assert len(placements) == TRIES
    quiet(migrated_db, "hub.measuring_run", "hub.measuring_job", "hub.measuring_source", "hub.measuring_row")
    return placements


def answered(scene: Moves, path: str, placements: list[store.Placement], bodies: list[dict[str, Any]]) -> list[Any]:
    """The answer of the device's request for each placement, the time of each printed."""
    client, answers, durations = scene.fleet.client(scene.room), [], []
    for placement, body in zip(placements, bodies, strict=True):
        address = path.format(placement.job_id)
        started = time.perf_counter()
        response = client.post(address, json={"placement": placement.number, **body})
        durations.append(time.perf_counter() - started)
        assert response.status_code == 200, response.text
        answers.append(response.json())
    print("ADR-1191", path, "ms:", [round(seconds * 1000, 1) for seconds in durations])
    reasons = "SELECT count(*) FROM hub.measuring_job WHERE state = 'waiting' AND lost_started_at IS NOT NULL"
    assert scene.desk.rows(reasons) == [(TRIES,)]
    return answers


@pytest.mark.timing
def test_the_start_of_a_restarted_runner_at_volume(scene: Moves, lost: list[store.Placement]) -> None:
    answers = answered(scene, "/v1/device/measuring-jobs/{}/start", lost, [{"claim": uuid7()} for _ in lost])
    assert answers == [{"order": None}] * TRIES


@pytest.mark.timing
def test_the_report_of_a_lost_vm_at_volume(scene: Moves, lost: list[store.Placement]) -> None:
    bodies = []
    for placement in lost:
        rows = written(scene, partial(store.open_rows, job_id=placement.job_id))
        lines = [line(row, size=rules.MAX_LINE_BYTES) for row in rows[1:]]
        bodies.append({"outcome": "lost", "reason": "vm_lost", "rows": lines})
    answers = answered(scene, "/v1/device/measuring-jobs/{}/end", lost, bodies)
    assert answers == [{"taken": True}] * TRIES


@pytest.mark.timing
@pytest.mark.parametrize("stops", [0, STOPS])
def test_the_pass_that_looks_for_a_standstill_at_volume(
    scene: Moves, migrated_db: HubDatabase, lost: list[store.Placement], stops: int
) -> None:
    """The look of the job `measuring.night` beside the same volume: a pass that finds nothing, one that finds a run.
    With `stops` as many claimed VMs that a stop ended before they were there lie before the last end it looks for."""
    values = {"org": UUID(scene.desk.org), "device": UUID(scene.room.id), "now": scene.now(), "stops": stops}
    with statement_budget.fixture_setup("stopped"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute(_STOPPED, values)
    quiet(migrated_db, "hub.measuring_job")
    durations = []
    for noticed, wait in ((0, timedelta()), (1, rules.STANDS), (0, timedelta())):
        later(scene, wait)
        started = time.perf_counter()
        assert standstill.watch(scene.context) == noticed
        durations.append(time.perf_counter() - started)
    print("ADR-1191 standstill.watch ms:", [round(seconds * 1000, 1) for seconds in durations])
    started = time.perf_counter()
    standstill.moved(scene.context, job=lost[0].job_id)  # the look after an event, while the run stands still
    print("ADR-1191 standstill.moved ms:", round((time.perf_counter() - started) * 1000, 1))


@pytest.mark.timing
@pytest.mark.usefixtures("lost")
def test_the_error_of_a_standstill_and_the_last_refusal_at_volume(scene: Moves) -> None:
    """Beside the same volume: the read of the last refusal, with every VM of the run given back, and the error kept at
    the run with its frame, another one each time, which reads the run again under its lock and writes it."""
    given = "UPDATE hub.measuring_job SET state = 'waiting', refused_at = %s, refused_why = 'no_capacity'"
    given += ", device_id = NULL, placed_at = NULL, claim = NULL, started_at = NULL WHERE state = 'placed'"
    scene.desk.execute(given, scene.now())
    times = standstill._times(scene.now())
    reads, writes = list[float](), list[float]()
    for number in range(TRIES):
        with transaction(scene.context.pool) as connection:
            [run] = [standstill.Run(*row) for row in connection.execute(standstill._UNDER_WAY, times).fetchall()]
            asked = {"run": run.id, "org": run.org_id, "moved": scene.now() - timedelta(days=1)}
            started = time.perf_counter()
            assert connection.execute(standstill._REFUSED, asked).fetchone() == ("no_capacity", True)
            reads.append(time.perf_counter() - started)
        started = time.perf_counter()
        assert standstill._keep_code(scene.context, run, f"error_{number}", times, tells=True)
        writes.append(time.perf_counter() - started)
    print("ADR-1191 standstill._REFUSED ms:", [round(seconds * 1000, 1) for seconds in reads])
    print("ADR-1191 standstill._keep_code ms:", [round(seconds * 1000, 1) for seconds in writes])
