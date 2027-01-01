"""U-HUB-stream sweep timing (ADR-1191 sections 1 and 6, F-PR2681 of the hub call inventory): every single statement of
the sweep of the task `live.leases` (`agent_hub.stream.browser.sweep`) answers within the maximum with both tables far
above one page - `LEASES` leases, half of them expired, and `FRAMES` frames, half of them without a valid lease - while
one transaction holds an expired lease `FOR SHARE` and its frame (a frame post, `post_live`) and another renews an
expired lease without committing. Before #2681 the sweep waited for each of them (312 and 307 ms, tr-e5b7713aca25) and
its two statements read the whole tables (98.1 and 549.8 ms at 1,000,000 leases).

A whole lap of rounds runs, from the start of both tables until each comes round again, every statement timed by the
hub's own figures (`agent_hub.http.timing`), each single one against the bound - no average, no percentile. The lap
deletes every expired lease and every frame without a valid lease except the held ones. The plans read both tables by
their primary keys (no sequential scan of either). The seed is the test's own (`seeding`), then `quiet`. Synthetic
data.

The test marked `timing` holds the bound. The test of every run (ADR-3753) reads the same plans and runs the same lap
over the same rows, below which the planner reads the tables whole, and judges no time."""

from __future__ import annotations

import sys
import time
import uuid
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.http import maximum, timing
from agent_hub.stream import browser
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.quiet import quiet
from tests.platform.hub.seeding import seeding

LEASES = 200_000
FRAMES = 200_000
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every statement within the maximum, each single one."""
JOB = "live.leases"
OWNER = f"task {JOB}"
NOW = FIXED_NOW
EXPIRED = NOW - timedelta(seconds=1)
VALID = NOW + timedelta(seconds=browser.LEASE_SECONDS)

_SEED = (
    "INSERT INTO hub.browser_watch (session_id, instance, until, kbps)"
    " SELECT gen_random_uuid(), 'p', CASE WHEN g %% 2 = 0 THEN %(valid)s ELSE %(expired)s END, 1000"
    " FROM generate_series(1, %(count)s) g"
)
_FRAMES = (
    "INSERT INTO hub.browser_live (session_id, browser_id, seq, frame, received_at)"
    " SELECT session_id, 'br-0123456789ab', 0, '{}'::jsonb, %(now)s FROM hub.browser_watch WHERE until > %(now)s"
    " UNION ALL SELECT gen_random_uuid(), 'br-0123456789ab', 0, '{}'::jsonb, %(now)s"
    " FROM generate_series(1, %(orphans)s)"
)


def _seed(pool: ConnectionPool[psycopg.Connection[Any]], posted: uuid.UUID, renewed: uuid.UUID) -> None:
    with seeding(pool) as connection:
        connection.execute(_SEED, {"valid": VALID, "expired": EXPIRED, "count": LEASES - 2})
        for session in (posted, renewed):
            connection.execute(
                "INSERT INTO hub.browser_watch (session_id, instance, until, kbps) VALUES (%s, 'p', %s, 1000)",
                (session, EXPIRED),
            )
        connection.execute(_FRAMES, {"now": NOW, "orphans": FRAMES // 2 - 1})
        connection.execute(
            "INSERT INTO hub.browser_live (session_id, browser_id, seq, frame, received_at)"
            " VALUES (%s, 'br-0123456789ab', 0, '{}', %s)",
            (posted, NOW),
        )


def _plans(pool: ConnectionPool[psycopg.Connection[Any]]) -> list[str]:
    """The plans of the two statements in the middle of the tables."""
    middle = uuid.UUID(int=1 << 127)
    found: list[str] = []
    with seeding(pool) as connection:
        for statement, values in (
            (browser._SWEEP_LEASES, {"session": middle, "instance": "", "now": NOW, "limit": browser.SWEEP_LIMIT}),
            (browser._SWEEP_FRAMES, {"after": middle, "now": NOW, "limit": browser.SWEEP_LIMIT}),
        ):
            rows = connection.execute("EXPLAIN " + statement, values).fetchall()
            found.append("\n".join(str(row[0]) for row in rows))
    return found


def _by_their_keys(plans: list[str]) -> None:
    """Each statement takes its page after its position, and every other scan of a primary key looks up a session: the
    line below each scan is its `Index Cond`, so a walk of a whole key that only names it fails."""
    pages = ("browser_watch_pkey", "(ROW(session_id, instance) > "), ("browser_live_pkey", "(session_id > ")
    for plan, (index, position) in zip(plans, pages, strict=True):
        lines = plan.splitlines()
        scans = [(line, lines[number + 1].strip()) for number, line in enumerate(lines[:-1]) if "_pkey on " in line]
        assert [index in line for line, key in scans if key.startswith(f"Index Cond: {position}")] == [True], plan
        by_session = "Index Cond: (session_id = ", "Index Cond: ((session_id = "
        assert all(key.startswith((f"Index Cond: {position}", *by_session)) for _line, key in scans), plan
        assert "Seq Scan on browser_watch" not in plan, plan
        assert "Seq Scan on browser_live" not in plan, plan


def _counts(pool: ConnectionPool[psycopg.Connection[Any]]) -> tuple[int, int]:
    """The expired leases, and the frames without a valid lease."""
    with seeding(pool) as connection:
        row = connection.execute(
            "SELECT (SELECT count(*) FROM hub.browser_watch WHERE until <= %(now)s),"
            " (SELECT count(*) FROM hub.browser_live l WHERE NOT EXISTS (SELECT 1 FROM hub.browser_watch w"
            " WHERE w.session_id = l.session_id AND w.until > %(now)s))",
            {"now": NOW},
        ).fetchall()[0]
    return int(row[0]), int(row[1])


def _lap(
    hub_pool: ConnectionPool[psycopg.Connection[Any]], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[timing.StatementFigures], list[str]]:
    """The plans, then a whole lap beside the held rows, which it leaves; the statements of the sweep and the lines
    that tell them."""
    posted, renewed = uuid.uuid4(), uuid.uuid4()
    _seed(hub_pool, posted, renewed)
    quiet(migrated_db, "hub.browser_watch", "hub.browser_live")
    plans = _plans(hub_pool)
    print("\n\n".join(plans))
    _by_their_keys(plans)
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    rounds: list[browser.Swept] = []
    begun = time.perf_counter()
    with (
        migrated_db.connect(migrated_db.writer_role) as share,
        migrated_db.connect(migrated_db.writer_role) as renewal,
    ):
        share.execute("SELECT 1 FROM hub.browser_watch WHERE session_id = %s FOR SHARE", (posted,))
        share.execute("UPDATE hub.browser_live SET seq = 1 WHERE session_id = %s", (posted,))
        renewal.execute("UPDATE hub.browser_watch SET until = %s WHERE session_id = %s", (VALID, renewed))
        position = browser.Swept()
        lapped = {"lease": False, "frame": False}  # each table came round again: its last page was short
        with timing.attributed(JOB, "task"):
            while not all(lapped.values()):
                assert len(rounds) <= max(LEASES, FRAMES) // browser.SWEEP_LIMIT + 2
                with hub_pool.connection() as connection, connection.transaction():
                    position = browser.sweep(connection, NOW, position)
                rounds.append(position)
                lapped["lease"] = lapped["lease"] or position.lease is None
                lapped["frame"] = lapped["frame"] or position.frame is None
        left = _counts(hub_pool)
        share.rollback()
        renewal.rollback()
    lap = time.perf_counter() - begun
    statements = [item for item in found.snapshot().statements if item.owner == OWNER]
    lines = [
        f"sweep lap: {len(rounds)} rounds in {lap:.1f} s, {sum(r.leases for r in rounds)} leases and"
        f" {sum(r.frames for r in rounds)} frames deleted, left {left} (held rows)"
    ]
    lines.extend(
        f"{item.shape.text[:60]!r} x{item.count}, slowest {item.largest * 1000:.1f} ms, {item.over} over"
        for item in sorted(statements, key=lambda statement: -statement.largest)
    )
    print("\n".join(lines))
    assert sum(item.count for item in statements) >= 2 * len(rounds), lines
    assert left == (2, 1), lines  # the two held leases and the held frame, for the next lap
    assert _counts(hub_pool) == (2, 1)
    return statements, lines


def _vacuumed(database: HubDatabase, *tables: str) -> None:
    """The statistics `quiet` gives the seeded tables, without its wait for the autovacuum and its checkpoint: the test
    of every run judges no time, so nothing of the server has to be idle."""
    with database.admin() as admin:
        for table in tables:
            admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {table}")


def test_a_lap_of_the_sweep_reads_both_tables_by_their_keys_and_leaves_the_held_rows(
    hub_pool: ConnectionPool[psycopg.Connection[Any]], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "quiet", _vacuumed)
    _lap(hub_pool, migrated_db, monkeypatch)


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_every_sweep_statement_answers_within_the_maximum_beside_held_rows_at_volume(
    hub_pool: ConnectionPool[psycopg.Connection[Any]], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    statements, lines = _lap(hub_pool, migrated_db, monkeypatch)
    assert sum(item.over for item in statements) == 0, lines
    assert max(item.largest for item in statements) <= BOUND, lines
