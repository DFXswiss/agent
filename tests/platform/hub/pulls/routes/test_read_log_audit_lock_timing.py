"""U-HUB-read-log-audit-lock (timing, ADR-1191 sections 2, 3 and 6, rule E-87): the read log's background work - its
regular sweep and the final flush of a stop - never waits for the global audit lock, and never holds it so long that
an API call that writes to the chain waits beyond the maximum (ADR-063 section 3 amendment of 2026-12-19).

The scene has the volume of `tests/platform/hub/audit/test_readwait_timing.py` (a chain of 2 million stand-in rows,
2 million chained rows of `hub.audit_read_wait` and `readwait.BATCH` * 5 waiting ones). Two phases, each measured at
the hub (`agent_hub.http.timing`: every statement by its shape and owner, every request by its route, section 2):

1. The lock held over the maximum at a time: another transaction holds the audit lock for `HOLD_SECONDS`, lets go for
   `GAP_SECONDS`, and takes it again, throughout. The read log has `WINDOWS` windows with repeats and the waiting
   rows. Regular sweeps and the final flush end at once, each measured whole: what they cannot append they store to
   wait for its place, and a pass after the holder stopped appends it. No statement of `task read_log` and no sweep
   may take longer than the maximum (before this fix its `pg_advisory_xact_lock` waited out the hold, and its
   `audit.repeat` rows were appended one by one under one hold of the lock).
2. Ordinary API writes competing with the sweep: `PUT /v1/orgs/{org}/pull-overview` takes the audit lock and appends
   its audit row (as the writes of the hub do) `CALLS` times, while the read log sweeps again and again over
   `WINDOWS` new windows with repeats and `WINDOWS` new waiting rows each round. Every single request must answer
   within the maximum, measured at the hub and at the client.

Every figure is printed before it is checked, so a run of the code before the fix shows its figures too."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, verify_chain
from agent_hub.db.pool import transaction
from agent_hub.http import limits, maximum, timing
from agent_hub.http.readlog import REPEAT_ACTION, ReadLog
from tests.platform.hub import statement_budget
from tests.platform.hub.audit.test_readwait_timing import SEEDED, WAITING, _seed
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.test_pull_overview_timing import SETTING
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call and every statement within the maximum, each single one."""
HOLD_SECONDS = 1.5 * maximum.DEFAULT_SECONDS
"""How long another transaction holds the audit lock at a time: over the maximum, so a wait for it is seen (DFX task
#2254 met a hold of 250 ms)."""
GAP_SECONDS = 0.050
"""How long it lets go between two holds."""
WINDOWS = 1000
"""Windows with repeats per round: `WINDOWS / readwait.BATCH` batches of repeat rows."""
CALLS = 100
"""API writes of phase 2 at least."""
ROUNDS = 3
"""Sweep rounds phase 2 writes beside at least (more writes while the sweep has not made them)."""
MAX_CALLS = 3000
"""API writes of phase 2 at most."""
OWNER = "task read_log"
ROUTE = "/v1/orgs/{org}/pull-overview"
Figures = list[tuple[str, int, int, float]]
"""`(statement, count, over, largest ms)` of the read log's statement shapes."""


class LockHolder:
    """A transaction outside the hub's pool that holds the audit lock `HOLD_SECONDS`, lets go `GAP_SECONDS`, again and
    again until `stop`; the holds it got."""

    def __init__(self, database: HubDatabase) -> None:
        self.database = database
        self.running = threading.Event()
        self.holding = threading.Event()
        self.holds = 0
        self.thread = threading.Thread(target=self._run, name="audit-lock-holder")

    def _run(self) -> None:
        with psycopg.connect(self.database.writer_url, autocommit=True) as connection:
            while self.running.is_set():
                with connection.transaction():
                    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
                    self.holds += 1
                    self.holding.set()
                    time.sleep(HOLD_SECONDS)
                time.sleep(GAP_SECONDS)

    @contextmanager
    def running_holds(self) -> Iterator[None]:
        self.running.set()
        self.thread.start()
        assert self.holding.wait(10), "the holder never took the audit lock"
        try:
            yield
        finally:
            self.running.clear()
            self.thread.join(30)


def _windows(log: ReadLog, round_no: int) -> None:
    """`WINDOWS` windows of one read (by their query), each with one repeat."""
    row = AuditRow(at=FIXED_NOW, actor_kind="hub", action="read.me", result="ok")
    for index in range(WINDOWS):
        query = f"r{round_no}-{index}"
        log.admit(row, query)
        log.admit(row, query)


def _waiting_rows(pool: Any, count: int) -> None:
    """`count` first rows of reads that met the held lock and wait for their place (`readwait.store`)."""
    row = AuditRow(at=FIXED_NOW, actor_kind="hub", action="read.me", result="ok")
    with transaction(pool) as connection:
        for _ in range(count):
            readwait.store(connection, row)


def _read_log_statements(found: timing.Timings) -> list[tuple[str, int, int, float]]:
    """`(statement, count, over, largest ms)` of every statement shape of the read log's work."""
    return [
        (item.shape.text[:60], item.count, item.over, item.largest * 1000)
        for item in found.snapshot().statements
        if item.owner == OWNER
    ]


def _report(title: str, rows: list[tuple[str, int, int, float]]) -> list[str]:
    lines = [
        f"{title}: {statement!r} x{count}, {over} over the maximum, slowest {largest:.1f} ms"
        for statement, count, over, largest in rows
    ]
    print("\n".join(lines))
    return lines


def _head(pool: Any) -> int:
    with pool.connection() as connection:
        found = connection.execute("SELECT max(seq) FROM hub.audit").fetchone()
    assert found is not None
    return int(found[0])


def _repeats(pool: Any, after: int) -> int:
    with pool.connection() as connection:
        found = connection.execute(
            "SELECT count(*), coalesce(sum((detail->>'repeats')::int), 0) FROM hub.audit"
            " WHERE seq > %s AND action = %s",
            (after, REPEAT_ACTION),
        ).fetchone()
    assert found is not None
    return int(found[1])


def _verified(pool: Any, start: int) -> None:
    """No row waits for its place any more, and the chain after `start` verifies."""
    with pool.connection() as connection:
        assert readwait.status(connection)["waiting"] == 0
        assert verify_chain(connection, from_seq=start + 1).ok


def _phase_one(pool: Any, database: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> tuple[Figures, float, list[str]]:
    """The lock held 250 ms at a time (module docstring): the read log's statements, its slowest regular sweep and the
    lines of the report."""
    measured = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", measured)
    now = [0.0]
    log = ReadLog(pool, monotonic=lambda: now[0])
    start = _head(pool)
    _windows(log, 0)  # the lock is free: every first row has its place at once
    now[0] = 10 * log.window  # every window has expired: the next sweep ends them all
    holder = LockHolder(database)
    sweeps: list[float] = []
    written = 0
    with holder.running_holds(), timing.attributed("read_log", "task"):
        for _ in range(5):
            started = time.perf_counter()
            written += log.flush(all_windows=False)  # a regular sweep: never waits for the lock
            sweeps.append(time.perf_counter() - started)
            time.sleep(GAP_SECONDS)
        started = time.perf_counter()
        written += log.flush(final=True)  # the final flush of a stop: never waits for the lock either
        final_seconds = time.perf_counter() - started
        holds = holder.holds
    with timing.attributed("read_log", "task"):
        readwait.chain_all(pool)  # the holder has stopped: a later sweep appends what waits
    statements = _read_log_statements(measured)
    lines = _report("phase 1 (lock held 250 ms)", statements)
    summary = (
        f"phase 1: {holds} holds of 250 ms, regular sweeps slowest {max(sweeps) * 1000:.1f} ms, final flush"
        f" {final_seconds * 1000:.0f} ms for {WINDOWS} repeat rows and {WAITING} waiting rows"
    )
    print(summary)
    lines.append(summary)
    assert written == WINDOWS
    assert _repeats(pool, start) == WINDOWS
    _verified(pool, start)
    return statements, max([*sweeps, final_seconds]), lines


def _phase_two(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> tuple[Figures, timing.RouteFigures, list[float], int, list[str]]:
    """Ordinary API writes competing with the read log's sweeps (module docstring): the read log's statements, the
    hub's figures of the route, each write's time at the client, the sweep rounds and the lines of the report."""
    pool = desk.hub.pool
    org = desk.scene.org
    admin = desk.scene.admin.browser
    measured = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", measured)
    log = ReadLog(pool)
    start = _head(pool)
    done = threading.Event()
    rounds = [0]
    failures: list[BaseException] = []

    def sweeper() -> None:
        with timing.attributed("read_log", "task"):
            while not done.is_set():
                rounds[0] += 1
                try:
                    _windows(log, rounds[0])
                    _waiting_rows(pool, WINDOWS)
                    log.flush()  # every window ends: `WINDOWS` repeat rows, and the waiting rows are chained
                except Exception as exc:  # reported by the test below
                    failures.append(exc)
                    return

    clients: list[float] = []
    thread = threading.Thread(target=sweeper, name="read-log-sweeper")
    thread.start()
    try:
        # at least `CALLS` writes, and on until the sweep made `ROUNDS` rounds beside them
        while len(clients) < CALLS or (rounds[0] < ROUNDS and len(clients) < MAX_CALLS and not failures):
            repos = SETTING if len(clients) % 2 == 0 else SETTING[:-1]
            started = time.perf_counter()
            response = admin.put(f"/v1/orgs/{org}/pull-overview", json={"repos": repos})
            clients.append(time.perf_counter() - started)
            assert response.status_code == 200, response.text
    finally:
        done.set()
        thread.join(120)
    assert not failures, failures
    log.flush(final=True)
    readwait.chain_all(pool)  # what a sweep stored to wait while a write held the lock
    route = [item for item in measured.snapshot().routes if item.route == ROUTE and item.method == "PUT"]
    assert len(route) == 1
    hub_figures = route[0]
    statements = _read_log_statements(measured)
    lines = _report("phase 2 (API writes beside the sweep)", statements)
    summary = (
        f"phase 2: {len(clients)} PUT {ROUTE} beside {rounds[0]} sweep rounds of {WINDOWS} repeat and {WINDOWS}"
        f" waiting rows: hub slowest {hub_figures.largest * 1000:.1f} ms, {hub_figures.over} over the maximum;"
        f" client slowest {max(clients) * 1000:.1f} ms, {sum(value > BOUND for value in clients)} over the maximum"
    )
    print(summary)
    lines.append(summary)
    assert _repeats(pool, start) == WINDOWS * rounds[0]
    _verified(pool, start)
    return statements, hub_figures, clients, rounds[0], lines


@pytest.fixture
def seeded(desk: Desk, migrated_db: HubDatabase) -> Desk:
    """The volume of the module docstring, seeded before the test's call as marked fixture setup
    (`tests/platform/hub/statement_budget.py`): its bulk inserts are the test's own SQL, reported with the test."""
    with statement_budget.fixture_setup("seeded"):
        _seed(desk.hub.pool)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return desk


@pytest.mark.timing
def test_the_read_log_never_holds_up_a_writer_of_the_audit_chain(
    seeded: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", MAX_CALLS * 10)
    seeded.hub.clock.advance(60)  # the admin's bucket, filled to 600 while the scene was made, refills to the new limit
    first, slowest_sweep, lines = _phase_one(seeded.hub.pool, migrated_db, monkeypatch)
    second, hub_figures, clients, rounds, more = _phase_two(seeded, monkeypatch)
    lines += more
    job_summary("`routes/test_read_log_audit_lock_timing.py`: " + "; ".join(lines))
    assert all(over == 0 for _statement, _count, over, _largest in first + second), lines
    assert all(largest <= BOUND * 1000 for _statement, _count, _over, largest in first + second), lines
    assert slowest_sweep < BOUND, lines
    assert hub_figures.count == len(clients), lines
    assert hub_figures.over == 0, lines
    assert all(value <= BOUND for value in clients), lines
    assert rounds >= ROUNDS, "the sweep did not compete with the writes long enough"
