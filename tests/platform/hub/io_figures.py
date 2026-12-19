"""The test server's WAL, I/O and checkpoint figures of one timing measurement, printed when the test ends.

A timing test measures single calls of the hub; a call that commits waits for the flush of its WAL. Whether a slow call
met a slow flush of the machine's disk is not visible in the call's own time, so every test marked `timing` prints,
when it ends, what the server did since its measurement began: since `quiet` (`tests/platform/hub/quiet.py`) ended,
or since the test began where it calls no `quiet`. pytest shows the output of a failing test, so a red timing part in
CI carries the figures of the measurement that failed.

A backend adds its WAL and I/O counters to the server's shared statistics at most once per second, and one that goes
idle within that second only 10 s later (PostgreSQL 16; the hub's pool keeps its backends open and idle). So `report`
of a failed call waits until the counters stayed the same for `SETTLE_SECONDS` before it takes its end, at most
`SETTLE_LIMIT_SECONDS` per test, `WAIT_BUDGET_SECONDS` per test process and within the test's hard limit (the hub
conftest's `pytest_runtest_protocol`); when they still changed, the section says so, and then up to the last second
of each backend is missing at its end. Its last line says how long after the call the end was taken: what the server
did until then (an autovacuum, a checkpoint, the test's own writes after the call) is counted as well. A passed call
waits for nothing. The beginning (`mark`, `begin`) waits for
nothing either, because that wait would cost every timing test 11 s: up to the last second of each backend's work
before it (the seed, `quiet`'s own `VACUUM`) can still be unflushed there and is then counted into the measurement.
The record of a single slow statement is the server's log (`log_min_duration_statement`, set by
`scripts/ci_postgres_observe.sql` in CI), not these figures.

The figures are differences of the server's own counters (PostgreSQL 16): `pg_stat_wal` (WAL records, bytes, writes and
syncs with their times, buffers full), `pg_stat_io` summed by backend type (writes, writebacks and fsyncs with their
times) and the checkpointer of `pg_stat_bgwriter` (timed and requested checkpoints, their write and sync times). The
times are recorded only where the server tracks them (`track_wal_io_timing`, `track_io_timing`, set by
`scripts/ci_postgres_observe.sql` in CI); elsewhere they stay 0. The counters are the whole server's: a timing part
runs its tests one at a time, so they are the test's. Reading them changes nothing, and a failure to read them never
fails a test - it is printed instead.
"""

from __future__ import annotations

import math
import os
import time
from typing import Any

import psycopg

TEST_POSTGRES = "AGENT_HUB_TEST_POSTGRES"
_WAL = (
    "SELECT wal_records, wal_fpi, wal_bytes, wal_buffers_full, wal_write, wal_sync, wal_write_time, wal_sync_time"
    " FROM pg_catalog.pg_stat_wal"
)
_WAL_NAMES = ("records", "fpi", "bytes", "buffers_full", "writes", "syncs", "write_ms", "sync_ms")
_IO = (
    "SELECT backend_type, sum(coalesce(writes, 0)), sum(coalesce(write_time, 0)), sum(coalesce(writebacks, 0)),"
    " sum(coalesce(writeback_time, 0)), sum(coalesce(fsyncs, 0)), sum(coalesce(fsync_time, 0))"
    " FROM pg_catalog.pg_stat_io GROUP BY backend_type"
)
_IO_NAMES = ("writes", "write_ms", "writebacks", "writeback_ms", "fsyncs", "fsync_ms")
_CHECKPOINTS = (
    "SELECT checkpoints_timed, checkpoints_req, checkpoint_write_time, checkpoint_sync_time"
    " FROM pg_catalog.pg_stat_bgwriter"
)
_CHECKPOINT_NAMES = ("timed", "requested", "write_ms", "sync_ms")

SETTLE_SECONDS = 11.0
"""How long the counters must stay the same before `report` of a failed call takes its end: longer than the 10 s after
which an idle backend of PostgreSQL 16 adds what it has not flushed yet (`PGSTAT_IDLE_INTERVAL`)."""
SETTLE_LIMIT_SECONDS = 30.0
"""The longest wait of one failed test: counters that still change then (a hub job that keeps writing) end it."""
WAIT_BUDGET_SECONDS = 90.0
"""The longest wait of all failed tests of one test process together, so a timing part with many failures keeps the
9 minutes of its job (`.github/workflows/platform-runner.yml`); after it a failed call waits for nothing."""
POLL_SECONDS = 0.5
CONNECT_TIMEOUT_SECONDS = 3
"""How long the connection of `snapshot` may take."""
QUERY_TIMEOUT_MS = 2000
"""How long one query of `snapshot` may take (`statement_timeout`)."""
SNAPSHOT_SECONDS = CONNECT_TIMEOUT_SECONDS + 3 * QUERY_TIMEOUT_MS / 1000
"""The longest one `snapshot` takes, its connection and its three queries, against a server that runs but does not
answer; the wait of `_flushed` runs at most `POLL_SECONDS` and this past its end."""

Snapshot = dict[str, dict[str, float]]

_since: list[Snapshot] = []
"""The snapshot `quiet` took at its end, for the test that runs now (`mark`, `report`)."""
_waited: list[float] = [0.0]
"""The seconds the failed tests of this process waited for the flush so far (`WAIT_BUDGET_SECONDS`)."""


def snapshot() -> Snapshot | None:
    """The server's counters now; None without a test server or when they cannot be read, also when a query of them
    does not answer within `QUERY_TIMEOUT_MS` (the report hook must never hang until the test's hard limit)."""
    url = os.environ.get(TEST_POSTGRES)
    if not url:
        return None
    try:
        timeout = f"-c statement_timeout={QUERY_TIMEOUT_MS}"
        with psycopg.connect(
            url, autocommit=True, connect_timeout=CONNECT_TIMEOUT_SECONDS, options=timeout
        ) as connection:
            wal = connection.execute(_WAL).fetchone()
            io = connection.execute(_IO).fetchall()
            checkpoints = connection.execute(_CHECKPOINTS).fetchone()
    except psycopg.Error as error:
        print(f"io figures: not read ({type(error).__name__})")
        return None
    found: Snapshot = {
        "wal": dict(zip(_WAL_NAMES, (float(value or 0) for value in wal or ()), strict=False)),
        "checkpoints": dict(zip(_CHECKPOINT_NAMES, (float(value or 0) for value in checkpoints or ()), strict=False)),
    }
    for row in io:
        found[f"io {row[0]}"] = dict(zip(_IO_NAMES, (float(value or 0) for value in row[1:]), strict=True))
    return found


def mark() -> None:
    """Keep the counters now as the beginning of the measurement (`quiet` calls it last)."""
    taken = snapshot()
    _since.clear()
    if taken is not None:
        _since.append(taken)


def begin() -> Snapshot | None:
    """The counters at the beginning of a test, used where the test calls no `quiet`; forgets an earlier `mark`."""
    _since.clear()
    return snapshot()


def report(started: Snapshot | None, *, failed: bool = False, within: float | None = None) -> str | None:
    """The differences since the measurement began (the `mark` of `quiet`, else `started`), one line per group with
    a value that changed; None when no snapshot was taken. For a `failed` call the end is taken once the backends
    flushed (`_flushed`), waiting at most `within` seconds (the time left before the test's hard limit; None: no
    such limit)."""
    since = _since[-1] if _since else started
    _since.clear()
    ended, note = _flushed(within) if failed else (snapshot(), None)
    if since is None or ended is None:
        return None
    lines = []
    for group, values in ended.items():
        before = since.get(group, {})
        changed = {name: value - before.get(name, 0.0) for name, value in values.items()}
        shown = ", ".join(f"{name} {_number(value)}" for name, value in changed.items() if value)
        if shown:
            lines.append(f"  {group}: {shown}")
    wal = {name: ended["wal"].get(name, 0.0) - since.get("wal", {}).get(name, 0.0) for name in ("syncs", "sync_ms")}
    mean = wal["sync_ms"] / wal["syncs"] if wal["syncs"] else 0.0
    head = f"io figures since the measurement began (WAL fsync mean {mean:.2f} ms over {_number(wal['syncs'])} syncs):"
    return "\n".join([head, *lines, *([note] if note else [])])


def _flushed(within: float | None) -> tuple[Snapshot | None, str]:
    """The counters once they stayed the same for `SETTLE_SECONDS`, so every idle backend has added what it held; at
    the end of the wait allowed (`SETTLE_LIMIT_SECONDS`, what is left of `WAIT_BUDGET_SECONDS`, `within`) the counters
    then; None as soon as they cannot be read. The note says how long after the call they were taken - what the server
    did until then, also after the call, is in the figures - and whether the wait ended first."""
    began = time.monotonic()
    allowed = min(SETTLE_LIMIT_SECONDS, WAIT_BUDGET_SECONDS - _waited[0], math.inf if within is None else within)
    ended = snapshot()
    steady = began
    limited = ""
    while ended is not None and time.monotonic() - steady < SETTLE_SECONDS:
        if time.monotonic() - began >= allowed:
            limited = (
                f"  not flushed: the wait ended after {time.monotonic() - began:.1f} s (at most"
                f" {SETTLE_LIMIT_SECONDS:.0f} s per test, {WAIT_BUDGET_SECONDS:.0f} s per test process, and within the"
                f" test's hard limit) before the figures stayed the same for {SETTLE_SECONDS:.0f} s, so up to the last"
                " second of each backend is missing\n"
            )
            break
        time.sleep(POLL_SECONDS)
        now = snapshot()
        if now != ended:
            ended, steady = now, time.monotonic()
    _waited[0] += time.monotonic() - began
    taken = (
        f"  end taken {steady - began:.1f} s after the call, the last change of the figures; what the server did until"
        " then is counted, also after the call"
    )
    return ended, limited + taken


def _number(value: Any) -> str:
    return f"{value:.1f}" if isinstance(value, float) and not value.is_integer() else f"{int(value)}"
