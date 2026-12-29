"""U-HUB-analysis (kept counts, V54, migration `20261226160742_operation_counts`): the counts of
`GET /v1/device/workgroups/{wg}/operations?group_by=type` come from `hub.operation_count` and
`hub.operation_count_delta` and never drift from `hub.operation`: every kind of write, before and after the fold of the
job `analysis.operation_counts`, and every cut of a period at hours and days."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.analysis import counts, jobs
from agent_hub.analysis.reads import OPERATION_STATES, operations_statement
from agent_hub.crypto.encoding import format_time
from agent_hub.db.migrate import default_directory
from agent_hub.jobs import Job
from agent_hub.registry import JOBS, concat_sequences
from tests.platform.hub.analysis.support import Reads, pages_read
from tests.platform.hub.analysis.test_operations_timing import _SEED
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet

_FIRST = datetime(1, 1, 1, tzinfo=UTC)
_LAST = datetime(9999, 12, 31, 23, 59, 59, 999000, tzinfo=UTC)
"""The first and the last time a request can name."""
_DELTAS = "SELECT count(*) FROM hub.operation_count_delta"
_DERIVED = (
    "SELECT w.hours, date_bin(make_interval(hours => w.hours), o.created_at, timestamptz '1970-01-01 00:00:00+00'),"
    " o.type, o.state, COALESCE(o.error_code, ''), count(*) FROM hub.operation o"
    " CROSS JOIN (VALUES (1), (24), (168)) w (hours)"
    " GROUP BY 1, 2, 3, 4, 5 ORDER BY 1, 2, 3, 4, 5"
)
_KEPT = "SELECT hours, start, type, state, error_code, operations FROM hub.operation_count ORDER BY 1, 2, 3, 4, 5"
_RAW = (
    "SELECT type, state, error_code, count(*) FROM hub.operation WHERE wg_id = %(wg)s AND created_at >= %(since)s"
    " AND created_at < %(until)s AND (%(type)s::text IS NULL OR type = %(type)s)"
    " AND (%(state)s::text IS NULL OR state = %(state)s) GROUP BY 1, 2, 3 ORDER BY 4 DESC, 1, 2, 3"
)
"""The count as the route read it before: every operation of the period."""


@pytest.fixture
def reads(world: World, fleet: Fleet) -> Reads:
    return Reads.build(world, fleet)


def _rows(reads: Reads, query: str, params: Any = None) -> list[tuple[Any, ...]]:
    with reads.hub.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


def _assert_equal(reads: Reads, since: datetime, until: datetime) -> None:
    """The kept counts of a period are those of its operations, without and with each filter."""
    for op_type in (None, "github.push"):
        for state in (None, "failed"):
            params = {"wg": reads.wg, "since": since, "until": until, "type": op_type, "state": state}
            with reads.hub.pool.connection() as connection:
                kept = counts.grouped(connection, reads.wg, since, until, op_type=op_type, state=state, limit=1000)
            assert kept == _rows(reads, _RAW, params), (since, until, op_type, state)


def _fold(reads: Reads) -> int:
    folded = jobs.run_operation_counts(reads.hub.app.state.hub)
    assert _rows(reads, _DELTAS) == [(0,)]
    assert _rows(reads, _KEPT) == _rows(reads, _DERIVED)  # no number of 0 stays
    return folded


def _scene(reads: Reads) -> tuple[str, list[str]]:
    """240 operations over 24 days, at whole hours and days as well, of three types and four outcomes."""
    chosen = random.Random(54)
    session = reads.session(reads.task(reads.ago(days=25)), reads.ago(days=25))
    day = reads.now().astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=24)
    outcomes = (("succeeded", None), ("failed", "timeout"), ("failed", None), ("rejected", "params_invalid"))
    made = []
    for index in range(240):
        whole = index % 6 == 0
        at = day + timedelta(hours=chosen.randrange(576), seconds=0 if whole else chosen.random() * 3600)
        state, error = chosen.choice(outcomes)
        kind = chosen.choice(("github.push", "github.comment", "test.run"))
        made.append(reads.operation(session, at, op_type=kind, state=state, error=error))
    return session, made


def test_the_counts_of_any_period_are_those_of_its_operations(reads: Reads) -> None:
    _session, _made = _scene(reads)
    chosen = random.Random(1)
    day = reads.now().astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    periods = [
        (day - timedelta(days=24), day),  # seven days and days
        (day - timedelta(days=8), day),
        (day - timedelta(days=3, hours=5), day - timedelta(days=1, hours=-7)),  # whole hours
        (day - timedelta(days=2), day - timedelta(days=2) + timedelta(hours=1)),  # one hour
        (day - timedelta(days=2, minutes=20), day - timedelta(days=2, minutes=-20)),  # no whole hour, over midnight
        (day - timedelta(days=2, minutes=50), day - timedelta(days=2, minutes=10)),  # inside one hour
        (day - timedelta(days=92), day + timedelta(days=1)),
        (_FIRST, _FIRST + timedelta(days=2)),  # inside the first seven days there are
        (_FIRST, _FIRST + timedelta(days=30)),
        (_LAST - timedelta(hours=12), _LAST - timedelta(hours=10)),  # the last day there is
        (_LAST - timedelta(minutes=4), _LAST),
        (day - timedelta(days=8), _LAST),
    ]
    for _ in range(30):
        since = day - timedelta(days=chosen.random() * 24)
        periods.append((since, since + timedelta(hours=chosen.choice((0.2, 1.1, 5, 30, 60, 150, 400)))))
    for since, until in periods:  # every number still a delta row
        _assert_equal(reads, since, until)
    _fold(reads)
    for since, until in periods:  # every number folded
        _assert_equal(reads, since, until)


def test_the_counts_follow_every_write(reads: Reads, owner: psycopg.Connection[Any]) -> None:
    session, made = _scene(reads)
    assert _fold(reads) > 0
    since, until = reads.ago(days=26), reads.now() + timedelta(hours=1)
    # an operation goes through its states; the numbers of the states it leaves reach 0 and go
    current = reads.operation(session, reads.ago(minutes=5), state="received")
    _assert_equal(reads, since, until)
    _fold(reads)
    for state, error in (("accepted", None), ("executing", None), ("failed", "upstream_error")):
        reads.execute("UPDATE hub.operation SET state = %s, error_code = %s WHERE id = %s", state, error, current)
        _assert_equal(reads, since, until)
    _fold(reads)
    _assert_equal(reads, since, until)
    # a write of another column changes no number: no delta row
    reads.execute("UPDATE hub.operation SET finished_at = now() WHERE id = %s", current)
    assert _rows(reads, _DELTAS) == [(0,)]
    # one statement over many operations gives one row per number it changes
    reads.execute("UPDATE hub.operation SET state = 'expired', error_code = NULL WHERE type = 'test.run'")
    _assert_equal(reads, since, until)
    _fold(reads)
    with owner.transaction():
        owner.execute("DELETE FROM hub.operation WHERE id = ANY(%s::uuid[])", (made[:50],))
    _assert_equal(reads, since, until)
    _fold(reads)
    _assert_equal(reads, since, until)


def test_a_rolled_back_write_counts_nothing(reads: Reads, migrated_db: HubDatabase) -> None:
    _scene(reads)
    _fold(reads)
    writer = migrated_db.connect(migrated_db.writer_role)
    try:
        writer.execute("UPDATE hub.operation SET state = 'expired'")
        writer.rollback()
    finally:
        writer.close()
    assert _rows(reads, _DELTAS) == [(0,)]
    _assert_equal(reads, reads.ago(days=26), reads.now())


def test_writers_never_wait_for_each_others_counts_or_the_fold(reads: Reads, migrated_db: HubDatabase) -> None:
    """Two writers change operations of the same hour, type and state and stay open, while the fold runs: with a lock
    timeout of 50 ms none of them waits."""
    session = reads.session(reads.task(reads.ago(hours=3)), reads.ago(hours=3))
    at = reads.ago(hours=2)
    pair = [reads.operation(session, at, state="accepted") for _ in range(2)]
    writers = [migrated_db.connect(migrated_db.writer_role) for _ in pair]
    try:
        for connection, operation in zip(writers, pair, strict=True):
            connection.execute("SET lock_timeout = '50ms'")
            connection.execute("UPDATE hub.operation SET state = 'succeeded' WHERE id = %s", (operation,))
        assert jobs.run_operation_counts(reads.hub.app.state.hub) == 2
        for connection in writers:
            connection.commit()
    finally:
        for connection in writers:
            connection.close()
    _assert_equal(reads, reads.ago(hours=5), reads.now())
    _fold(reads)


def test_a_fold_gives_way_to_a_fold_that_holds_the_lock(reads: Reads, migrated_db: HubDatabase) -> None:
    session = reads.session(reads.task(reads.ago(hours=3)), reads.ago(hours=3))
    reads.operation(session, reads.ago(hours=2))
    holder = migrated_db.connect(migrated_db.writer_role)
    try:
        holder.execute("SELECT pg_advisory_xact_lock(hashtextextended('hub.operation_count_fold', 0))")
        with reads.hub.pool.connection() as connection:
            assert counts.fold(connection) == -1
        assert jobs.run_operation_counts(reads.hub.app.state.hub) == 0
        assert _rows(reads, _DELTAS) == [(1,)]
        holder.rollback()
    finally:
        holder.close()
    assert _fold(reads) == 1


def test_a_pass_folds_every_delta_row_in_bounded_steps(reads: Reads, monkeypatch: pytest.MonkeyPatch) -> None:
    session = reads.session(reads.task(reads.ago(hours=3)), reads.ago(hours=3))
    for _ in range(9):
        reads.operation(session, reads.ago(hours=2))
    monkeypatch.setattr(counts, "FOLD_ROWS", 4)
    with reads.hub.pool.connection() as connection:
        assert counts.fold(connection) == 4
    _assert_equal(reads, reads.ago(hours=5), reads.now())
    assert _fold(reads) == 5


def test_the_migration_sums_the_seven_days_of_the_days_already_counted(reads: Reads, migrated_db: HubDatabase) -> None:
    _scene(reads)
    _fold(reads)
    kept = _rows(reads, _KEPT)
    text = default_directory().joinpath("20261227042009_count_weeks.sql").read_text(encoding="utf-8")
    [fill] = [part.split(";", 1)[0] for part in text.split("\nINSERT INTO ")[1:] if part.startswith("hub.operation")]
    with migrated_db.admin() as admin:
        assert admin.execute("DELETE FROM hub.operation_count WHERE hours = 168").rowcount > 2
        admin.execute(f"INSERT INTO {fill}")
    assert _rows(reads, _KEPT) == kept


def test_the_job_is_registered() -> None:
    found = {job.name: job for job in concat_sequences(JOBS) if isinstance(job, Job)}
    assert found["analysis.operation_counts"].interval_seconds == counts.FOLD_SECONDS == 10


def test_a_type_or_a_state_pages_by_time_and_id(reads: Reads) -> None:
    """The filtered page keeps the order and the cursor of the unfiltered one: a type over its states, a state alone and
    both, operations of the same time by their ID."""
    session = reads.session(reads.task(reads.ago(hours=9)), reads.ago(hours=9))
    for index in range(12):
        state = ("succeeded", "failed", "denied")[index % 3]
        kind = "test.run" if index % 4 == 0 else "github.push"
        reads.operation(session, reads.ago(hours=1 + index // 4), op_type=kind, state=state)
    every = reads.ok("operations")["operations"]
    assert len(every) == 12
    for query in ({"type": "github.push"}, {"state": "failed"}, {"type": "github.push", "state": "failed"}):
        expected = [row for row in every if all(row[name] == value for name, value in query.items())]
        found: list[dict[str, Any]] = []
        page = reads.ok("operations", limit="2", **query)
        while True:
            found += page["operations"]
            if page["next_before"] is None:
                break
            page = reads.ok("operations", limit="2", before=page["next_before"], **query)
        assert found == expected != [], query


OPERATIONS = 20_000
PAGES = 200
"""At most this many pages of tables and indexes a read of 92 days visits; the operations themselves are on about 490
(ADR-1191)."""


def test_the_reads_of_92_days_visit_few_pages(reads: Reads, migrated_db: HubDatabase) -> None:
    """20,000 operations of 30 types: the counts of the whole period, a page of 20 operations of one type, and the pages
    of a type and of a state that occur only at the far end."""
    first, last = reads.ago(days=92), reads.now()
    session = reads.session(reads.task(first), first)
    oldest = reads.operation(session, reads.ago(days=91, hours=12), op_type="mail.find", state="denied")
    seed = {"now": last, "step": timedelta(days=91) / OPERATIONS, "rows": OPERATIONS, "session": session}
    with migrated_db.admin() as admin:
        admin.execute(_SEED, seed)
    _fold(reads)
    quiet(migrated_db, "hub.operation", "hub.operation_count", "hub.operation_count_delta")
    page = {"wg": reads.wg, "since": first, "until": last, "limit": 21, "states": sorted(OPERATION_STATES)}

    def read(connection: Any, op_type: str | None, state: str | None) -> int:
        statement = operations_statement(op_type=op_type, state=state, cursor="")
        return pages_read(connection, lambda at: at.execute(statement, {**page, "type": op_type, "state": state}))

    with reads.hub.pool.connection() as connection:
        touched = {
            "counts": pages_read(
                connection, lambda at: counts.grouped(at, reads.wg, first, last, op_type=None, state=None, limit=201)
            ),
            "type": read(connection, "kind_d.run", None),
            "type at the far end": read(connection, "mail.find", None),
            "state at the far end": read(connection, None, "denied"),
        }
    assert {label: count for label, count in touched.items() if count > PAGES} == {}, touched
    since = format_time(first)
    for query in ({"type": "mail.find"}, {"state": "denied"}):
        assert [row["operation_id"] for row in reads.ok("operations", since=since, **query)["operations"]] == [oldest]
    groups = reads.ok("operations", since=since, group_by="type")["groups"]
    assert sum(group["count"] for group in groups) == OPERATIONS + 1
