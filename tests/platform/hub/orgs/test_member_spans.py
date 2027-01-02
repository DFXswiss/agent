"""U-HUB-log (membership spans): `hub.org_member_span` keeps every membership of a member - a rejoin opens a new span
and leaves the earlier one with its end, while `org_member` keeps only the newest - written by the projection of each
append and equal after `agent-hub rebuild-projections`; and the one-time fill `orgs.fill_member_spans`, which writes
the earlier memberships the migration could not copy, per org under its row lock, restartable and only once, writes
nothing where there is nothing to fill, and waits for the disk in no statement (02-data-model.md section 2.2,
08-monitoring.md section 6.3); and that the helpers with which these tests store their data wait for it in none either
(F-PR2306)."""

from __future__ import annotations

import asyncio
import dataclasses
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.config import HubConfig
from agent_hub.db import migrate
from agent_hub.db.pool import open_pool
from agent_hub.http import timing
from agent_hub.jobs.runner import JobRunner
from agent_hub.orgs import jobs
from agent_hub.orgs.projections import fill_spans, rebuild_orgs
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.commit_waits import watched_pool
from tests.platform.hub.conftest import HubDatabase, KeyRing, template_copy
from tests.platform.hub.events.support import Scene
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import Actor, OrgDraft, PlatformLog, World, insert_platform_entries, new_id
from tests.platform.hub.seeding import storing

Pool = ConnectionPool[psycopg.Connection[Any]]
SPANS = "SELECT org_id, principal_id, kind, joined_seq, removed_seq FROM hub.org_member_span ORDER BY 1, 2, 4"
CURSOR = "SELECT after_org::text, done FROM hub.org_member_span_fill"
START = "INSERT INTO hub.org_member_span_fill (id, after_org) VALUES (1, %s)"
"""A cursor row that stands after the given org (the fill went that far)."""


def leave_and_rejoin(world: World, draft: OrgDraft, member: Actor) -> None:
    """The member (a plain member of the default workgroup) is removed by the founder, with the rotations of the org
    and its default workgroup, and joins again."""
    admin = draft.founder
    draft.add("remove", admin, subject=member.id)
    wraps = []
    for scope, scope_id in (("org", draft.id), ("wg", draft.default_wg)):
        rows = world.rows("SELECT max(epoch) FROM hub.scope_epoch WHERE scope = %s AND scope_id = %s", scope, scope_id)
        epoch = int(rows[0][0]) + 1
        draft.add("rotate", admin, scope=scope, scope_id=scope_id, epoch=epoch)
        wraps += draft.wraps(admin, scope, scope_id, epoch, [admin])
    response = draft.post(admin, wraps)
    assert response.status_code == 200, response.text
    world.join(draft, member)


def as_migrated(world: World) -> None:
    """The state right after migration `20261215074814_org_member_span`: only the newest membership of every member,
    and the fill not yet run."""
    with storing(world.hub.pool) as connection:
        connection.execute("DELETE FROM hub.org_member_span")
        connection.execute(
            "INSERT INTO hub.org_member_span (org_id, principal_id, kind, joined_seq, removed_seq)"
            " SELECT org_id, principal_id, kind, joined_seq, removed_seq FROM hub.org_member"
        )
        # no cursor row yet: the job's first pass writes it
        connection.execute("DELETE FROM hub.org_member_span_fill")


def rebuilt(world: World) -> list[tuple[Any, ...]]:
    """The spans `agent-hub rebuild-projections` writes (rolled back)."""
    with world.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        rebuild_orgs(connection, world.hub.config)
        return connection.execute(SPANS).fetchall()


def context(world: World) -> SimpleNamespace:
    return SimpleNamespace(pool=world.hub.pool, config=world.hub.config)


def test_a_member_that_left_and_joined_again_keeps_both_spans_and_a_rebuild_writes_the_same(world: World) -> None:
    draft = world.public_org()
    admin = draft.founder
    member = world.user()
    world.join(draft, member)
    (first,) = world.rows("SELECT joined_seq FROM hub.org_member WHERE principal_id = %s", member.id)
    leave_and_rejoin(world, draft, member)
    (second,) = world.rows("SELECT joined_seq FROM hub.org_member WHERE principal_id = %s", member.id)
    spans = world.rows(
        "SELECT kind, joined_seq, removed_seq FROM hub.org_member_span WHERE principal_id = %s ORDER BY joined_seq",
        member.id,
    )
    # the earlier membership keeps its end; the newest one runs and is the `org_member` row
    assert [span[:2] for span in spans] == [("user", first[0]), ("user", second[0])]
    assert first[0] < spans[0][2] < second[0]
    assert spans[1][2] is None
    # the founder's one membership
    assert world.rows("SELECT joined_seq, removed_seq FROM hub.org_member_span WHERE principal_id = %s", admin.id) == [
        (0, None)
    ]
    incremental = world.rows(SPANS)
    assert rebuilt(world) == incremental
    with storing(world.hub.pool) as connection:
        assert rebuild_orgs(connection, world.hub.config) == 1
    assert world.rows(SPANS) == incremental


def test_the_fill_writes_the_earlier_memberships_once_and_leaves_other_orgs_as_they_are(world: World) -> None:
    """After the migration only the newest membership is there; the fill writes the earlier ones of every org, so the
    table equals the rebuild; an org without a rejoin keeps its rows, and a done fill reads its cursor only."""
    quiet = world.public_org()
    world.join(quiet, world.user())
    draft = world.public_org()
    member = world.user()
    world.join(draft, member)
    leave_and_rejoin(world, draft, member)
    expected = world.rows(SPANS)
    as_migrated(world)
    quiet_rows = world.rows("SELECT * FROM hub.org_member_span WHERE org_id = %s ORDER BY 2, 3", quiet.id)
    assert len(world.rows("SELECT * FROM hub.org_member_span WHERE principal_id = %s", member.id)) == 1
    assert jobs.fill_member_spans(context(world)) == 2
    assert world.rows(SPANS) == expected == rebuilt(world)
    assert world.rows("SELECT * FROM hub.org_member_span WHERE org_id = %s ORDER BY 2, 3", quiet.id) == quiet_rows
    assert world.rows(CURSOR) == [(max(quiet.id, draft.id), True)]
    # done: a further pass (the hourly one, or the next start) changes nothing
    assert jobs.fill_member_spans(context(world)) == 0
    assert world.rows(SPANS) == expected


def test_a_stopped_fill_restarts_after_the_last_org_done(world: World) -> None:
    orgs = []
    for _ in range(2):
        draft = world.public_org()
        member = world.user()
        world.join(draft, member)
        leave_and_rejoin(world, draft, member)
        orgs.append(draft)
    expected = world.rows(SPANS)
    as_migrated(world)
    first, second = sorted(draft.id for draft in orgs)
    # one org done, then the process stopped: its transaction committed the cursor with its rows
    with storing(world.hub.pool) as connection:
        connection.execute(START, (None,))
        assert jobs.fill_next(connection, world.hub.config.platform_root_key)
    assert world.rows(CURSOR) == [(first, False)]
    # a step that did not commit leaves the cursor and the rows as they were
    before = world.rows(SPANS)
    with world.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        assert jobs.fill_next(connection, world.hub.config.platform_root_key)
    assert world.rows(CURSOR) == [(first, False)]
    assert world.rows(SPANS) == before
    assert jobs.fill_member_spans(context(world)) == 1
    assert world.rows(CURSOR) == [(second, True)]
    assert world.rows(SPANS) == expected


def test_a_join_during_the_fill_of_its_org_waits_for_it_and_is_kept(world: World) -> None:
    """The fill holds the org row's lock, which every append takes first: a join waits until the fill committed, then
    projects on top of it, so nothing is lost and the result equals the rebuild."""
    draft = world.public_org()
    member = world.user()
    world.join(draft, member)
    leave_and_rejoin(world, draft, member)
    as_migrated(world)
    found = world.rows("SELECT id::text FROM hub.org WHERE id < %s ORDER BY id DESC LIMIT 1", draft.id)
    earlier = found[0][0] if found else None
    with storing(world.hub.pool) as connection:
        connection.execute(START, (earlier,))
        assert jobs.fill_next(connection, world.hub.config.platform_root_key)
        newcomer = world.user()
        joining = threading.Thread(target=world.join, args=(draft, newcomer))
        joining.start()
        # the join waits for the fill's lock of the org row (`lock_waits`, not a fixed sleep)
        until_waiting(world.hub.pool, what="the join")
        assert joining.is_alive()
    joining.join(30)
    assert not joining.is_alive()
    assert world.rows("SELECT count(*) FROM hub.org_member_span WHERE principal_id = %s", newcomer.id) == [(1,)]
    assert world.rows(SPANS) == rebuilt(world)


def test_without_a_cursor_row_the_first_pass_writes_it_and_an_unknown_org_is_skipped(world: World) -> None:
    draft = world.public_org()
    rows = world.rows(SPANS)
    key = world.hub.config.platform_root_key
    with storing(world.hub.pool) as connection:
        # an org that is not there is left alone: no row written, nothing raised
        fill_spans(connection, UUID(new_id()), key)
        assert connection.execute(SPANS).fetchall() == rows
        connection.execute("DELETE FROM hub.org_member_span_fill")
        # a step without the row does nothing
        assert jobs.fill_next(connection, key) is None
        assert jobs.retry_next(connection, key, set()) is None
    # the pass writes the row and sweeps every org (here the one org, which stays as it is)
    assert jobs.fill_member_spans(context(world)) == 1
    assert world.rows(CURSOR) == [(draft.id, True)]
    assert world.rows(SPANS) == rows
    assert world.rows("SELECT count(*) FROM hub.org_member_span WHERE org_id = %s", draft.id) == [(1,)]


def orgs_with_a_rejoin(world: World, count: int) -> list[OrgDraft]:
    """`count` orgs, each with a member that left and joined again, sorted by ID."""
    found = []
    for _ in range(count):
        draft = world.public_org()
        member = world.user()
        world.join(draft, member)
        leave_and_rejoin(world, draft, member)
        found.append(draft)
    return sorted(found, key=lambda draft: draft.id)


def spans_of(world: World, org: str) -> list[tuple[Any, ...]]:
    return world.rows(
        "SELECT principal_id, joined_seq, removed_seq FROM hub.org_member_span WHERE org_id = %s ORDER BY 1, 2", org
    )


def test_a_damaged_log_between_two_good_ones_is_recorded_and_filled_once_it_verifies(world: World) -> None:
    """The start goes on past an org whose stored log does not verify: the good orgs are filled, the damaged one keeps
    its newest memberships and is recorded; every later pass retries it once, fills it after its log was repaired and
    then forgets it; a finished fill reads its one row only."""
    first, damaged, last = orgs_with_a_rejoin(world, 3)
    expected = {draft.id: spans_of(world, draft.id) for draft in (first, damaged, last)}
    as_migrated(world)
    newest = spans_of(world, damaged.id)
    (head,) = world.rows("SELECT log_head_hash FROM hub.org WHERE id = %s", damaged.id)
    set_head(world, damaged, "0" * len(head[0]))
    # the start: the job at start runs as the app runs it, and succeeds
    runner = JobRunner(jobs.JOBS, context(world))
    asyncio.run(runner.prepare())
    assert spans_of(world, first.id) == expected[first.id]
    assert spans_of(world, last.id) == expected[last.id]
    assert spans_of(world, damaged.id) == newest
    assert world.rows("SELECT done, pending::text[] FROM hub.org_member_span_fill") == [(True, [damaged.id])]
    # further passes while the log stays damaged change nothing
    for _ in range(2):
        assert jobs.fill_member_spans(context(world)) == 0
        assert world.rows("SELECT pending::text[] FROM hub.org_member_span_fill") == [([damaged.id],)]
    # the log verifies again: the next pass fills the org and forgets it, the one after reads the cursor only
    set_head(world, damaged, head[0])
    assert jobs.fill_member_spans(context(world)) == 1
    assert spans_of(world, damaged.id) == expected[damaged.id]
    assert world.rows("SELECT done, pending::text[] FROM hub.org_member_span_fill") == [(True, [])]
    assert jobs.fill_member_spans(context(world)) == 0
    assert world.rows(SPANS) == rebuilt(world)


def test_a_stop_after_a_recorded_org_restarts_after_it(world: World) -> None:
    damaged, last = orgs_with_a_rejoin(world, 2)
    expected = spans_of(world, last.id)
    as_migrated(world)
    set_head(world, damaged, "0" * 64)
    found = world.rows("SELECT id::text FROM hub.org WHERE id < %s ORDER BY id DESC LIMIT 1", damaged.id)
    with storing(world.hub.pool) as connection:
        connection.execute(START, (found[0][0] if found else None,))
        # the damaged org is recorded and passed; the process stops right after
        assert jobs.fill_next(connection, world.hub.config.platform_root_key) == (UUID(damaged.id), False)
    assert world.rows(CURSOR) == [(damaged.id, False)]
    # the next start goes on after it, then retries it once (still damaged)
    assert jobs.fill_member_spans(context(world)) == 1
    assert spans_of(world, last.id) == expected
    assert world.rows("SELECT done, pending::text[] FROM hub.org_member_span_fill") == [(True, [damaged.id])]


SEED = "20261227003000_org_member_span_fill_seed"
MEMBERS = 4
"""The memberships of the larger org of the filled hub."""
FLUSH = {"commit_delay": 100_000, "commit_siblings": 0}
"""PostgreSQL's own settings that make a flush of the write-ahead log slow without a slow disk: a commit that waits for
it first sleeps `commit_delay` microseconds (the most the server takes), however few transactions are open. It sleeps
with the server's lock of the log's write in hand, so every waiting commit of any other session stands behind it: a
test that uses them stalls the tests beside it (F-PR2306). No test of this file uses them any more: `commit_waits` tells
the wait without one."""
FLUSH_SECONDS = FLUSH["commit_delay"] / 1_000_000
"""How long such a commit waits at least. No maximum of a statement (`agent_hub.http.maximum`): the server takes no
longer delay, so the wait is told by its own length."""


def writer_here(database: HubDatabase) -> sql.Composed:
    """The start of a statement that changes the settings of the writer role in this database alone: the tests of a
    process share the role, and what is set for one database ends with it."""
    return sql.SQL("ALTER ROLE {} IN DATABASE {} ").format(
        sql.Identifier(database.writer_role), sql.Identifier(database.name)
    )


def reset_writer(admin: psycopg.Connection[Any], database: HubDatabase) -> None:
    """Take the settings of the writer role back over `admin`, which gave them, or over a fresh session when that one
    is lost."""
    reset = writer_here(database) + sql.SQL("RESET ALL")
    try:
        admin.execute(reset)
    except psycopg.Error:
        with database.admin() as fresh:
            fresh.execute(reset)


def slow_pool(admin: psycopg.Connection[Any], database: HubDatabase) -> Pool:
    """A pool of one connection of the hub's writer with the settings of `FLUSH`. The role has them only in this
    database and only while this connection is opened, also when that fails. A pool whose role could not be reset is
    closed."""
    try:
        for name, value in FLUSH.items():
            admin.execute(
                writer_here(database) + sql.SQL("SET {} = {}").format(sql.Identifier(name), sql.Literal(value))
            )
        pool = open_pool(parse_connection_string(database.writer_url), min_size=1, max_size=1)
    except BaseException:
        reset_writer(admin, database)
        raise
    try:
        reset_writer(admin, database)
    except BaseException:
        pool.close()
        raise
    return pool


@contextmanager
def slow_flush(database: HubDatabase) -> Iterator[Pool]:
    """A pool of one connection of the hub's writer whose waiting commits take over `FLUSH_SECONDS`; no other
    connection gets the settings (`slow_pool`)."""
    with database.admin() as admin:
        assert admin.execute("SHOW fsync").fetchone() == ("on",), "without fsync no commit waits for the disk"
        pool = slow_pool(admin, database)
        try:
            yield pool
        finally:
            pool.close()


def no_session(*_args: object, **_options: object) -> psycopg.Connection[Any]:
    """`HubDatabase.admin` while the server takes no further login."""
    raise psycopg.OperationalError("no session")


@pytest.mark.parametrize("fresh", [True, False], ids=["fresh logins work", "fresh logins fail"])
@pytest.mark.parametrize(
    ("fails", "error"), [("a setting", psycopg.errors.UndefinedObject), ("the pool", RuntimeError), ("nothing", None)]
)
def test_a_slow_pool_leaves_the_shared_role_without_its_settings(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, fails: str, error: type[Exception] | None, fresh: bool
) -> None:
    """Also when a setting after the first ones or the pool itself fails, and when only the session that gave the
    settings still works."""

    def no_pool(*_args: object, **_options: object) -> Pool:
        raise RuntimeError("no pool")

    with migrated_db.admin() as admin, monkeypatch.context() as patched:
        if fails == "a setting":
            patched.setitem(FLUSH, "no_such_setting", 1)
        elif fails == "the pool":
            patched.setitem(globals(), "open_pool", no_pool)
        if not fresh:
            patched.setattr(type(migrated_db), "admin", no_session)
        if error is None:
            with closing(slow_pool(admin, migrated_db)) as pool, pool.connection() as connection:
                assert flush_settings(connection) == {name: str(value) for name, value in FLUSH.items()}
        else:
            with pytest.raises(error):
                slow_pool(admin, migrated_db)
    assert writer_settings(migrated_db) == []


def writer_settings(database: HubDatabase) -> list[tuple[Any, ...]]:
    """What the writer role is set to on the server, read over a fresh session."""
    kept = "SELECT setconfig FROM pg_catalog.pg_db_role_setting WHERE setrole = %s::regrole"
    with database.admin() as admin:
        return admin.execute(kept, (database.writer_role,)).fetchall()


def flush_settings(connection: psycopg.Connection[Any]) -> dict[str, str]:
    """The settings of `FLUSH` as this connection has them."""
    found = connection.execute(
        "SELECT name, setting FROM pg_catalog.pg_settings WHERE name = ANY(%s)", (list(FLUSH),)
    ).fetchall()
    return dict(found)


@pytest.mark.parametrize("reset", ["over a fresh session", "fails"])
def test_a_slow_pool_whose_admin_session_is_lost(monkeypatch: pytest.MonkeyPatch, reset: str) -> None:
    """The admin session breaks once the pool is open: the role is reset over a fresh one and the pool is handed over;
    when no session can reset it, the pool is closed and the settings reach no other database: a second copy, whose
    writer is the same role, keeps what it had."""
    opened: list[Pool] = []
    real = open_pool

    with (
        template_copy() as database,
        template_copy() as other,
        database.admin() as admin,
        monkeypatch.context() as patched,
    ):
        assert other.writer_role == database.writer_role
        with other.connect(other.writer_role) as connection:
            baseline = flush_settings(connection)

        def open_and_lose(*args: Any, **options: Any) -> Pool:
            opened.append(real(*args, **options))
            admin.close()
            if reset == "fails":
                patched.setattr(type(database), "admin", no_session)
            return opened[-1]

        patched.setitem(globals(), "open_pool", open_and_lose)
        try:
            if reset == "fails":
                with pytest.raises(psycopg.OperationalError):
                    slow_pool(admin, database)
                assert [pool.closed for pool in opened] == [True]
                with database.connect(database.writer_role) as connection:  # not reset: they still hold here
                    assert flush_settings(connection) == {name: str(value) for name, value in FLUSH.items()}
            else:
                assert slow_pool(admin, database) is opened[0]
                assert not opened[0].closed
                assert writer_settings(database) == []
            with other.connect(other.writer_role) as connection:
                assert flush_settings(connection) == baseline
        finally:
            patched.undo()
            for pool in opened:
                pool.close()
            reset_writer(admin, database)


def waiting_commit(database: HubDatabase) -> float:
    """The seconds of a commit that waits for the slow flush, on a connection the hub does not time."""
    with database.admin(autocommit=False) as admin:
        for name, value in FLUSH.items():
            admin.execute(sql.SQL("SET {} = {}").format(sql.Identifier(name), sql.Literal(value)))
        admin.execute("SELECT pg_catalog.pg_logical_emit_message(true, 'test', 'a record to flush')")
        begun = time.perf_counter()
        admin.commit()
        return time.perf_counter() - begun


def commits_of_a_pass(database: HubDatabase, config: HubConfig, owner: str, filled: int = 0) -> int:
    """How many commits one pass makes that fills `filled` orgs, none of which waits for the disk (`commit_waits`)."""
    with watched_pool(database) as (pool, commits), timing.attributed(owner):
        assert jobs.fill_member_spans(SimpleNamespace(pool=pool, config=config)) == filled
    return commits.none_waited(owner)


def only_reads_the_cursor(database: HubDatabase, config: HubConfig, owner: str) -> None:
    """One pass with one transaction that reads the cursor, without a write and without a wait for the disk."""
    assert commits_of_a_pass(database, config, owner) == 1
    texts = [item.shape.text for item in timing.TIMINGS.snapshot().statements if item.owner == f"job {owner}"]
    assert not [text for text in texts if text.startswith(("INSERT", "UPDATE", "DELETE"))]


def no_statement_waited_for_the_flush(figures: list[timing.StatementFigures]) -> None:
    largest = max(figures, key=lambda item: item.largest)
    assert largest.largest <= FLUSH_SECONDS, largest


def test_the_first_start_of_a_hub_without_an_org_waits_for_no_disk(
    migrated_db: HubDatabase, hub_config: HubConfig
) -> None:
    """F-PR2306: the job wrote its cursor on every new hub, in commits that waited for the disk, although there was
    nothing to fill. The migration wrote the finished cursor, so the first pass reads it and writes nothing."""
    only_reads_the_cursor(migrated_db, hub_config, "fill of a new hub")
    with migrated_db.admin() as admin:
        assert admin.execute(CURSOR).fetchall() == [(None, True)]


def test_a_pass_of_a_filled_hub_waits_for_no_disk(world: World, migrated_db: HubDatabase) -> None:
    """The state of production: its orgs are filled, so the pass at the start and each hourly one write nothing."""
    first, _second = orgs_with_a_rejoin(world, 2)
    for _ in range(MEMBERS - 3):  # the founder and the two memberships of the member that joined again
        world.join(first, world.user())
    assert len(spans_of(world, first.id)) == MEMBERS
    as_migrated(world)
    assert jobs.fill_member_spans(context(world)) == 2
    filled = world.rows(SPANS)
    only_reads_the_cursor(migrated_db, world.hub.config, "fill of a filled hub")
    assert world.rows(SPANS) == filled == rebuilt(world)


def test_a_pass_that_fills_waits_for_the_disk_in_no_statement(world: World, migrated_db: HubDatabase) -> None:
    """The sweep of a hub migrated with orgs, then the retry of an org whose log verifies again: both write, and no
    `COMMIT` of them holds the wait for the disk."""
    _first, damaged, _last = orgs_with_a_rejoin(world, 3)
    expected = world.rows(SPANS)
    as_migrated(world)
    (head,) = world.rows("SELECT log_head_hash FROM hub.org WHERE id = %s", damaged.id)
    set_head(world, damaged, "0" * len(head[0]))
    # the entry, three orgs, the end
    assert commits_of_a_pass(migrated_db, world.hub.config, "fill of a migrated hub", filled=2) >= 5
    set_head(world, damaged, head[0])
    # the state, the org
    assert commits_of_a_pass(migrated_db, world.hub.config, "fill of a repaired org", filled=1) >= 2
    assert world.rows(SPANS) == expected == rebuilt(world)


def set_head(world: World, draft: OrgDraft, head: str) -> None:
    with storing(world.hub.pool) as connection:
        connection.execute("UPDATE hub.org SET log_head_hash = %s WHERE id = %s", (head, draft.id))


def test_a_pass_that_wrote_ends_once_it_is_on_the_disk_and_a_vain_retry_writes_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[int] = []
    until_durable = jobs.until_durable

    def wait(pool: Any) -> None:
        waits.append(1)
        until_durable(pool)

    monkeypatch.setattr(jobs, "until_durable", wait)
    (damaged,) = orgs_with_a_rejoin(world, 1)
    as_migrated(world)
    (head,) = world.rows("SELECT log_head_hash FROM hub.org WHERE id = %s", damaged.id)
    set_head(world, damaged, "0" * len(head[0]))
    assert jobs.fill_member_spans(context(world)) == 0
    assert waits == [1]  # the sweep recorded the org and ended
    # the cursor's row version stays the same, with no lock of a transaction that committed on it
    row = "SELECT xmin::text, xmax::text, ctid::text FROM hub.org_member_span_fill"
    status = "SELECT pg_catalog.pg_xact_status(%s::xid8)"
    (before,) = world.rows(row)
    assert jobs.fill_member_spans(context(world)) == 0
    (after,) = world.rows(row)
    assert (after[0], after[2]) == (before[0], before[2])
    assert after[1] == before[1] or world.rows(status, after[1]) == [("aborted",)]
    assert waits == [1]
    set_head(world, damaged, head[0])
    assert jobs.fill_member_spans(context(world)) == 1
    assert waits == [1, 1]


def test_until_durable_looks_again_until_the_log_is_on_the_disk(world: World) -> None:
    """After its return a commit that did not wait is on the disk."""
    with storing(world.hub.pool) as connection:
        connection.execute("UPDATE hub.org_member_span_fill SET done = done WHERE id = 1")
        ((end,),) = connection.execute("SELECT pg_catalog.pg_current_wal_insert_lsn()::text").fetchall()
    jobs.until_durable(world.hub.pool)
    # the mark lies behind the commit, which lies behind what its transaction wrote
    assert world.rows(jobs.ON_DISK, end) == [(True,)]
    # a log that is not on the disk yet is looked at again after each pause
    answers = iter([("0/1", "off"), (False,), (False,), (True,)])
    pauses: list[float] = []
    jobs.until_durable(scripted(answers), sleep=pauses.append)
    assert pauses == [jobs.FLUSH_PAUSE_SECONDS] * 2
    assert next(answers, None) is None


def scripted(answers: Iterator[tuple[Any, ...]]) -> Any:
    """A pool whose statements answer one row of `answers` each, in turn."""
    connection = SimpleNamespace(
        execute=lambda *_: SimpleNamespace(fetchall=lambda: [next(answers)]), transaction=nullcontext
    )
    return SimpleNamespace(connection=lambda: nullcontext(connection))


def test_the_migration_finishes_the_fill_only_where_there_is_no_org(world: World) -> None:
    """A hub with orgs whose fill has not begun, or has not ended, keeps that state: the job fills it as before."""
    text = Path(migrate.__file__).with_name("migrations").joinpath(f"{SEED}.sql").read_text(encoding="utf-8")

    def run() -> list[tuple[Any, ...]]:
        with storing(world.hub.pool) as connection:
            connection.execute(text)
        return world.rows(CURSOR)

    # the hub had no org when it was migrated, and the job at its start left the row as it was
    assert world.rows(CURSOR) == [(None, True)]
    (draft,) = orgs_with_a_rejoin(world, 1)
    expected = world.rows(SPANS)
    as_migrated(world)
    assert run() == []
    with storing(world.hub.pool) as connection:
        connection.execute(START, (None,))
    assert run() == [(None, False)]
    assert jobs.fill_member_spans(context(world)) == 1
    assert run() == [(draft.id, True)]
    assert world.rows(SPANS) == expected


def test_the_preparation_of_a_test_waits_for_the_disk_in_no_statement(world: World, migrated_db: HubDatabase) -> None:
    """F-PR2306: the shared helpers store users, devices, agents, invitations, tasks and log entries on the hub's pool,
    where the guard counts each `COMMIT` as the hub's. None of theirs waits for the disk (`commit_waits`)."""
    draft = world.public_org()
    owner = "preparation of a test"
    with watched_pool(migrated_db) as (pool, commits), timing.attributed(owner):
        watched = World(dataclasses.replace(world.hub, pool=pool, keys=KeyRing(pool, world.hub.clock)))
        user, device = watched.user(), watched.device()
        watched.hub.keys.device()
        watched.platform_invite(user)
        platform = PlatformLog()
        platform.certify(device)
        insert_platform_entries(pool, platform.entries, world.hub.clock())
        draft.world = watched
        watched.join(draft, user)
        stored_agent(watched.hub, UUID(user.id))
        admin = draft.founder
        scene = Scene(watched, draft, admin, user, user, device, device, admin, draft.default_wg)
        scene.new_task()
        scene.start_session()
    # session, identity, device, device key, invitation, platform entries, the two appends of the join, the agent's user
    # and the agent, the task, and the task with its session
    assert commits.none_waited(owner) == 12
    assert len(spans_of(world, draft.id)) == 2


def test_the_fill_is_a_job_at_start() -> None:
    job, totals = jobs.JOBS
    assert (job.name, job.interval_seconds, job.at_start) == ("orgs.fill_member_spans", 3600.0, True)
    # the area's second job: the totals of the accounts and access (ADR-1811 section 5), periodic, not at start
    assert (totals.name, totals.interval_seconds, totals.at_start) == ("orgs.access_totals", 10.0, False)
