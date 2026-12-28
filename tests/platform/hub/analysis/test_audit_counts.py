"""U-HUB-analysis (kept audit counts, V54, migration `20261226113000_audit_counts`): the pages and counts of
`GET /v1/device/workgroups/{wg}/audit` read through `hub.audit_count` and never drift from `hub.audit`: before, between
and after the steps of the job `audit.counts`, for every cut of a period, with every filter, and after the one removal
of audit rows (`hub.prune_audit_reads`)."""

from __future__ import annotations

import random
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.audit import counts
from agent_hub.audit.query import COLUMNS, HIDDEN
from agent_hub.backup.restore import fill_counts
from agent_hub.crypto.encoding import format_time
from agent_hub.db.migrate import default_directory
from agent_hub.jobs import Job
from agent_hub.registry import JOBS, concat_sequences
from tests.platform.hub.analysis.support import Reads, pages_read
from tests.platform.hub.analysis.test_audit_timing import _SEED
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet

_STRANGER = "0193002d-0000-7000-8000-000000000054"
"""An organization the workgroup is not of."""
_FIRST = datetime(1, 1, 1, tzinfo=UTC)
_LAST = datetime(9999, 12, 31, 23, 59, 59, 999000, tzinfo=UTC)
"""The first and the last time a request can name."""
_ACTIONS = ("operation.failed", "operation.accepted", "hook.denied", "read.device.pull")
_CURSOR = "SELECT seq FROM hub.audit_count_cursor"
_DERIVED = (
    "SELECT a.wg_id, a.org_id, w.minutes,"
    " date_bin(make_interval(mins => w.minutes), a.at, timestamptz '1970-01-01 00:00:00+00'),"
    " a.action, a.result, count(*) FROM hub.audit a CROSS JOIN (VALUES (10), (1440), (10080)) w (minutes)"
    f" WHERE a.wg_id IS NOT NULL AND a.org_id IS NOT NULL AND {HIDDEN}"
    " GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY 1, 2, 3, 4, 5, 6"
)
_KEPT = (
    "SELECT wg_id, org_id, minutes, start, action, result, sum(rows)::bigint FROM hub.audit_count"
    " GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY 1, 2, 3, 4, 5, 6"
)
_OPEN = "SELECT * FROM hub.audit_count_open ORDER BY 1, 2, 3, 4, 5, 6"
_CLOSED = "SELECT * FROM hub.audit_count_closed ORDER BY 1, 2, 3, 4, 5, 6"
_OVER = (
    "SELECT count(*) FROM hub.audit_count_open WHERE minutes > 10 AND start + make_interval(mins => minutes)"
    " <= (SELECT at FROM hub.audit ORDER BY seq DESC LIMIT 1)"
)
"""The counts of days and seven days that are over and not moved yet."""
_PREFIXED = "SELECT wg_id, org_id, prefix, minutes, start, rows FROM hub.audit_prefix_count ORDER BY 1, 2, 3, 4, 5"
_WHERE = (
    f" FROM hub.audit WHERE org_id = %(org)s AND wg_id = %(wg)s AND {HIDDEN} AND at >= %(since)s AND at < %(until)s"
    " AND (%(action)s::text IS NULL OR action = %(action)s OR left(action, length(%(action)s) + 1) = %(action)s || '.')"
)
_RAW_COUNTS = f"SELECT action, result, count(*){_WHERE} GROUP BY 1, 2 ORDER BY 3 DESC, 1, 2"
_RAW_PAGE = f"SELECT {COLUMNS}{_WHERE} AND (%(before)s::bigint IS NULL OR seq < %(before)s) ORDER BY seq DESC LIMIT 7"
"""The reads as the route sent them before: every row of the period."""


@pytest.fixture
def reads(world: World, fleet: Fleet) -> Reads:
    return Reads.build(world, fleet)


def _rows(reads: Reads, query: str, params: Any = None) -> list[tuple[Any, ...]]:
    with reads.hub.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


def _by_prefix(reads: Reads) -> list[tuple[Any, ...]]:
    """The counts per prefix as the counts per action give them."""
    found: Counter[tuple[Any, ...]] = Counter()
    for wg, org, minutes, start, action, _, rows in _rows(reads, _KEPT):
        if minutes not in (10, 1440):
            continue
        parts = action.split(".")
        for prefix in ("", *(".".join(parts[: n + 1]) + "." for n in range(len(parts)))):
            found[(wg, org, prefix, minutes, start)] += rows
    return [(*key, rows) for key, rows in sorted(found.items())]


def _day(reads: Reads) -> datetime:
    return reads.now().astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def _scene(reads: Reads, rows: int = 160) -> list[int]:
    """Rows over 24 days in no order of time, at whole ten minutes and days as well, some of them hidden from every
    list, of another workgroup or of none, or naming the workgroup with another organization or none."""
    chosen = random.Random(54)
    made = []
    for index in range(rows):
        at = _day(reads) - timedelta(days=24) + timedelta(minutes=10 * chosen.randrange(24 * 144))
        if index % 5:
            at += timedelta(seconds=chosen.random() * 600)
        action, result = chosen.choice(_ACTIONS), chosen.choice(("ok", "failed"))
        made.append(reads.audit(action, at, result=result))
        if index % 20 == 0:
            reads.audit("task.rank", at, detail={"cause": "spread", "shifted": 3})
            reads.audit(action, at, wg=reads.other_wg)
            reads.audit("task.create", at, wg="")
            reads.audit(action, at, org=_STRANGER)
            reads.audit(action, at, org="")
    return made


def _periods(reads: Reads) -> list[tuple[datetime, datetime]]:
    chosen, day = random.Random(1), _day(reads)
    periods = [
        (day - timedelta(days=24), day),  # seven days and days
        (day - timedelta(days=8), day),
        (day - timedelta(days=3, hours=5), day - timedelta(days=1, hours=-7)),  # whole ten minutes
        (day - timedelta(days=2), day - timedelta(days=2, minutes=-10)),  # ten minutes
        (
            day - timedelta(days=2, minutes=4),
            day - timedelta(days=2, minutes=-4),
        ),  # no whole ten minutes, over midnight
        (day - timedelta(days=2, minutes=9), day - timedelta(days=2, minutes=2)),  # inside ten minutes
        (day - timedelta(days=92), day + timedelta(days=1)),
        (day - timedelta(days=60), day - timedelta(days=50)),  # nothing in it
        (_FIRST, _FIRST + timedelta(days=2)),  # inside the first seven days there are
        (_FIRST, _FIRST + timedelta(days=30)),
        (_LAST - timedelta(hours=12), _LAST - timedelta(hours=11)),  # the last day there is
        (day - timedelta(days=8), _LAST),
        (_LAST - timedelta(minutes=4), _LAST),
    ]
    for _ in range(15):
        since = day - timedelta(days=chosen.random() * 24)
        periods.append((since, since + timedelta(hours=chosen.choice((0.1, 1.1, 5, 30, 60, 150, 400)))))
    return periods


def _assert_equal(reads: Reads) -> None:
    """Counts and pages of every period and action are those of the rows themselves."""
    org, wg = reads.scene.org, reads.wg
    for since, until in _periods(reads):
        for action in (None, "operation", "operation.failed", "milestone"):
            params: dict[str, Any] = {"org": org, "wg": wg, "since": since, "until": until, "action": action}
            case = (since, until, action)
            with reads.hub.pool.connection() as connection:
                counted = counts.grouped(connection, org, wg, since, until, action=action, limit=1000)
            assert counted == _rows(reads, _RAW_COUNTS, params), case
            before = None
            for _ in range(3):
                with reads.hub.pool.connection() as connection:
                    page = counts.page(connection, org, wg, since, until, action=action, before=before, limit=7)
                assert page == _rows(reads, _RAW_PAGE, {**params, "before": before}), (*case, before)
                if len(page) < 7:
                    break
                before = page[-1][0]


def test_the_reads_equal_the_audit_before_between_and_after_the_steps(reads: Reads) -> None:
    _scene(reads)
    assert _rows(reads, _CURSOR) == [(0,)]
    _assert_equal(reads)  # nothing counted yet
    with reads.hub.pool.connection() as connection:
        assert counts.fold(connection, 90) == 90
    _assert_equal(reads)  # a part counted
    assert counts.run_fold(reads.hub.app.state.hub) > 0
    assert _rows(reads, _KEPT) == _rows(reads, _DERIVED) != []
    assert _rows(reads, _PREFIXED) == _by_prefix(reads)
    assert _rows(reads, _CURSOR) == _rows(reads, "SELECT max(seq) FROM hub.audit")
    _assert_equal(reads)
    assert counts.run_fold(reads.hub.app.state.hub) == 0
    reads.audit("operation.failed", _day(reads) - timedelta(days=3))  # a row of an older time than the last one
    _assert_equal(reads)
    assert counts.run_fold(reads.hub.app.state.hub) == 1
    assert _rows(reads, _KEPT) == _rows(reads, _DERIVED)
    _assert_equal(reads)


def test_the_days_that_are_over_move_and_every_number_stays(reads: Reads) -> None:
    """At every step of the move, for a row that comes later for a moved day, and for days no row has passed yet."""
    _scene(reads)
    last = _day(reads) + timedelta(hours=1)
    reads.audit("hook.denied", last)
    with reads.hub.pool.connection() as connection:
        assert counts.fold(connection, 1_000) > 0
    assert _rows(reads, _CLOSED) == []
    truth = _rows(reads, _DERIVED)
    moved = 0
    while _rows(reads, _OVER) != [(0,)]:
        with reads.hub.pool.connection() as connection:
            assert counts.close(connection) == 1
        moved += 1
        assert _rows(reads, _KEPT) == truth
        if moved in (1, 20):
            _assert_equal(reads)
    with reads.hub.pool.connection() as connection:
        assert counts.close(connection) == 0
    assert moved > 24
    _assert_equal(reads)
    # the day of the last row and its seven days are not over
    left = {(row[2], row[3]) for row in _rows(reads, _OPEN) if row[2] > 10}
    assert {minutes for minutes, _start in left} == {1440, 10080}
    assert min(start + timedelta(minutes=minutes) for minutes, start in left) > last
    reads.audit("operation.failed", _day(reads) - timedelta(days=3))
    reads.audit("hook.denied", last)  # the row that lies behind these days again
    with reads.hub.pool.connection() as connection:
        assert counts.fold(connection) == 2
    assert _rows(reads, _OVER) != [(0,)]
    for _ in range(2):  # once in both tables, once moved
        assert _rows(reads, _KEPT) == _rows(reads, _DERIVED)
        _assert_equal(reads)
        counts.run_fold(reads.hub.app.state.hub)
    assert _rows(reads, _OVER) == [(0,)]


@pytest.mark.parametrize("folded", [False, True])
def test_the_reads_of_a_task_and_a_session_equal_the_audit(reads: Reads, folded: bool) -> None:
    """The counts and pages of a task, a session or both, which come from the indexes of these scopes, are those of the
    rows themselves; the hidden rows of a move stay out, its other rows stay in."""
    chosen, day = random.Random(7), _day(reads)
    tasks = [reads.task(day - timedelta(days=9)) for _ in range(2)]
    sessions = [reads.session(tasks[0], day - timedelta(days=9)) for _ in range(2)]
    for index in range(120):
        at = day - timedelta(days=8) + timedelta(minutes=chosen.random() * 8 * 1440)
        scope: dict[str, Any] = {"task": chosen.choice((*tasks, None)), "session": chosen.choice((*sessions, None))}
        reads.audit(chosen.choice(_ACTIONS), at, result=chosen.choice(("ok", "failed")), **scope)
        if index % 10 == 0:
            reads.audit("task.rank", at, detail={"cause": "spread", "shifted": 3}, **scope)
            reads.audit("task.rank", at, **scope)
            reads.audit("hook.denied", at, wg=reads.other_wg, **scope)
    if folded:
        counts.run_fold(reads.hub.app.state.hub)
    org, wg = reads.scene.org, reads.wg
    only = "(%(task)s::uuid IS NULL OR task_id = %(task)s) AND (%(session)s::uuid IS NULL OR session_id = %(session)s)"
    seen = set()
    for task, session in ((tasks[0], None), (tasks[1], None), (None, sessions[0]), (tasks[0], sessions[1])):
        for action in (None, "operation", "operation.failed", "task.rank", "milestone"):
            for since, until in ((day - timedelta(days=9), day), (day - timedelta(days=5, hours=3), day)):
                params = {"org": org, "wg": wg, "since": since, "until": until, "action": action}
                params |= {"task": task, "session": session, "before": None}
                period, scope = (org, wg, since, until), {"task": task, "session": session}
                with reads.hub.pool.connection() as connection:
                    counted = counts.scoped(connection, *period, action=action, limit=1000, **scope)
                    page = counts.page(connection, *period, action=action, limit=7, **scope)
                case = (task, session, action, since)
                assert counted == _rows(reads, _RAW_COUNTS.replace(" GROUP BY", f" AND {only} GROUP BY"), params), case
                assert page == _rows(reads, _RAW_PAGE.replace(" ORDER BY", f" AND {only} ORDER BY"), params), case
                seen |= {row[0] for row in counted}
    assert seen == {*_ACTIONS, "task.rank"}


def test_the_counts_of_a_task_never_keep_a_plan(reads: Reads) -> None:
    """The plan kept for all values may read every row of the organization (`counts.scoped`), so none is prepared,
    however often a connection asks."""
    task = reads.task(reads.ago(hours=3))
    reads.audit("hook.denied", reads.ago(hours=2), task=task)
    period = (reads.scene.org, reads.wg, reads.ago(hours=4), reads.now())
    with reads.hub.pool.connection() as connection:
        for _ in range(12):
            assert counts.scoped(connection, *period, action=None, task=task, session=None, limit=10) == [
                ("hook.denied", "ok", 1)
            ]
        kept = connection.execute(
            "SELECT count(*) FROM pg_catalog.pg_prepared_statements"
            " WHERE statement LIKE 'SELECT action, result, sum(rows)%'",
            prepare=False,
        ).fetchone()
    assert kept == (0,)


def test_a_fold_between_the_two_statements_of_a_page_loses_no_row(
    reads: Reads, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page takes the cursor from its first statement: rows a fold takes before the second one stay in the page."""
    counts.run_fold(reads.hub.app.state.hub)
    made = [reads.audit("hook.denied", reads.ago(hours=1)) for _ in range(3)]
    with reads.hub.pool.connection() as connection:
        sent = connection.execute

        def execute(query: Any, params: Any = None, **options: Any) -> Any:
            answer = sent(query, params, **options)
            if "hub.audit_count_cursor AS folded" in str(query):
                counts.run_fold(reads.hub.app.state.hub)
            return answer

        monkeypatch.setattr(connection, "execute", execute)
        page = counts.page(
            connection, reads.scene.org, reads.wg, reads.ago(hours=2), reads.now(), action="hook", limit=10
        )
    assert [row[0] for row in page] == made[::-1]


def test_the_removal_of_audit_rows_leaves_the_counts_equal(reads: Reads, migrated_db: HubDatabase) -> None:
    """`hub.prune_audit_reads` takes counted rows out of the counts and rows behind the cursor only out of the audit."""
    made = _scene(reads)
    with reads.hub.pool.connection() as connection:
        counts.fold(connection, 100)
        while counts.close(connection) == 1:
            pass
    assert _rows(reads, _CLOSED) != []
    legacy = _rows(reads, "SELECT seq FROM hub.audit WHERE action = 'read.device.pull' AND seq = ANY(%s)", (made,))
    (cursor,) = _rows(reads, _CURSOR)[0]
    assert min(legacy)[0] <= cursor < max(legacy)[0]
    owner = migrated_db.connect(migrated_db.owner_role)
    try:
        gone = owner.execute("SELECT hub.prune_audit_reads(%s::bigint[])", ([row[0] for row in legacy],)).fetchone()
        owner.commit()
    finally:
        owner.close()
    assert gone == (len(legacy),)
    _assert_equal(reads)
    counts.run_fold(reads.hub.app.state.hub)
    assert _rows(reads, _KEPT) == _rows(reads, _DERIVED)
    assert _rows(reads, _PREFIXED) == _by_prefix(reads)
    _assert_equal(reads)


def test_the_migration_counts_the_rows_already_stored(reads: Reads, migrated_db: HubDatabase) -> None:
    """The back-fill of the three migrations over an audit with rows gives the counts and the cursor of the folds."""
    _scene(reads)
    counts.run_fold(reads.hub.app.state.hub)
    prefixes = "SELECT * FROM hub.audit_prefix_count ORDER BY 1, 2, 3, 4, 5"
    kept, prefixed, cursor = _rows(reads, _OPEN), _rows(reads, prefixes), _rows(reads, _CURSOR)
    closed = _rows(reads, _CLOSED)
    fills = []
    for name in ("20261226113000_audit_counts", "20261227042009_count_weeks"):
        text = default_directory().joinpath(f"{name}.sql").read_text(encoding="utf-8")
        fills += [part.split(";", 1)[0] for part in text.split("\nINSERT INTO ")[1:] if part.startswith("hub.audit")]
    assert len(fills) == 4
    text = default_directory().joinpath("20261227073011_audit_count_closed.sql").read_text(encoding="utf-8")
    move = "SELECT hub.audit_count_close(true)"
    assert f"\n{move};\n" in text
    with migrated_db.admin() as admin:
        admin.execute(
            "TRUNCATE hub.audit_count_open, hub.audit_count_closed, hub.audit_prefix_count, hub.audit_count_cursor"
        )
        for fill in fills:  # they ran while the open table had the view's name
            admin.execute(f"INSERT INTO {fill}".replace("INTO hub.audit_count (", "INTO hub.audit_count_open ("))
        admin.execute(move)
    assert _rows(reads, _CURSOR) == cursor
    assert _rows(reads, _OPEN) == kept != []
    assert _rows(reads, _CLOSED) == closed != []
    assert _rows(reads, prefixes) == prefixed != []


def test_a_restore_moves_the_days_that_are_over(reads: Reads, migrated_db: HubDatabase) -> None:
    """The restore's step `counts` over an audit of 24 days counts every row and moves every day and seven days that are
    over, so the job finds nothing left."""
    _scene(reads)
    reads.audit("hook.denied", _day(reads) + timedelta(hours=1))
    owner = migrated_db.connect(migrated_db.owner_role)
    try:
        fill_counts(owner)
        owner.commit()
    finally:
        owner.close()
    assert _rows(reads, _OVER) == [(0,)]
    assert {row[2] for row in _rows(reads, _CLOSED)} == {1440, 10080}
    assert _rows(reads, _KEPT) == _rows(reads, _DERIVED)
    assert _rows(reads, _PREFIXED) == _by_prefix(reads)
    _assert_equal(reads)
    closed = _rows(reads, _CLOSED)
    assert counts.run_fold(reads.hub.app.state.hub) == 0
    assert _rows(reads, _CLOSED) == closed


def test_a_step_commits_without_waiting_for_the_disk_and_only_itself(reads: Reads) -> None:
    """The step's transaction has `synchronous_commit` off; the connection has it on again after the step."""
    reads.audit("hook.denied", reads.ago(hours=2))
    with reads.hub.pool.connection() as connection:
        with connection.transaction():
            assert counts.fold(connection) > 0
            assert connection.execute("SHOW synchronous_commit").fetchone() == ("off",)
        assert connection.execute("SHOW synchronous_commit").fetchone() == ("on",)


def test_a_fold_gives_way_to_a_fold_that_holds_the_lock(reads: Reads, migrated_db: HubDatabase) -> None:
    reads.audit("hook.denied", reads.ago(hours=2))
    holder = migrated_db.connect(migrated_db.writer_role)
    try:
        holder.execute("SELECT pg_advisory_xact_lock(hashtextextended('hub.audit_count_fold', 0))")
        with reads.hub.pool.connection() as connection:
            assert counts.fold(connection) == -1
            assert counts.close(connection) == -1
        assert counts.run_fold(reads.hub.app.state.hub) == 0
        assert _rows(reads, _CURSOR) == [(0,)]
        holder.rollback()
    finally:
        holder.close()
    assert counts.run_fold(reads.hub.app.state.hub) > 0


def test_a_pass_takes_every_row_in_bounded_steps(reads: Reads, monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(9):
        reads.audit("hook.denied", reads.ago(hours=2))
    monkeypatch.setattr(counts, "FOLD_ROWS", 4)
    monkeypatch.setattr(counts.fold, "__defaults__", (4,))
    monkeypatch.setattr(counts, "close", lambda _connection: 0)
    rows = _rows(reads, "SELECT count(*) FROM hub.audit")[0][0]
    pauses: list[float] = []
    assert counts.run_fold(reads.hub.app.state.hub, sleep=pauses.append) == rows > 8
    assert len(pauses) == rows // 4  # one after every full step, as long as the step took
    assert min(pauses) > 0
    assert _rows(reads, _KEPT) == _rows(reads, _DERIVED)


def test_the_job_is_registered() -> None:
    found = {job.name: job for job in concat_sequences(JOBS) if isinstance(job, Job)}
    assert found["audit.counts"].interval_seconds == counts.FOLD_SECONDS == 10


ROWS = 20_000
OF_TASK = 50
"""Every `OF_TASK`th row is of the one task and session."""
PAGES = 200
"""At most this many pages of tables and indexes a read of 92 days visits: the counts visit about 120. Those of single
days alone are on about 280 pages, and the rows themselves on about 610 (ADR-1191)."""


def test_the_reads_of_92_days_visit_the_counts_and_not_the_rows(reads: Reads, migrated_db: HubDatabase) -> None:
    """20,000 rows of over 400 actions: the counts of the whole period, and the pages of an action that occurs only at
    the far end or not at all. The counts of a group, of a task and of a session name each of their rows once."""
    oldest = reads.audit("hook.denied", reads.ago(days=91, hours=12))
    task = reads.task(reads.ago(days=92))
    seed = {"now": reads.now(), "rows": ROWS, "step": timedelta(days=91) / ROWS, "of_task": OF_TASK, "task": task}
    session = reads.session(task, reads.ago(days=92))
    with migrated_db.admin() as admin:
        admin.execute(_SEED, {**seed, "session": session, "org": reads.scene.org, "wg": reads.wg})
    assert counts.run_fold(reads.hub.app.state.hub, sleep=lambda _seconds: None) > ROWS
    quiet(migrated_db, "hub.audit", "hub.audit_count_open", "hub.audit_count_closed", "hub.audit_prefix_count")
    [(actions,)] = _rows(reads, "SELECT count(DISTINCT action) FROM hub.audit_count")
    assert actions > 400
    period = (reads.scene.org, reads.wg, reads.ago(days=92), reads.now())
    with reads.hub.pool.connection() as connection:
        touched = {
            "counts": pages_read(connection, lambda at: counts.grouped(at, *period, action=None, limit=201)),
            "far end": pages_read(connection, lambda at: counts.page(at, *period, action="hook.denied", limit=51)),
            "absent": pages_read(connection, lambda at: counts.page(at, *period, action="milestone.create", limit=51)),
        }
    assert {label: count for label, count in touched.items() if count > PAGES} == {}, touched
    since = format_time(reads.ago(days=92))
    far = reads.ok("audit", since=since, action="hook.denied")
    assert [row["seq"] for row in far["rows"]] == [oldest]
    of_task = ROWS // OF_TASK
    asked = (
        ({"action": "area_d"}, len(range(3, ROWS + 1, 12))),
        ({"task": task}, of_task),
        ({"session": session}, of_task),
    )
    for query, expected in asked:
        groups = reads.ok("audit", since=since, group_by="action", **query)["groups"]
        assert sum(group["count"] for group in groups) == expected, query
