"""U-HUB-open-counts-audit-lock (timing, ADR-1191, rule E-87): `GET /v1/orgs/{org}/pulls/open-counts` while writers of
the audit chain keep the global audit lock, as on 2026-12-18 in production (the read log's first row of a member's
counts waited 3558 ms in the statement `42389f250fe9`, the audit lock of `append_audits`).

A writer transaction holds the audit lock for `HOLD_SECONDS`, lets go for a moment and takes it again, throughout.
Every read is the first read of its read-log key (the read log's window is shorter than the time between two reads),
so each one stores its first row before its answer leaves - the case that waited in production. `CALLS` reads of the
counts go through the hub app (signature, rights, read log, statement, encoding) at the volume of
`test_pull_overview_timing.py`; every single request is measured and must answer within the maximum, and every read's
row is in the chain once the lock is free.

The test of every run (ADR-3753) judges no time: one writer holds the lock from before the first read until after the
last, so a read that waited for it would get no answer, and each read's row waits and then reaches the chain with one
flush of the hub's own read log."""

from __future__ import annotations

import statistics
import threading
import time
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK, verify_chain
from agent_hub.http import limits, maximum
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.pulls.routes.test_pull_overview import counts_path, get, put
from tests.platform.hub.pulls.routes.test_pull_overview_timing import PULLS, SEED, SEEDED, SETTING, counted
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

CALLS = 100
BOUND_SECONDS = maximum.of_seconds("GET /v1/orgs/{org}/pulls/open-counts")
CHAINED = "SELECT count(*) FROM hub.audit WHERE action = 'read.org.pull_open_counts'"
"""The reads of the counts whose first row is in the chain."""
WAITED = "SELECT count(*) FROM hub.audit_read_wait WHERE action = 'read.org.pull_open_counts'"
"""The reads of the counts whose first row was stored to wait (the lock was held when they came)."""
HOLD_SECONDS = 2.0
"""How long a writer holds the audit lock at a time (production: 3.6 s)."""


class LockHolder:
    """A writer of the chain that holds the audit lock again and again until `stop`."""

    def __init__(self, database: HubDatabase) -> None:
        self.database = database
        self.running = threading.Event()
        self.holding = threading.Event()
        self.thread = threading.Thread(target=self._run, name="audit-lock-holder")

    def _run(self) -> None:
        with psycopg.connect(self.database.writer_url, autocommit=True) as connection:
            while self.running.is_set():
                with connection.transaction():
                    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
                    self.holding.set()
                    deadline = time.monotonic() + HOLD_SECONDS
                    while self.running.is_set() and time.monotonic() < deadline:
                        time.sleep(0.01)
                time.sleep(0.005)  # a moment without the lock, as between two writers

    def start(self) -> None:
        self.running.set()
        self.thread.start()
        assert self.holding.wait(10), "the writer never took the audit lock"

    def stop(self) -> None:
        self.running.clear()
        self.thread.join(30)


def seeded(desk: Desk, owner: psycopg.Connection[Any], database: HubDatabase) -> str:
    """The volume of `test_pull_overview_timing.py` and the organization's setting; the path of the counts."""
    now = desk.hub.clock()
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, {"org": desk.scene.org, "now": now})
    quiet(database, *SEEDED)
    org = desk.scene.org
    counts = f"/v1/orgs/{org}/pulls/open-counts"
    assert desk.scene.admin.browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": SETTING}).status_code == 200
    counted(owner, database, org, now)
    assert {row["open"] for row in desk.scene.reader.browser.get(counts).json()["repos"]} == {PULLS - PULLS // 10}
    return counts


def _every_read_is_the_first(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every read is the first of its key: the window of the hub's read log is shorter than the time between two reads.
    It stays the hub's own log and no second one beside it: the hub's sweeper goes on, and beside it a flush of a second
    log would find the audit lock held and leave rows waiting, while `flush_read_log` first lets a sweep that runs at
    this moment end. The rows of the reads before are in the chain when this returns, so no count takes them for new."""
    monkeypatch.setattr(desk.hub.app.state.hub.read_log, "read_window", 0.000001)
    desk.hub.flush_read_log()


def test_the_counts_are_answered_while_a_writer_holds_the_audit_lock_and_their_rows_reach_the_chain(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())
    seed.pull(seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now), 1)
    put(desk, ["example-org/app"])
    free = get(desk, counts_path(desk))
    assert free["total"] == 1
    _every_read_is_the_first(desk, monkeypatch)

    def count(statement: str) -> int:
        return int(desk.fleet.rows(statement)[0][0])

    chained, waited = count(CHAINED), count(WAITED)
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as writer, writer.transaction():
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        for _ in range(3):
            assert get(desk, counts_path(desk)) == free
        assert (count(CHAINED), count(WAITED)) == (chained, waited + 3)
    desk.hub.flush_read_log()
    assert count(CHAINED) == chained + 3
    with desk.hub.pool.connection() as connection:
        assert verify_chain(connection).ok


@pytest.mark.timing
def test_the_counts_answer_within_the_maximum_while_writers_hold_the_audit_lock(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 10)
    counts = seeded(desk, owner, migrated_db)
    reader = desk.scene.reader.browser
    _every_read_is_the_first(desk, monkeypatch)
    with owner.cursor() as cursor:
        before = cursor.execute(CHAINED).fetchone()
        waited = cursor.execute(WAITED).fetchone()
    holder = LockHolder(migrated_db)
    durations: list[float] = []
    holder.start()
    try:
        for _ in range(CALLS):
            started = time.perf_counter()
            response = reader.get(counts)
            durations.append(time.perf_counter() - started)
            assert response.status_code == 200, response.text
        with owner.cursor() as cursor:
            contended = cursor.execute(WAITED).fetchone()
        assert holder.thread.is_alive(), "the writer stopped holding the audit lock"
    finally:
        holder.stop()
    assert waited is not None
    assert contended is not None
    # the reads met the held lock: their first rows were stored to wait, not appended at once
    assert contended[0] - waited[0] >= CALLS * 0.9, f"only {contended[0] - waited[0]} of {CALLS} reads met the lock"
    p50 = statistics.median(durations) * 1000
    p95 = statistics.quantiles(durations, n=100)[94] * 1000
    slowest = max(durations) * 1000
    over = sum(value > BOUND_SECONDS for value in durations)
    figures = f"open-counts under the audit lock: median {p50:.1f} ms, p95 {p95:.1f} ms, slowest {slowest:.1f} ms"
    print(f"{figures}, {over} of {CALLS} over the maximum")
    job_summary(f"`routes/test_open_counts_audit_lock_timing.py`: {figures}, {over} of {CALLS} over the maximum")
    # the lock is free: every read's first row reaches the chain (a waiting one with the sweep), and it verifies
    desk.hub.flush_read_log()
    with owner.cursor() as cursor:
        after = cursor.execute(CHAINED).fetchone()
    assert before is not None
    assert after is not None
    assert after[0] - before[0] == CALLS
    with desk.hub.pool.connection() as connection:
        assert verify_chain(connection).ok
    assert over == 0, figures
