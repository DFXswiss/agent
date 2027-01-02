"""U-HUB-pull-overview-locks (timing, ADR-1191 sections 2, 3 and 6, rule E-87, V51): a save of the open pull request
overview of the core organization - the list changing from 8 to 9 entries and back, and an unchanged list - answers
within the maximum, each single request and each single statement measured at the hub (`agent_hub.http.timing`), while
another transaction holds either lock the save took before: the global audit lock (`AUDIT_LOCK`) or the lock of the
reader's list (`agent_hub.pulls.sync.LOCK_KEY`). Both locks are taken with the same statement shape
(`SELECT pg_advisory_xact_lock(%s)`), so a figure of production alone does not tell which one a save waited for; the
test holds each in turn.

Phases, each measured with its own figures:

1. The audit lock held `HOLD_SECONDS` at a time by another transaction, again and again: `CALLS` changing saves;
   `CALLS` unchanged saves inside the write log's open window of their key (the window opened while the lock was
   free), so the pipeline's generic row `request.write` of each is only counted; `CALLS` unchanged saves and `CALLS`
   refused saves (a malformed entry, `400`) each the first of its write-log key (the windows are ended before it), so
   each writes the write log's first row `request.write` or `request.refused`, which waits durably for its place
   (`agent_hub.audit.readwait.deferrable_write`, the routes of `readwait.ROUTES`).
2. The lock of the list held the same way (a pass of the list that takes long): `CALLS` changing saves.
3. No holder, the background work beside the saves: the job `pulls.sync_overview` and the read log's passes over the
   waiting rows (`readwait.chain_all`) run again and again in a thread while `CALLS` changing saves run; their
   statements stay within the maximum as well.

Afterwards the background work runs once more without a holder: every audit row of a save is in the chain in the
order of the saves, every unchanged and refused save is in it once (a first row or a counted repeat), the chain
verifies, no row waits any more, and the reader's list holds the setting's repositories.

Every figure is printed before it is checked, so a run of the code before the fix shows its figures too.

The test of every run (ADR-3753) walks the same phases with `PLANNED_CALLS` saves each and judges no time: each lock is
held from before the first save of its phase until the last is answered, by no clock of its own (`PhaseHolder`). The
holder lets go before only when a transaction waits for the lock or its look for one fails, and counts it: no hold has
ended when the last save of the phase is answered.

The save waits for neither advisory lock, but it can wait for a row another transaction changed: another save of the
same organization, which holds the setting's row or inserts its first one until it commits (Review 2 of #1889), and on
the first setting a pass of `coordinator.next_steps` that writes the organization's row of `hub.core_pull_counted`
(Review 2 of #4622).
`test_concurrent_saves_of_one_organization_wait_for_each_other_within_the_maximum` runs the first kind with `WRITERS`
concurrent requests of one admin's session."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from itertools import pairwise
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub import github_access
from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, verify_chain
from agent_hub.coordinator import nextstore
from agent_hub.http import limits, maximum, timing
from agent_hub.pulls import frames, overview, shown, sync
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.timing_links import job_summary

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call and every statement within the maximum, each single one."""
HOLD_SECONDS = 2 * maximum.DEFAULT_SECONDS
"""How long another transaction holds a lock at a time: twice the default maximum, so a save that waits for it is
seen."""
GAP_SECONDS = 0.020
"""How long the holder lets go between two holds."""
CALLS = 20
"""Saves per kind and phase."""
PLANNED_CALLS = 2
"""`CALLS` in the test of every run: one save to nine and one back."""
LOOK_SECONDS = 0.020
"""The pause between two looks of `PhaseHolder` for a transaction that waits; no bound of anything."""
WAITED_FOR = (
    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks WHERE NOT granted"
    " AND pg_catalog.pg_backend_pid() = ANY(pg_catalog.pg_blocking_pids(pid)))"
)
"""Whether another transaction waits for a lock of this connection."""
ROUTE = "/v1/orgs/{org}/pull-overview"
OWNER = f"PUT {ROUTE}"
BACKGROUND = ("job pulls.sync_overview", "task read_log")
"""The owners of the background work's statements in phase 3."""
REFUSED = ["no slash"]
"""A list the route refuses (`400 params_invalid`)."""
EIGHT = [f"example-org/repo-{index}" for index in range(1, 9)]
NINE = [*EIGHT, "example-org/repo-9"]


class Holder:
    """A transaction outside the hub's pool that holds the advisory lock `key` `HOLD_SECONDS`, lets go `GAP_SECONDS`,
    again and again until the block ends; the holds it got and those that ended (counted before the lock is free, so a
    hold that has not ended still has the lock)."""

    def __init__(self, database: HubDatabase, key: int) -> None:
        self.database = database
        self.key = key
        self.running = threading.Event()
        self.holding = threading.Event()
        self.stopped = threading.Event()
        self.holds = 0
        self.ends = 0
        self.thread = threading.Thread(target=self._run, name=f"lock-holder-{key}")

    def _run(self) -> None:
        with psycopg.connect(self.database.writer_url, autocommit=True) as connection:
            while self.running.is_set():
                with connection.transaction():
                    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (self.key,))
                    self.holds += 1
                    self.holding.set()
                    try:
                        self._hold(connection)
                    finally:  # a hold that ends by an error ends too, and counts
                        self.ends += 1
                time.sleep(GAP_SECONDS)

    def _hold(self, _connection: psycopg.Connection[Any]) -> None:
        """Return when the hold ends."""
        self.stopped.wait(HOLD_SECONDS)

    @contextmanager
    def holds_running(self) -> Iterator[None]:
        self.running.set()
        self.thread.start()
        try:
            assert self.holding.wait(10), "the holder never took the lock"
            yield
        finally:
            self.running.clear()
            self.stopped.set()
            self.thread.join(30)
            assert not self.thread.is_alive(), "the holder's thread did not end"


class PhaseHolder(Holder):
    """A holder whose hold ends with the block, without a clock, so a slow save ends none. Only when another transaction
    waits for the lock does it end before: a save that waits is then answered and `ends` tells, instead of the test
    running into the time limit of every test (`tests/platform/pytest.ini`)."""

    def _hold(self, connection: psycopg.Connection[Any]) -> None:
        while not self.stopped.wait(LOOK_SECONDS):
            if connection.execute(WAITED_FOR).fetchone() == (True,):
                return


@dataclass
class Report:
    """The lines of every phase, the holds of each lock and those that had ended after the last save under it, the
    requests and statements over the bound and the slowest of them in ms."""

    lines: list[str] = field(default_factory=list)
    holds: list[tuple[int, int]] = field(default_factory=list)
    over: int = 0
    slowest: float = 0.0

    def add(
        self, found: timing.Timings, title: str, owners: tuple[str, ...] = (OWNER,), saves: int | None = None
    ) -> None:
        """The route's figures of `found` (exactly `saves` requests, `CALLS` by default) and every statement shape of
        `owners`."""
        snapshot = found.snapshot()
        routes = [item for item in snapshot.routes if item.method == "PUT" and item.route == ROUTE]
        assert len(routes) == 1, routes
        route = routes[0]
        expected = CALLS if saves is None else saves
        assert route.count == expected, (route.count, expected)
        lines = [f"{title}: {route.count} saves, slowest {route.largest * 1000:.1f} ms, {route.over} over the maximum"]
        self.over += route.over
        self.slowest = max(self.slowest, route.largest * 1000)
        for item in sorted(snapshot.statements, key=lambda statement: -statement.largest):
            if item.owner in owners:
                lines.append(
                    f"{title}: {item.owner} {item.shape.text[:70]!r} x{item.count}, slowest"
                    f" {item.largest * 1000:.1f} ms, {item.over} over"
                )
                self.over += item.over
                self.slowest = max(self.slowest, item.largest * 1000)
        print("\n".join(lines))
        self.lines += lines


def _measured(monkeypatch: pytest.MonkeyPatch) -> timing.Timings:
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    return found


def _slowest(found: timing.Timings, part: str) -> tuple[int, float]:
    """How often the route ran the statements whose shape holds `part`, and the slowest of them in ms."""
    runs = [item for item in found.snapshot().statements if item.owner == OWNER and part in item.shape.text]
    return sum(item.count for item in runs), max((item.largest * 1000 for item in runs), default=0.0)


def _saves(
    desk: Desk, lists: Callable[[int], list[str]], *, before: Callable[[], None] | None = None, status: int = 200
) -> None:
    admin, org = desk.scene.admin.browser, desk.scene.org
    extensions = NOT_CONTRACT if status != 200 else {}
    for index in range(CALLS):
        if before is not None:
            before()
        response = admin.put(f"/v1/orgs/{org}/pull-overview", json={"repos": lists(index)}, extensions=extensions)
        assert response.status_code == status, response.text


def _changing(index: int) -> list[str]:
    return NINE if index % 2 == 0 else EIGHT


def _audit_lock_held(desk: Desk, database: HubDatabase, monkeypatch: pytest.MonkeyPatch, report: Report) -> None:
    """Phase 1 (module docstring)."""
    admin = desk.scene.admin.browser
    hub: Any = desk.hub.app.state.hub
    # the write log's window of an unchanged save opens while the lock is free (its first row `request.write`)
    assert admin.put(f"/v1/orgs/{desk.scene.org}/pull-overview", json={"repos": EIGHT}).status_code == 200
    holder = Holder(database, AUDIT_LOCK)
    with holder.holds_running():
        found = _measured(monkeypatch)
        _saves(desk, _changing)
        report.add(found, "audit lock held, changing")
        found = _measured(monkeypatch)
        _saves(desk, lambda _index: EIGHT)
        report.add(found, "audit lock held, unchanged in an open write-log window")
        # every window ended before each save: each unchanged save writes the write log's first row `request.write`,
        # each refused save `request.refused`
        found = _measured(monkeypatch)
        _saves(desk, lambda _index: EIGHT, before=lambda: hub.read_log.flush(all_windows=True))
        report.add(found, "audit lock held, unchanged, first of its write-log window")
        found = _measured(monkeypatch)
        _saves(desk, lambda _index: REFUSED, before=lambda: hub.read_log.flush(all_windows=True), status=400)
        report.holds.append((holder.holds, holder.ends))
        report.add(found, "audit lock held, refused, first of its write-log window")
    report.lines.append(f"audit lock: {holder.holds} holds of {HOLD_SECONDS * 1000:.0f} ms")


def _list_lock_held(desk: Desk, database: HubDatabase, monkeypatch: pytest.MonkeyPatch, report: Report) -> None:
    """Phase 2 (module docstring). Before it, while the lock is free, a pass lists repo-9 (one more save to nine and
    back to eight); while the lock is held no pass can unlist it, yet each save that removes it takes it out of the
    authorized list at its commit, and each that names it again puts it back."""
    admin, org = desk.scene.admin.browser, desk.scene.org
    assert admin.put(f"/v1/orgs/{org}/pull-overview", json={"repos": NINE}).status_code == 200
    assert sync.sync_overview(desk.hub.app.state.hub) is not None
    assert admin.put(f"/v1/orgs/{org}/pull-overview", json={"repos": EIGHT}).status_code == 200
    holder = Holder(database, sync.LOCK_KEY)
    with holder.holds_running():
        found = _measured(monkeypatch)
        _saves(desk, _changing)
        report.add(found, "list lock held, changing")
        with desk.hub.pool.connection() as connection:
            authorized = {row[0] for row in connection.execute(github_access.AUTHORIZED, (org,))}
            still_listed = connection.execute(
                "SELECT count(*) FROM hub.core_repo WHERE org_id = %s AND full_name = 'example-org/repo-9'"
                " AND unlisted_at IS NULL",
                (org,),
            ).fetchone()
        # the last save removed repo-9: still listed (no pass while the lock is held), out of effect at its commit
        assert still_listed == (1,)
        assert "example-org/repo-9" not in authorized
        assert "example-org/repo-1" in authorized
        report.holds.append((holder.holds, holder.ends))
    report.lines.append(f"list lock: {holder.holds} holds of {HOLD_SECONDS * 1000:.0f} ms")


def _beside_the_background(desk: Desk, monkeypatch: pytest.MonkeyPatch, report: Report) -> None:
    """Phase 3 (module docstring). Each save is sent while a pass of the background work runs, so also a few saves have
    it beside them, and no pass has to be made up for after the last of them."""
    hub: Any = desk.hub.app.state.hub
    found = _measured(monkeypatch)
    done = threading.Event()
    in_pass = threading.Event()
    failures: list[BaseException] = []
    passes = [0]

    def background() -> None:
        while not done.is_set():
            in_pass.set()
            try:
                with timing.attributed("pulls.sync_overview", "job"):
                    sync.sync_overview(hub)
                with timing.attributed("read_log", "task"):
                    readwait.chain_all(desk.hub.pool)
            except Exception as exc:  # reported below
                failures.append(exc)
                return
            finally:
                in_pass.clear()
            passes[0] += 1

    def beside_a_pass() -> None:
        assert in_pass.wait(10), f"no pass of the background work runs beside the save: {failures}"

    worker = threading.Thread(target=background, name="overview-background")
    worker.start()
    try:
        _saves(desk, _changing, before=beside_a_pass)
    finally:
        done.set()
        worker.join(60)
    assert not failures, failures
    report.add(found, "beside the background work, changing", (OWNER, *BACKGROUND))
    report.lines.append(f"background: {passes[0]} passes")
    assert passes[0] >= 1, "the background work did not run beside the saves"


def _head(desk: Desk) -> int:
    with desk.hub.pool.connection() as connection:
        found = connection.execute("SELECT coalesce(max(seq), 0) FROM hub.audit").fetchone()
    assert found is not None
    return int(found[0])


def _caught_up(desk: Desk, start: int) -> None:
    """The background work once more without a holder: every waiting row is in the chain, which verifies, the audit
    rows of the saves are in their order, and the reader's list follows the setting."""
    pool = desk.hub.pool
    hub: Any = desk.hub.app.state.hub
    sync.sync_overview(hub)
    # the sweeps: the windows end and the waiting rows are appended, then the repeat rows the first of them stored. Both
    # run through the hub's own read log, which first lets a sweep that runs at this moment end: a pass beside it would
    # find the audit lock held and leave rows waiting
    desk.hub.flush_read_log()
    desk.hub.flush_read_log()
    with pool.connection() as connection:
        assert readwait.status(connection)["waiting"] == 0
        assert verify_chain(connection, from_seq=start + 1).ok
        write_log = dict(
            connection.execute(
                "SELECT action, count(*) FROM hub.audit WHERE seq > %s AND action IN ('request.write',"
                " 'request.refused') AND detail->>'route' = %s AND detail->>'method' = 'PUT' GROUP BY action",
                (start, ROUTE),
            ).fetchall()
        )
        repeats = connection.execute(
            "SELECT coalesce(sum((detail->>'repeats')::int), 0) FROM hub.audit WHERE seq > %s AND action ="
            " 'audit.repeat' AND detail->>'action' = 'request.write'",
            (start,),
        ).fetchone()
        rows = connection.execute(
            "SELECT detail->>'before_count', detail->>'count' FROM hub.audit WHERE seq > %s AND action = %s"
            " ORDER BY seq",
            (start, "org.pull_overview"),
        ).fetchall()
        listed = connection.execute(
            "SELECT full_name FROM hub.core_repo WHERE org_id = %s AND unlisted_at IS NULL AND NOT coordinated",
            (desk.scene.org,),
        ).fetchall()
    # three phases of `CALLS` changing saves and the two before phase 2; the chain holds them in the order of the saves
    assert [(row[0], row[1]) for row in rows] == [("8", "9"), ("9", "8")] * (3 * CALLS // 2 + 1)
    assert sorted(row[0] for row in listed) == sorted(EIGHT)
    # every unchanged and refused save is in the chain once: the window's first row before the holder and the
    # `CALLS` first rows of phase 1 (`request.write`), the `CALLS` refused ones, and the `CALLS` saves in the open
    # window counted in its `audit.repeat`
    assert write_log == {"request.write": CALLS + 1, "request.refused": CALLS}
    assert repeats == (CALLS,)


def _phases(desk: Desk, database: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> Report:
    """The three phases and what is in the chain and the reader's list afterwards (module docstring)."""
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 50)
    state = desk.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(desk.scene.org)))
    report = Report()
    try:
        admin = desk.scene.admin.browser
        assert admin.put(f"/v1/orgs/{desk.scene.org}/pull-overview", json={"repos": EIGHT}).status_code == 200
        desk.hub.flush_read_log()  # the row of this save too has its place before the start
        start = _head(desk)
        _audit_lock_held(desk, database, monkeypatch, report)
        _list_lock_held(desk, database, monkeypatch, report)
        _beside_the_background(desk, monkeypatch, report)
        _caught_up(desk, start)
    finally:
        state.hub = original
    return report


def test_a_save_of_the_overview_is_answered_under_the_locks_of_others_and_audited_in_order(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = sys.modules[__name__]
    monkeypatch.setattr(module, "Holder", PhaseHolder)
    monkeypatch.setattr(module, "CALLS", PLANNED_CALLS)
    # one hold of each lock, not ended when the last save under it was answered: no save waited for the lock
    assert _phases(desk, migrated_db, monkeypatch).holds == [(1, 0), (1, 0)]


@pytest.mark.timing
def test_a_save_of_the_overview_waits_for_neither_advisory_lock_of_another_transaction(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = _phases(desk, migrated_db, monkeypatch)
    job_summary("`routes/test_pull_overview_lock_timing.py`: " + "; ".join(report.lines))
    assert report.over == 0, report.lines
    assert report.slowest <= BOUND * 1000, report.lines


WRITERS = 4
"""Concurrent saves of one organization's overview, each a request of the same admin's session (Review 2 of #1889)."""
ROW_WAIT = (
    "SELECT count(*) FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_stat_activity a ON a.pid = l.pid"
    " WHERE NOT l.granted AND l.locktype IN ('transactionid', 'tuple') AND a.datname = pg_catalog.current_database()"
)
"""Transactions of the test's database that wait for a row or another transaction now: here the saves that wait for one
another, the one kind of the save's waits this test builds (no pass of `coordinator.next_steps` runs in it)."""


GIVE_UP_SECONDS = 20.0
"""How long a held transaction of the tests below waits at most for what it waits for: far below the time limit of every
test (`tests/platform/pytest.ini`), so a test whose wait never comes fails on its assertion instead of hanging."""


class FirstHold:
    """Stands for `readwait.record` (`agent_hub.pulls.overview.put` calls it in the save's transaction, after the save
    locked the setting's row or inserted the first one): the first save that reaches it holds its transaction there
    until another save is seen waiting for a row (`ROW_WAIT`, on a connection opened before the saves), at most
    `GIVE_UP_SECONDS`. So at least one save waits for another whatever the scheduler does, and `seen` says it."""

    def __init__(self, database: HubDatabase) -> None:
        self.original = readwait.record
        self.watcher = psycopg.connect(database.writer_url, autocommit=True)
        self.armed = threading.Lock()
        self.seen = False
        self.held_ms = 0.0

    def __call__(self, connection: psycopg.Connection[Any], row: Any) -> int | None:
        if row.action == overview.AUDIT and self.armed.acquire(blocking=False):  # the first save alone, never again
            started = time.perf_counter()
            while time.perf_counter() - started < GIVE_UP_SECONDS:
                waiting = self.watcher.execute(ROW_WAIT).fetchone()
                if waiting is not None and waiting[0]:
                    self.seen = True
                    break
                time.sleep(0.0005)
            self.held_ms = (time.perf_counter() - started) * 1000
        return self.original(connection, row)

    def close(self) -> None:
        self.watcher.close()


class Writers:
    """`WRITERS` threads that each save one organization's overview `CALLS` times as the same admin, all at once, the
    first changing save held until another one waits for it (`FirstHold`), and a sampler that counts how often a save
    was seen waiting for another (`ROW_WAIT`)."""

    def __init__(self, desk: Desk, database: HubDatabase) -> None:
        self.admin, self.org, self.database = desk.scene.admin.browser, desk.scene.org, database
        self.start_line = threading.Barrier(WRITERS + 1)
        self.done = threading.Event()
        self.failures: list[BaseException] = []
        self.samples = 0
        self.waits = 0

    def _write(self, index: int) -> None:
        own = [*EIGHT, f"example-org/writer-{index}"]
        try:
            self.start_line.wait(10)
            for step in range(CALLS):
                body = {"repos": own if step % 2 else EIGHT[1:]}
                response = self.admin.put(f"/v1/orgs/{self.org}/pull-overview", json=body)
                assert response.status_code == 200, response.text
        except BaseException as exc:  # reported by `run`
            self.failures.append(exc)

    def _sample(self) -> None:
        with psycopg.connect(self.database.writer_url, autocommit=True) as connection:
            while not self.done.is_set():
                waiting = connection.execute(ROW_WAIT).fetchone()
                self.samples += 1
                self.waits += 1 if waiting is not None and waiting[0] else 0
                time.sleep(0.001)

    def run(self) -> None:
        threads = [threading.Thread(target=self._write, args=(index,)) for index in range(WRITERS)]
        watcher = threading.Thread(target=self._sample, name="overview-row-waits")
        try:
            for thread in [*threads, watcher]:
                thread.start()
            self.start_line.wait(10)
            for thread in threads:
                thread.join(120)
        finally:
            self.done.set()
            watcher.join(30)
        assert not self.failures, self.failures


@pytest.mark.timing
def test_concurrent_saves_of_one_organization_wait_for_each_other_within_the_maximum(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1889: the save waits for neither advisory lock, but two saves of one organization meet at the
    setting's row (`overview._LOCKED`) or its first insert (`overview._FIRST`), and the later one waits until the
    earlier one commits. `WRITERS` threads save `CALLS` times each as the same admin, all at once; the first changing
    save holds its transaction until another save waits for it (`FirstHold`), so the wait happens in every run, not
    only when the scheduler lets two saves meet. Every single request and every statement of the route stays within
    the maximum, measured at the hub; the slowest run of `_LOCKED` and `_FIRST` is the figure of the wait, and a
    sampler's count of seen waits is printed beside it. Afterwards the audit chain verifies and holds the saves' rows
    `org.pull_overview` each once, in the order of the saves: the kept versions of the setting (`hub.row_history`,
    in the order of their updates under the row's lock) and the setting now give the entries before and after each
    change, and the rows' `before_count` and `count` are exactly those, in the chain's order."""
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * WRITERS * 50)
    state = desk.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(desk.scene.org)))
    org = desk.scene.org
    with desk.hub.pool.connection() as connection:
        assert overview.setting(connection, org) == []  # the saves write the organization's first setting
    hold = FirstHold(migrated_db)
    monkeypatch.setattr(readwait, "record", hold)
    found = _measured(monkeypatch)
    writers = Writers(desk, migrated_db)
    report = Report()
    try:
        writers.run()
        report.add(found, f"{WRITERS} concurrent saves of one organization", saves=WRITERS * CALLS)
    finally:
        state.hub = original
        hold.close()
    locked = _slowest(found, "FROM hub.core_pull_overview WHERE org_id = %s FOR UPDATE")
    first = _slowest(found, "INSERT INTO hub.core_pull_overview")
    report.lines.append(
        f"same-organization wait: `_LOCKED` slowest {locked[1]:.1f} ms of {locked[0]}, `_FIRST` slowest"
        f" {first[1]:.1f} ms of {first[0]}; the first save held {hold.held_ms:.1f} ms until another waited"
        f" ({'seen' if hold.seen else 'not seen'}); row waits seen in {writers.waits} of {writers.samples} samples"
    )
    print(report.lines[-1])
    job_summary("`routes/test_pull_overview_lock_timing.py` (one organization): " + "; ".join(report.lines))
    assert hold.seen, report.lines  # a save waited for another
    assert report.over == 0, report.lines
    assert report.slowest <= BOUND * 1000, report.lines
    desk.hub.flush_read_log()
    desk.hub.flush_read_log()
    with desk.hub.pool.connection() as connection:
        assert readwait.status(connection)["waiting"] == 0
        assert verify_chain(connection).ok
        audited = connection.execute(
            "SELECT (detail->>'before_count')::int, (detail->>'count')::int FROM hub.audit"
            " WHERE action = 'org.pull_overview' AND org_id = %s ORDER BY seq",
            (org,),
        ).fetchall()
        kept = connection.execute(
            "SELECT old_values->'repos' FROM hub.row_history WHERE table_name = 'core_pull_overview' AND sel_id = %s"
            " ORDER BY changed_at",
            (org,),
        ).fetchall()
        versions = [list(row[0]) for row in kept] + [overview.setting(connection, org)]
    changes = [(0, len(versions[0])), *((len(old), len(new)) for old, new in pairwise(versions))]
    # every change is in the chain once, in the order of the saves; a save that found the list another writer had just
    # saved changed nothing and has no row: at least one change per writer, at most every save
    assert [tuple(row) for row in audited] == changes
    assert WRITERS <= len(changes) <= WRITERS * CALLS


class RolledBack(Exception):
    """The failure of a held pass with `roll_back` (`PassHolder`) after its settlement."""


class PassHolder:
    """The end of a pass of the job `coordinator.next_steps` for one organization, as the job runs it: `shown.settle` in
    the job's own transaction under the lock of the organization (`nextstore._written`), held open after the
    settlement, which inserted or updated the organization's row of `hub.core_pull_counted`, until `release` is set or
    `limit` seconds passed; `by_limit` says that it ended by its limit. With `roll_back` the pass then fails, so its
    transaction rolls back and writes nothing (`rolled_back`)."""

    def __init__(self, desk: Desk, org: UUID, limit: float, *, roll_back: bool = False) -> None:
        self.desk, self.org, self.limit, self.roll_back = desk, org, limit, roll_back
        self.settled = threading.Event()
        self.release = threading.Event()
        self.by_limit = False
        self.rolled_back = False
        self.failures: list[BaseException] = []
        self.thread = threading.Thread(target=self._run, name="next-steps-settle")

    def _run(self) -> None:
        context: Any = SimpleNamespace(pool=self.desk.hub.pool)

        def work(connection: psycopg.Connection[Any]) -> None:
            shown.settle(connection, self.org, self.desk.hub.clock(), worked=())
            self.settled.set()
            self.by_limit = not self.release.wait(self.limit)
            if self.roll_back:
                raise RolledBack  # the pass fails after its settlement: its transaction rolls back

        try:
            nextstore._written(context, [self.org], work)
        except RolledBack:
            self.rolled_back = True
        except BaseException as exc:  # reported by `holding`
            self.failures.append(exc)
        finally:
            self.settled.set()

    @contextmanager
    def holding(self) -> Iterator[PassHolder]:
        self.thread.start()
        try:
            assert self.settled.wait(GIVE_UP_SECONDS), "the pass never settled"
            assert not self.failures, self.failures
            yield self
        finally:
            self.release.set()
            self.thread.join(GIVE_UP_SECONDS)
            assert not self.thread.is_alive(), "the pass did not end"
        assert not self.failures, self.failures


def _counted(desk: Desk, org: UUID) -> list[str] | None:
    """The names of the committed row of `hub.core_pull_counted` of the organization, None without one."""
    with desk.hub.pool.connection() as connection:
        row = connection.execute("SELECT repos FROM hub.core_pull_counted WHERE org_id = %s", (org,)).fetchone()
    return None if row is None else [entry["name"] for entry in row[0]]


def _next_pass(desk: Desk, org: UUID) -> None:
    """The end of a pass of `coordinator.next_steps` for the organization, committed (`PassHolder` without a hold)."""
    context: Any = SimpleNamespace(pool=desk.hub.pool)
    nextstore._written(context, [org], lambda connection: shown.settle(connection, org, desk.hub.clock(), worked=()))


def _no_setting_yet(desk: Desk, kind: str) -> UUID:
    """The scene's organization without a setting; for `kind` `update` with the row of `hub.core_pull_counted` a pass
    stored before any setting (its page lists repositories also without one), else without that row."""
    org = UUID(str(desk.scene.org))
    with desk.hub.pool.connection() as connection:
        assert overview.setting(connection, org) == []
    assert _counted(desk, org) is None
    if kind == "update":
        _next_pass(desk, org)
        assert _counted(desk, org) is not None
    return org


@pytest.mark.parametrize("kind", ["insert", "update"])
def test_the_first_save_waits_for_no_pass_that_holds_the_organizations_counted_row(
    desk: Desk, migrated_db: HubDatabase, kind: str
) -> None:
    """Review 2 of #4622: a pass of `coordinator.next_steps` that inserts or updates the organization's row of
    `hub.core_pull_counted` (`shown.settle`) and has not committed holds that row. The organization's first save
    (`shown.first`) is answered while the pass still holds it - the pass ends only by its release after the answer, or
    after `GIVE_UP_SECONDS`, which fails the test - and leaves the row to the pass. After the pass the row is the
    pass's, from a snapshot without the setting; the next pass settles the setting, whose names lead the row."""
    org = _no_setting_yet(desk, kind)
    before = _counted(desk, org)
    with PassHolder(desk, org, GIVE_UP_SECONDS).holding() as held:
        answer = desk.scene.admin.browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": EIGHT})
        assert answer.status_code == 200, answer.text
        assert answer.json()["repos"] == EIGHT
        assert held.thread.is_alive()
        assert not held.release.is_set()
        assert _counted(desk, org) == before  # nothing of the save's own: the pass holds the row
    assert held.by_limit is False  # the pass ended by its release after the answer, never by its limit
    assert not set(EIGHT) & set(_counted(desk, org) or [])
    _next_pass(desk, org)
    assert (_counted(desk, org) or [])[: len(EIGHT)] == EIGHT


def test_the_first_save_without_a_pass_stores_the_counted_row_of_its_setting(
    desk: Desk, migrated_db: HubDatabase
) -> None:
    """Without a pass beside it, the organization's first save stores the row of `hub.core_pull_counted` itself, with
    the setting's names and no repository counted (`shown.first`), and the caller's `lock_timeout` holds again after
    it."""
    org = _no_setting_yet(desk, "insert")
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL lock_timeout = '7s'")
        assert shown.first(connection, org, EIGHT) is True
        assert connection.execute("SHOW lock_timeout").fetchone() == ("7s",)
    assert _counted(desk, org) == EIGHT


EVENT_SECONDS = 1.0
"""The bound of CONTRIBUTING E-105: from the event to the state the user's page reads."""


def _framed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[float, list[str]]]:
    """Every frame `pulls` the hub sends from now on, with the moment it went out (`time.perf_counter`)."""
    sent: list[tuple[float, list[str]]] = []
    original = frames.send

    def send(org_ids: Any) -> list[UUID]:
        found = original(org_ids)
        sent.append((time.perf_counter(), [str(org) for org in found]))
        return found

    monkeypatch.setattr(frames, "send", send)
    return sent


def _page_reads_the_setting(
    desk: Desk, org: UUID, started: float, sent: list[tuple[float, list[str]]], save: Any
) -> None:
    """After the save's answer `save` (begun at `started`): the save sent the frame `pulls` of the organization, and the
    page's reads that frame starts - the counts and the list of a repository of the setting - answer the new setting,
    no repository counted yet, all of it within `EVENT_SECONDS` of the save's start (CONTRIBUTING E-105)."""
    assert save.status_code == 200, save.text
    framed = [at for at, orgs in sent if str(org) in orgs]
    assert framed, sent  # the event: the save told the organization's pages
    browser = desk.scene.admin.browser
    counts = browser.get(f"/v1/orgs/{org}/pulls/open-counts")
    one = browser.get(f"/v1/orgs/{org}/pulls/open-list?repo={EIGHT[0]}")
    seconds = time.perf_counter() - started
    assert counts.status_code == 200, counts.text
    assert one.status_code == 200, one.text
    answer = counts.json()
    assert answer["repos"] == [{"repo": name, "open": None} for name in EIGHT]
    assert (answer["total"], answer["uncounted"], answer["figures"]) == (None, len(EIGHT), None)
    assert (one.json()["repo"], one.json()["open"], one.json()["pulls"]) == (EIGHT[0], None, [])
    assert framed[0] - started < EVENT_SECONDS
    assert seconds < EVENT_SECONDS, seconds


def test_a_first_save_beside_a_brief_lock_of_the_counted_rows_gives_the_page_its_setting_within_a_second(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4651: a lock of `hub.core_pull_counted` that writes nothing (here another transaction's table lock,
    released after the save) makes the first save leave its row out (`shown.first`), and no pass is responsible for the
    row. The page still reads the new setting, no repository counted, at once after the save's frame `pulls`: without a
    row the reads answer the stored setting (`shown.counted`); the next pass stores the row of the setting."""
    org = _no_setting_yet(desk, "insert")
    sent = _framed(monkeypatch)
    with psycopg.connect(migrated_db.writer_url) as locker:
        locker.execute("LOCK TABLE hub.core_pull_counted IN SHARE ROW EXCLUSIVE MODE")
        started = time.perf_counter()
        save = desk.scene.admin.browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": EIGHT})
        locker.rollback()  # the lock ends without a write
    assert _counted(desk, org) is None  # the save left its row out, and nobody wrote it
    _page_reads_the_setting(desk, org, started, sent, save)
    _next_pass(desk, org)
    assert (_counted(desk, org) or [])[: len(EIGHT)] == EIGHT


def test_a_first_save_beside_a_pass_that_rolls_back_gives_the_page_its_setting_within_a_second(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4651: a pass of `coordinator.next_steps` that inserted the organization's row of
    `hub.core_pull_counted` and then rolls back held the row during the first save, so the save left its row out
    (`shown.first`), and after the rollback no row exists. The page still reads the new setting, no repository counted,
    at once after the save's frame `pulls` (`shown.counted`); the next pass stores the row of the setting."""
    org = _no_setting_yet(desk, "insert")
    sent = _framed(monkeypatch)
    with PassHolder(desk, org, GIVE_UP_SECONDS, roll_back=True).holding() as held:
        started = time.perf_counter()
        save = desk.scene.admin.browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": EIGHT})
        assert held.thread.is_alive()  # the pass held the row through the save
    assert held.rolled_back
    assert held.by_limit is False
    assert _counted(desk, org) is None  # the pass's row is gone with its rollback, and the save left its own out
    _page_reads_the_setting(desk, org, started, sent, save)
    _next_pass(desk, org)
    assert (_counted(desk, org) or [])[: len(EIGHT)] == EIGHT


STORED_SIZE = 3
"""A size of the setting's row that differs from the number of its names (`EIGHT`): a read that counts the names would
answer 8, one that reads the stored figure answers this. The trigger `core_pull_overview_size` stores the size with the
names (migration `20261231082400_pull_overview_size`)."""


def _stored_size(database: HubDatabase, org: UUID) -> int | None:
    with psycopg.connect(database.writer_url, autocommit=True) as connection:
        row = connection.execute("SELECT size FROM hub.core_pull_overview WHERE org_id = %s", (org,)).fetchone()
    return None if row is None else int(row[0])


def test_without_a_counted_row_the_reads_answer_the_stored_size_of_the_setting_and_count_nothing(
    desk: Desk, migrated_db: HubDatabase
) -> None:
    """Review 2 of #4672 (KONZEPT E-101): without the organization's row of `hub.core_pull_counted` - the first save
    left it out beside a brief lock of the table (`shown.first`) - the reads answer the stored setting with nothing
    counted (`shown.counted`), and its size and `uncounted` are the figure the setting's row stores, never the number of
    its names at the request. The save stored the size of its eight names; the test then stores `STORED_SIZE` with the
    trigger switched off, and the counts, also the preview with `limit`, answer that figure beside the eight names.
    Any later write of the setting stores the size of its names again."""
    org = _no_setting_yet(desk, "insert")
    browser = desk.scene.admin.browser
    with psycopg.connect(migrated_db.writer_url) as locker:
        locker.execute("LOCK TABLE hub.core_pull_counted IN SHARE ROW EXCLUSIVE MODE")
        save = browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": EIGHT})
        locker.rollback()  # the lock ends without a write
    assert save.status_code == 200, save.text
    assert _counted(desk, org) is None  # the reads answer the fallback
    assert _stored_size(migrated_db, org) == len(EIGHT)  # the save stored the size with the names
    with migrated_db.admin() as admin:
        admin.execute("ALTER TABLE hub.core_pull_overview DISABLE TRIGGER core_pull_overview_size")
        try:
            admin.execute("UPDATE hub.core_pull_overview SET size = %s WHERE org_id = %s", (STORED_SIZE, org))
        finally:
            admin.execute("ALTER TABLE hub.core_pull_overview ENABLE ALWAYS TRIGGER core_pull_overview_size")
    assert _stored_size(migrated_db, org) == STORED_SIZE
    counts = browser.get(f"/v1/orgs/{org}/pulls/open-counts")
    preview = browser.get(f"/v1/orgs/{org}/pulls/open-counts?limit=2")
    assert counts.status_code == 200, counts.text
    assert preview.status_code == 200, preview.text
    answer = counts.json()
    assert answer["repos"] == [{"repo": name, "open": None} for name in EIGHT]
    assert (answer["total"], answer["uncounted"], answer["figures"]) == (None, STORED_SIZE, None)
    first = preview.json()
    assert first["repos"] == [{"repo": name, "open": None} for name in EIGHT[:2]]
    assert (first["repos_total"], first["uncounted"]) == (STORED_SIZE, STORED_SIZE)
    assert browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": NINE}).status_code == 200
    assert _stored_size(migrated_db, org) == len(NINE)  # the trigger stores the size with every write of the names


MARKED = 3
"""How many of the stored entries of the setting's row the test leaves marked as without a current count: a read that
marks the names at the request would name all of `EIGHT`, one that reads the stored entries names these. The trigger
`core_pull_overview_unsettled` stores the entries with the names (migration
`20270101235000_pull_overview_unsettled`)."""


def _stored_unsettled(database: HubDatabase, org: UUID) -> list[dict[str, Any]] | None:
    with psycopg.connect(database.writer_url, autocommit=True) as connection:
        row = connection.execute("SELECT unsettled FROM hub.core_pull_overview WHERE org_id = %s", (org,)).fetchone()
    return None if row is None else list(row[0])


def test_after_a_pass_that_rolled_back_the_reads_name_the_uncounted_repositories_the_setting_stores(
    desk: Desk, migrated_db: HubDatabase
) -> None:
    """Review 2 of #5076 (KONZEPT E-101): the first save left the organization's row of `hub.core_pull_counted` out
    beside a pass that held it, and the pass rolled back, so no row exists. `show=uncounted` then names the entries the
    setting's row stores with their mark (`hub.core_pull_overview.unsettled`), written by the save's own statement
    before any request - the same entries `shown.first` stores -, and marks none at the request. The test then stores
    entries of which only `MARKED` carry the mark, with the trigger switched off: the answer names exactly these, and
    every repository without `show`. Any later write of the setting stores the entries of its names again."""
    org = _no_setting_yet(desk, "insert")
    browser = desk.scene.admin.browser
    with PassHolder(desk, org, GIVE_UP_SECONDS, roll_back=True).holding() as held:
        save = browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": EIGHT})
        assert held.thread.is_alive()  # the pass held the row through the save
    assert save.status_code == 200, save.text
    assert held.rolled_back
    assert _counted(desk, org) is None  # the pass's row is gone with its rollback, and the save left its own out
    entries = [shown._uncounted(name) for name in EIGHT]
    assert _stored_unsettled(migrated_db, org) == entries  # stored with the names, as `shown.first` stores them

    def only() -> dict[str, Any]:
        answer = browser.get(f"/v1/orgs/{org}/pulls/open-counts?show=uncounted")
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    first = only()
    assert first["repos"] == [{"repo": name, "open": None} for name in EIGHT]
    assert (first["uncounted"], first["uncounted_named"]) == (len(EIGHT), True)
    kept = [{**entry, shown.UNCOUNTED: place < MARKED} for place, entry in enumerate(entries)]
    with migrated_db.admin() as admin:
        admin.execute("ALTER TABLE hub.core_pull_overview DISABLE TRIGGER core_pull_overview_unsettled")
        try:
            admin.execute("UPDATE hub.core_pull_overview SET unsettled = %s WHERE org_id = %s", (Jsonb(kept), org))
        finally:
            admin.execute("ALTER TABLE hub.core_pull_overview ENABLE ALWAYS TRIGGER core_pull_overview_unsettled")
    assert _stored_unsettled(migrated_db, org) == kept
    assert only()["repos"] == [{"repo": name, "open": None} for name in EIGHT[:MARKED]]
    whole = browser.get(f"/v1/orgs/{org}/pulls/open-counts")
    assert whole.status_code == 200, whole.text
    assert whole.json()["repos"] == [{"repo": name, "open": None} for name in EIGHT]
    assert "uncounted_named" not in whole.json()
    assert browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": NINE}).status_code == 200
    assert _stored_unsettled(migrated_db, org) == [shown._uncounted(name) for name in NINE]


@pytest.mark.timing
@pytest.mark.parametrize("kind", ["insert", "update"])
def test_the_first_save_beside_a_pass_that_holds_the_counted_row_is_answered_within_the_maximum(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The figure of the first save's wait for a pass (Review 2 of #4622, ADR-1191 V51): the pass holds the
    organization's row of `hub.core_pull_counted` `HOLD_SECONDS` after its settlement, twice the bound, so a save that
    waits for it shows it; the request and every statement of the route within the maximum, measured at the hub, the
    insert of that row (`shown.FIRST`) named with its own figure."""
    org = _no_setting_yet(desk, kind)
    found = _measured(monkeypatch)
    report = Report()
    with PassHolder(desk, org, HOLD_SECONDS).holding():
        started = time.perf_counter()
        answer = desk.scene.admin.browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": EIGHT})
        client = (time.perf_counter() - started) * 1000
        assert answer.status_code == 200, answer.text
    report.add(found, f"first save, a pass holds the counted row ({kind})", saves=1)
    counted = _slowest(found, "INSERT INTO hub.core_pull_counted")
    report.lines.append(
        f"first save ({kind}): {client:.1f} ms at the client; `shown.FIRST` slowest {counted[1]:.1f} ms of {counted[0]}"
    )
    print(report.lines[-1])
    job_summary("`routes/test_pull_overview_lock_timing.py` (first save beside a pass): " + "; ".join(report.lines))
    assert report.over == 0, report.lines
    assert report.slowest <= BOUND * 1000, report.lines
