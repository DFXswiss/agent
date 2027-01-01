"""ADR-4716: the lane jobs under a load like production's, on a real PostgreSQL, the rate of the fold, and that a crash
of the mirror process loses no report.

`test_the_lanes_keep_up_while_every_other_job_waits_for_a_lock` runs the hub's jobs as the hub does (`HubJobs`), the
harder of the two cases: the lanes share the interpreter with every other job, as while no mirror process runs.
For `SECONDS` seconds

- GitHub's deliveries arrive at `DELIVERIES_PER_HOUR` with a burst of `BURST` every `BURST_S`, both kinds of hook;
- another transaction holds the global audit lock nearly all the time (`HOLD_S` of every `HOLD_S` + `GAP_S`);
- every registered job beside the lanes and the six of `BRIEFLY` runs at its own interval and waits for that lock
  without a bound, so the job runner's threads and connections are taken;
- executors report their GitHub budgets, `REPORTS_PER_S` a second, through the real route;
- GitHub's double answers the reconciliations of `REPOS` repositories, whose pull requests go on changing. The hub's
  clock runs `SCALE` times as fast as the wall, so every pause of a lane counts `SCALE` times in the ages of the
  reconciliations and of the reports, and the bound of a minute lies well within the run.

The figures are printed (`pytest -s`): the longest time a delivery waited for the projector, the oldest reconciliation
and the longest time a report waited for its fold, the last two in the hub's time. Every delivery and every report
counts, also those still waiting at the end, and a repository counts from the start of the lanes until it was reconciled
for the first time.

The test is not marked `timing` (ADR-3753): its bounds are no speed of a request, a page or a statement, but the ages at
which a build of merge facts stops taking the mirror's answer, and jobs that wait behind others exceed them by far."""

from __future__ import annotations

import asyncio
import dataclasses
import signal
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.db.pool import open_pool, transaction
from agent_hub.github_budgets import jobs as budget_jobs
from agent_hub.jobs import Job, check_jobs
from agent_hub.mirror import LANE_JOBS
from agent_hub.mirror.standin import HubJobs, StandIn, apart
from agent_hub.pulls import core_repos, reader, store, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.github_app import GitHubApp
from agent_hub.registry import JOBS, concat_sequences
from tests.platform.hub import installation
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.ghmirror.support import both, double, pull, stored
from tests.platform.hub.held_lock import brief, held
from tests.platform.hub.mirror.support import until
from tests.platform.hub.mirror.test_server import Process
from tests.platform.hub.monitoring.github_capacity_volume import largest_reports
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_github_budgets import item, report
from tests.platform.hub.pulls.github_double import FakeBranch, FakePull, FakeRepo, GitHub, check_run

SECONDS = 30.0
SCALE = 8
DELIVERIES_PER_HOUR = 5_000
BURST, BURST_S = 65, 7.0
HOLD_S, GAP_S = 1.0, 0.01
REPOS = 8
REPORTS_PER_S = 1.2
"""Twelve devices, each with a report every 10 seconds."""
BRIEFLY = frozenset(
    {
        "pulls.merge_obligations",
        "attention.recheck",
        "models.access_children",
        "models.access_pending",
        "models.access_review",
        "monitor.sweep",
    }
)
"""The jobs of ADR-4716 section 7 that run as they are; its seventh, `openpulls.sweep`, waits here like all others,
which is the harder case."""
PROJECTED_S = 2.0
RECONCILED_S = 120.0
FOLDED_S = 60.0
ORG = "01a2a000-0000-7000-8000-0000000000f1"
BACKLOG = 40_000
HOUR_S = 3600.0


class Fast:
    """The hub's clock, `SCALE` times as fast as the wall."""

    def __init__(self) -> None:
        self._began = time.monotonic()

    def __call__(self) -> datetime:
        return FIXED_NOW + timedelta(seconds=(time.monotonic() - self._began) * SCALE)


def world() -> GitHub:
    """`REPOS` coordinated repositories with two open pull requests each."""
    github = GitHub()
    for index in range(REPOS):
        pulls = {
            number: FakePull(number, f"{index:02x}{number:02x}" * 10, contexts=[check_run("test", number)])
            for number in (1, 2)
        }
        branches = {"develop": FakeBranch("d" * 40), "main": FakeBranch("e" * 40)}
        github.repos[f"dfxswiss/load-{index}"] = FakeRepo(github_id=9000 + index, branches=branches, pulls=pulls)
    return github


@contextmanager
def lock_held_nearly_always(database: HubDatabase) -> Iterator[None]:
    ended = threading.Event()

    def hold() -> None:
        with database.admin() as connection:
            while not ended.is_set():
                with connection.transaction():
                    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
                    ended.wait(HOLD_S)
                time.sleep(GAP_S)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    try:
        yield
    finally:
        ended.set()
        thread.join(10)


class Seen:
    """What a session of its own sees of the lanes' work, every few milliseconds."""

    def __init__(self, database: HubDatabase, clock: Fast) -> None:
        self._database, self._clock = database, clock
        self._ended = threading.Event()
        self._thread = threading.Thread(target=self._look, daemon=True)
        self.stored: dict[int, float] = {}
        """The deliveries no look saw projected yet, with the time each was stored."""
        self.lags: list[float] = []
        self.ages: list[float] = []
        self.began: datetime | None = None
        """When the lanes began, in the hub's time: the age of a repository that was never reconciled counts from it."""
        self.waits: dict[int, float] = {}
        """How long each report was seen waiting, in the hub's time; one that is never folded goes on counting."""
        self._arrived: dict[int, float] = {}

    def __enter__(self) -> Seen:
        self._thread.start()
        return self

    def __exit__(self, *_error: object) -> None:
        self._ended.set()
        self._thread.join(10)

    def _look(self) -> None:
        with self._database.admin() as connection:
            while not self._ended.is_set():
                self._projected(connection)
                self._folded(connection)
                self._reconciled(connection)
                time.sleep(0.02)

    def _projected(self, connection: psycopg.Connection[Any]) -> None:
        row = connection.execute("SELECT seq FROM hub.gh_position WHERE name = 'projector'").fetchone()
        now = time.monotonic()
        assert row is not None
        for seq in [seq for seq in list(self.stored) if seq <= row[0]]:
            self.lags.append(now - self.stored.pop(seq))

    def _folded(self, connection: psycopg.Connection[Any]) -> None:
        rows = connection.execute("SELECT id FROM hub.github_budget_report").fetchall()
        now = time.monotonic()
        there = {int(row[0]) for row in rows}
        for found in there:
            self.waits[found] = (now - self._arrived.setdefault(found, now)) * SCALE

    def _reconciled(self, connection: psycopg.Connection[Any]) -> None:
        began = self.began
        if began is None:
            return
        now = self._clock()
        rows = connection.execute("SELECT reconciled_at FROM hub.core_repo WHERE org_id = %s", (ORG,)).fetchall()
        # a repository not reconciled yet counts from the start of the lanes, so a late first one breaks the bound too
        self.ages.append(max((now - (row[0] or began)).total_seconds() for row in rows))


def contending(job: Job, passes: list[float]) -> Job:
    """A registered job whose pass waits for the audit lock without a bound."""

    def run(context: Any) -> None:
        began = time.monotonic()
        with transaction(context.pool) as connection:
            connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        passes.append(time.monotonic() - began)

    return Job(job.name, job.interval_seconds, run, initial_delay_seconds=min(job.initial_delay_seconds, 1.0))


def drive(watch: Watch, writer: psycopg.Connection[Any], github: GitHub, seen: Seen, clock: Fast) -> tuple[int, int]:
    """The arrivals of the module docstring for `SECONDS`, and then no longer than `PROJECTED_S` until the last delivery
    is projected; the deliveries and the reports stored."""
    began = time.monotonic()
    count = bursts = reports = 0

    def deliver(number: int) -> int:
        sent = both("pull_request", gh.pull_request(double(), pull(number), "opened", 2000 + number))
        for each in sent:
            seq = stored(writer, each, clock())
            seen.stored[seq] = time.monotonic()
        return len(sent)

    while (passed := time.monotonic() - began) < SECONDS:
        if passed >= bursts * BURST_S:
            bursts += 1
            for _ in range(BURST // 2 + 1):
                count += deliver(count + 1)
        if count - bursts * (BURST // 2 + 1) * 2 < passed * DELIVERIES_PER_HOUR / HOUR_S:
            count += deliver(count + 1)
        if reports < passed * REPORTS_PER_S:
            reports += 1
            sent = item(watch, 4000, counted={"read": 5}, held={"read": 1}, longest={"read": 3})
            assert report(watch, watch.shared, sent).status_code == 200
            changed = github.repos[f"dfxswiss/load-{reports % REPOS}"].pulls[1]
            changed.title, changed.updated = f"Changed {reports}", clock().strftime("%Y-%m-%dT%H:%M:%SZ")
        time.sleep(0.02)
    until(lambda: not seen.stored, PROJECTED_S)
    return count, reports


def test_the_lanes_keep_up_while_every_other_job_waits_for_a_lock(
    watch: Watch, migrated_db: HubDatabase, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, github, passes = Fast(), world(), list[float]()
    entries = tuple(CoreRepo(f"DFXswiss/Load-{index}", None, ("develop", "main")) for index in range(REPOS))
    monkeypatch.setattr(core_repos, "load", lambda path=core_repos.PATH: entries)
    monkeypatch.setattr(store, "review2_model", lambda repo, base: None)
    credentials = installation.credentials()
    monkeypatch.setattr(
        reader,
        "app_of",
        lambda _config: GitHubApp(
            credentials,
            transport=github.transport(),
            clock=lambda: clock().timestamp(),
            api_url="https://api.github.test",
        ),
    )
    with writer.transaction():
        sync.write_list(writer, ORG, entries, {}, clock())
    registered = check_jobs(concat_sequences(JOBS))
    kept = {*LANE_JOBS, *BRIEFLY}
    jobs = [job if job.name in kept else contending(job, passes) for job in registered]
    assert len(jobs) > 90
    pool = open_pool(watch.hub.config.database, min_size=1, max_size=10, name="load")
    context = dataclasses.replace(watch.hub.app.state.hub, pool=pool, clock=clock)

    async def scene() -> tuple[int, int]:
        runner = HubJobs(jobs, context, lanes=True)
        await runner.prepare()
        seen.began = clock()
        runner.start()
        try:
            return await asyncio.to_thread(drive, watch, writer, github, seen, clock)
        finally:
            await runner.stop()

    try:
        with Seen(migrated_db, clock) as seen, lock_held_nearly_always(migrated_db):
            count, reports = asyncio.run(scene())
    finally:
        pool.close()
    waited = max(seen.waits.values())
    [(left,)] = watch.desk.rows("SELECT count(*) FROM hub.github_budget_report")
    [(folded,)] = watch.desk.rows("SELECT COALESCE(sum(waits), 0)::int FROM hub.github_quota_wait")
    print(
        f"deliveries={count} projector_max_s={max(seen.lags):.2f}"
        f" projector_p50_s={sorted(seen.lags)[len(seen.lags) // 2]:.2f} reconciled_max_s={max(seen.ages):.0f}"
        f" reports={reports} reports_left={left} report_max_s={waited:.0f} blocked_passes={len(passes)}"
        f" blocked_max_s={max(passes):.1f}"
    )
    assert max(passes) > HOLD_S / 2  # the other jobs did wait
    assert len(seen.lags) == count  # every delivery was projected, and its wait counted
    assert max(seen.lags) <= PROJECTED_S
    assert max(seen.ages) <= RECONCILED_S
    assert SECONDS * SCALE > 2 * FOLDED_S  # the run is long enough to break the bound
    assert waited <= FOLDED_S  # also of the reports left at the end
    assert folded == reports - left  # each report holds one wait: every other one was folded once


def production_shape(watch: Watch) -> list[dict[str, Any]]:
    """A report as production's: 12 budgets, 3 held lanes, 36 labels and 12 session counts (`store.FOLD_MAX_WEIGHT`)."""
    sessions = [watch.session(watch.shared, watch.mine.default_wg)[1] for _ in range(3)]
    budgets = []
    for number in range(12):
        held_reads: dict[str, int] = {"read": 1} if number < 3 else {}
        longest: dict[str, int] = {"read": 2} if number < 3 else {}
        found = item(
            watch,
            4000 - number,
            identity=f"installation:{number}",
            counted={"read": 5},
            held=held_reads,
            longest=longest,
        )
        found["calls"] = [
            {"kind": "pulls", "endpoint": f"GET /repos/{{r}}/e{label}", "outcome": "counted", "count": 1 + label}
            for label in range(3)
        ]
        found["session_calls"] = [{"session": sessions[number % 3], "count": 2}]
        budgets.append(found)
    return budgets


@pytest.mark.parametrize(
    ("largest", "part", "wanted"),
    [
        pytest.param(False, 400, BACKLOG / HOUR_S + REPORTS_PER_S, id="production"),
        pytest.param(True, 60, 2 * REPORTS_PER_S, id="contract-maximum"),
    ],
)
def test_the_fold_works_off_a_backlog_beside_a_busy_audit_lock(
    watch: Watch,
    writer: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    *,
    largest: bool,
    part: int,
    wanted: float,
) -> None:
    """While another writer holds the audit lock half of the time, the passes with the pause between them take
    `BACKLOG` reports of production's shape and those that arrive meanwhile in less than an hour, measured on a part of
    it; and of reports at the contract's maximum, each folded alone, at least twice as many as arrive. Each report is
    folded once."""
    budgets = largest_reports(watch)[0] if largest else production_shape(watch)
    assert report(watch, watch.shared, *budgets).status_code == 200
    writer.execute(
        "INSERT INTO hub.github_budget_report (device_id, received_at, budgets) SELECT r.device_id,"
        " r.received_at + n * interval '1 second', r.budgets FROM hub.github_budget_report r, generate_series(1, %s) n",
        (part - 1,),
    )
    ended = threading.Event()
    held_s = 0.05

    def writes() -> None:
        with migrated_db.admin() as connection:
            while not ended.is_set():
                with connection.transaction():
                    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
                    time.sleep(held_s)
                time.sleep(held_s)

    other = threading.Thread(target=writes, daemon=True)
    other.start()
    folded, passes, began = 0, 0, time.monotonic()
    try:
        while folded < part:
            folded += budget_jobs.fold_due(watch.hub)
            passes += 1
            assert passes < 200
    finally:
        ended.set()
        other.join(10)
    took = time.monotonic() - began + passes * budget_jobs.FOLD_SECONDS
    rate = part / took
    print(f"budgets={len(budgets)} reports={part} passes={passes} seconds={took:.1f} reports_per_s={rate:.1f}")
    assert folded == part
    assert rate > wanted
    [(waits,)] = watch.desk.rows("SELECT sum(waits) FROM hub.github_quota_wait")
    assert waits == part * sum(sum(budget["held"].values()) for budget in budgets)  # each hold of each report once


def test_a_crash_of_the_mirror_process_loses_no_report_and_the_hub_answers_meanwhile(
    watch: Watch, migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    """The mirror process is killed in the middle of the fold. While no process runs the lanes, the Agent API answers
    as before; then the hub's stand-in takes the fold over, and each report is counted exactly once."""
    count = 2_000
    first = item(watch, 4000, counted={"read": 5}, held={"read": 1}, longest={"read": 3})
    assert report(watch, watch.shared, first).status_code == 200
    writer.execute(
        "INSERT INTO hub.github_budget_report (device_id, received_at, budgets) SELECT r.device_id, r.received_at,"
        " r.budgets FROM hub.github_budget_report r, generate_series(1, %s) n",
        (count - 1,),
    )

    def left() -> int:
        [(found,)] = watch.desk.rows("SELECT count(*)::int FROM hub.github_budget_report")
        return int(found)

    mirror = Process(migrated_db, 27)
    try:
        until(lambda: left() < count, 60)
    finally:
        mirror.end(signal.SIGKILL)
    assert 0 < left() < count, "the kill met no running fold"
    assert watch.member.browser.get("/v1/me").status_code == 200  # nobody runs the lanes now
    stand_in = StandIn(watch.hub.app.state.hub, apart(check_jobs(concat_sequences(JOBS)))[1])
    stand_in.start()
    try:
        until(lambda: left() == 0, 60)
        assert watch.member.browser.get("/v1/me").status_code == 200
    finally:
        stand_in.stop()
    assert watch.desk.rows("SELECT sum(waits)::int FROM hub.github_quota_wait") == [(count,)]


def test_a_pass_of_the_fold_ends_at_a_held_lock_and_after_its_time(
    watch: Watch, writer: psycopg.Connection[Any]
) -> None:
    """A held audit lock ends the pass within a moment and folds nothing; the next pass folds the same report. A pass
    begins no further step after `FOLD_PASS_S`, so the lane's halt never waits long."""
    held_item = item(watch, 4000, counted={"read": 5}, held={"read": 1}, longest={"read": 3})
    assert report(watch, watch.shared, held_item).status_code == 200
    with held(watch.hub.pool):
        assert brief(lambda: budget_jobs.fold_due(watch.hub)) == 0
    assert budget_jobs.FOLD.left() == {budget_jobs.FOLD_JOB: 3}
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_report") == [(1,)]
    writer.execute(
        "INSERT INTO hub.github_budget_report (device_id, received_at, budgets) SELECT r.device_id, r.received_at,"
        " r.budgets FROM hub.github_budget_report r, generate_series(1, 20) n"
    )
    times = iter([0.0, 1.0, budget_jobs.FOLD_PASS_S])
    first = budget_jobs.fold_due(watch.hub, timer=lambda: next(times))
    assert 2 <= first < 21  # two steps
    assert budget_jobs.FOLD.left() == {budget_jobs.FOLD_JOB: 3}  # reports are left: the longer wait stays
    assert first + budget_jobs.fold_due(watch.hub) == 21
    assert budget_jobs.FOLD.left() == {}
    assert watch.desk.rows("SELECT sum(waits)::int FROM hub.github_quota_wait") == [(21,)]
