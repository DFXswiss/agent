"""U-HUB-storage (bounded retention, ADR-3022, migrations `20261226200100_bounded_retention`,
`20270101210000_event_retention_rules` and `20270101210100_audit_read_wait_retention`): the archive of removed context
chunks keeps 72 hours (`agent_hub.storage.archive`), the hook, read and tool records of a session, the stored work VM
records and the contents of ended operations 14 days (`agent_hub.storage.expired`), a chained read row one day
(`agent_hub.storage.auditwait`). The rules stand in the database: whoever calls the functions, nothing younger, no other
kind and no other table's row goes, and what leaves `hub.event` is accounted in `event_pruned`."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from functools import reduce
from operator import xor
from uuid import UUID

import psycopg
import pytest

from agent_hub.operations import types
from agent_hub.storage import archive, auditwait, expired, jobs
from agent_hub.storage.counts import Pruned
from agent_runner.operations import records, results
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.storage.support import WG, Store

OTHER = UUID("01930037-0000-7000-8000-0000000000a2")
MINUTE = timedelta(minutes=1)


def ago(age: timedelta) -> datetime:
    """A time by the database's clock, which the rules use."""
    return datetime.now(UTC) - age


def removed(database: HubDatabase, age: timedelta, size: int = 10) -> int:
    """A chunk that came into the archive `age` ago, its `removed_seq`."""
    with database.connect(database.owner_role, autocommit=True) as owner:
        row = owner.execute(
            "INSERT INTO hub.context_chunk_removed (removed_at, object_id, chunk_index, ct, sha256)"
            " VALUES (%s, %s, 0, %s, %s) RETURNING removed_seq",
            (ago(age), new_id(), bytes(size), bytes(32)),
        ).fetchone()
    assert row is not None
    return int(row[0])


def archived(store: Store) -> list[int]:
    return [int(row[0]) for row in store.rows("SELECT removed_seq FROM hub.context_chunk_removed ORDER BY 1")]


def kept(store: Store, scope: UUID = WG) -> list[int]:
    return [int(row[0]) for row in store.rows("SELECT scope_seq FROM hub.event WHERE scope_id = %s ORDER BY 1", scope)]


def test_the_database_holds_the_numbers_of_the_modules(store: Store) -> None:
    hours, days = timedelta(hours=archive.KEEP_HOURS), timedelta(days=expired.KEEP_DAYS)
    assert (hours, days) == (timedelta(hours=72), timedelta(days=14))
    assert store.rows(
        "SELECT hub.context_archive_expired(%s), hub.context_archive_expired(%s)",
        ago(hours + MINUTE),
        ago(hours - MINUTE),
    ) == [(True, False)]
    for kind in (*sorted(expired.KINDS), *sorted(expired.OPERATION_KINDS), "session.output", "prompt", "workvm.state"):
        named = kind in expired.KINDS
        assert store.rows(
            "SELECT hub.event_expired(%s, %s), hub.event_expired(%s, %s)",
            kind,
            ago(days + MINUTE),
            kind,
            ago(days - MINUTE),
        ) == [(named, False)], kind


def test_the_archive_loses_its_expired_chunks_oldest_first(store: Store, migrated_db: HubDatabase) -> None:
    old = [removed(migrated_db, timedelta(hours=100 - index), size=10 + index) for index in range(3)]
    young = removed(migrated_db, timedelta(hours=71))
    pool = store.hub.pool
    assert archive.prune(pool, chunks=1, statements=1) == Pruned(1, 10)
    assert archived(store) == [*old[1:], young]
    # a pass ends at the first chunk that is not expired
    assert archive.prune(pool, chunks=2) == Pruned(2, 11 + 12)
    assert archive.prune(pool, chunks=2) == Pruned()
    assert archived(store) == [young]


def test_a_removed_checkpoint_leaves_the_database_and_its_row_stays(store: Store, migrated_db: HubDatabase) -> None:
    """The way of a checkpoint of a closed task: retention, archive, and 72 hours later nothing but the object's row."""
    context = store.hub.app.state.hub
    store.checkpoint(store.session(store.task(closed_days=31)), size=7)
    assert jobs.context_retention(context) == Pruned(1, 7)
    assert len(archived(store)) == 1
    assert jobs.context_archive(context) == Pruned()  # just removed: kept
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute("ALTER TABLE hub.context_chunk_removed DISABLE TRIGGER context_chunk_removed_no_change")
        owner.execute("UPDATE hub.context_chunk_removed SET removed_at = now() - interval '73 hours'")
        owner.execute("ALTER TABLE hub.context_chunk_removed ENABLE ALWAYS TRIGGER context_chunk_removed_no_change")
    assert jobs.context_archive(context) == Pruned(1, 7)
    assert archived(store) == []
    assert store.rows("SELECT state, size FROM hub.context_object_removed") == [("complete", 7)]


def test_expired_events_go_and_are_accounted_per_scope(store: Store) -> None:
    old, session = ago(timedelta(days=15)), store.session()
    gone = [
        store.event(session, kind, 20, received_at=old)
        for kind in ("session.hook", "platform.read", "session.tool", "workvm.run")
    ]
    stay = [store.event(session, kind, 20, received_at=old) for kind in ("session.output", "prompt", "workvm.state")]
    stay.append(store.event(session, "session.hook", 20, received_at=ago(timedelta(days=13))))
    other = store.event(session, "session.hook", 5, scope=OTHER, received_at=old - MINUTE)
    pool = store.hub.pool
    # the oldest first, whatever its scope
    assert expired.prune(pool, store.now(), events=1, statements=1) == Pruned(1, 5)
    assert store.pruned(OTHER) == (1, other, 5)
    assert expired.prune(pool, store.now(), events=2) == Pruned(4, 80)
    assert kept(store) == stay
    assert store.pruned() == (4, reduce(xor, gone), 80)
    assert store.count("event_removed") == 0  # no placeholder
    assert expired.prune(pool, store.now()) == Pruned()


def test_an_event_stays_until_the_audit_job_counted_it(store: Store) -> None:
    old, session = ago(timedelta(days=20)), store.session()
    above = store.event(session, "session.hook", received_at=old, covered=False)
    store.event(session, "session.hook", scope=OTHER, received_at=old + MINUTE)
    # the uncounted one is older and does not hold up the others
    assert expired.prune(store.hub.pool, store.now(), events=1) == Pruned(1, 100)
    assert kept(store) == [above]
    store.cover(WG, above)
    assert expired.prune(store.hub.pool, store.now()) == Pruned(1, 100)
    assert kept(store) == []


def test_nothing_else_leaves_the_two_tables(store: Store, migrated_db: HubDatabase) -> None:
    """The writer has no DELETE; the owner's delete is refused without the setting of exactly this table and, with it,
    for every row the rule does not name; the functions reset the setting."""
    old = store.event(None, "session.hook", received_at=ago(timedelta(days=15)))
    young = store.event(None, "session.hook", received_at=ago(timedelta(days=1)))
    tool = store.event(None, "session.output", received_at=ago(timedelta(days=15)))
    chunks = [removed(migrated_db, timedelta(hours=100)), removed(migrated_db, timedelta(hours=1))]
    delete_event = "DELETE FROM hub.event WHERE scope_seq = %s"
    delete_chunk = "DELETE FROM hub.context_chunk_removed WHERE removed_seq = %s"
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as writer:
        for setting, statement, key in (
            ("event-expired", delete_event, old),
            ("context-archive", delete_chunk, chunks[0]),
        ):
            writer.execute("SELECT set_config('hub.prune', %s, false)", (setting,))
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                writer.execute(statement, (key,))
    refused = (
        ("", delete_event, old),
        ("context-archive", delete_event, old),
        ("event-expired", delete_event, young),
        ("event-expired", delete_event, tool),
        ("", delete_chunk, chunks[0]),
        ("event-expired", delete_chunk, chunks[0]),
        ("context-archive", delete_chunk, chunks[1]),
        ("context-archive", "UPDATE hub.context_chunk_removed SET ct = NULL WHERE removed_seq = %s", chunks[0]),
    )
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        for setting, statement, key in refused:
            owner.execute("SELECT set_config('hub.prune', %s, false)", (setting,))
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                owner.execute(statement, (key,))
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            owner.execute("TRUNCATE hub.context_chunk_removed")
    with store.hub.pool.connection() as connection, connection.transaction():
        assert connection.execute("SELECT * FROM hub.prune_expired_events(50, now())").fetchone() == (1, 100)
        assert connection.execute("SELECT current_setting('hub.prune', true)").fetchone() == ("",)
        assert connection.execute("SELECT * FROM hub.prune_context_archive(50)").fetchone() == (1, 10)
        assert connection.execute("SELECT current_setting('hub.prune', true)").fetchone() == ("",)
    assert kept(store) == [young, tool]
    assert archived(store) == [chunks[1]]


def test_the_oldest_expired_events_come_from_their_index(store: Store, migrated_db: HubDatabase) -> None:
    """Among many events of other kinds the search reads `event_expiry_kinds`, never the table (ADR-1191)."""
    for index in range(3):
        store.event(None, "session.hook", received_at=ago(timedelta(days=15 + index)))
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref,"
            " epoch, ts, lh, header_text, ct, sig, size, received_at)"
            " SELECT e.scope_id, 1000 + n, gen_random_uuid(), e.scope, e.org_id, e.wg_id, e.author_id, e.author_kind,"
            " 'session.output', e.ref, e.epoch, e.ts, e.lh, e.header_text, e.ct, e.sig, e.size, e.received_at"
            " FROM (SELECT * FROM hub.event LIMIT 1) e, generate_series(1, 20000) n"
        )
        owner.execute("VACUUM ANALYZE hub.event")
        plan = "\n".join(
            str(row[0])
            for row in owner.execute(
                "EXPLAIN SELECT e.scope_id, e.scope_seq FROM hub.event e JOIN hub.event_audit_cover c"
                " ON c.scope_id = e.scope_id AND e.scope_seq <= c.covered_seq"
                " WHERE e.kind IN ('session.hook', 'platform.read', 'session.tool', 'workvm.run')"
                " AND e.received_at < now() - interval '14 days'"
                " ORDER BY e.received_at, e.scope_id, e.scope_seq LIMIT 50"
            )
        )
    assert "event_expiry_kinds" in plan
    assert "Seq Scan on event e" not in plan
    assert expired.prune(store.hub.pool, store.now()) == Pruned(3, 300)


def test_the_jobs_log_what_they_removed(
    store: Store, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="agent_hub.storage")
    context = store.hub.app.state.hub
    assert jobs.context_archive(context) == jobs.event_retention(context) == Pruned()
    assert caplog.messages == []
    removed(migrated_db, timedelta(hours=73), size=12)
    store.event(None, "platform.read", 34, received_at=ago(timedelta(days=15)))
    jobs.context_archive(context)
    jobs.event_retention(context)
    assert caplog.messages == [
        "storage.context_archive chunks=1 bytes=12",
        "storage.event_retention events=1 bytes=34",
    ]


def test_the_archive_is_vacuumed_like_the_live_chunks(store: Store) -> None:
    options = "SELECT c.reloptions, t.reloptions FROM pg_catalog.pg_class c JOIN pg_catalog.pg_class t"
    where = " ON t.oid = c.reltoastrelid WHERE c.oid = %s::regclass"
    assert store.rows(options + where, "hub.context_chunk_removed") == store.rows(options + where, "hub.context_chunk")


# --- the contents of ended operations ---------------------------------------------------------------------------------

FINAL = ("rejected", "duplicate", "denied", "succeeded", "failed", "expired")
OPEN = ("received", "accepted", "executing")
KEPT_BOTH = (
    "task.todo_add",
    "task.todo_done",
    "task.todo_drop",
    "task.complete",
    "task.capture",
    "task.mode",
    "pull.note",
    "milestone.link_pr",
    "milestone.link_task",
    "review.verdict",
    "security.report",
    "person.request",
    "human.question",
    "human.approval",
)
KEPT_RESULTS = ("github.commit", "github.rebase", "github.push", "github.create_pull_request")


def operation(store: Store, op_type: str = "test.run", state: str = "succeeded") -> UUID:
    """An operation of the workgroup, its ID."""
    found = UUID(new_id())
    store.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " duplicate_of, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())",
        found,
        new_id(),
        WG,
        new_id(),
        new_id(),
        new_id(),
        new_id(),
        op_type,
        state,
        new_id() if state == "duplicate" else None,
    )
    return found


def contents(store: Store, ref: object, age: timedelta = timedelta(days=15), covered: bool = True) -> list[int]:
    """The two events of an operation stored `age` ago, their places."""
    return [
        store.event(None, kind, 20, ref=str(ref), received_at=ago(age), covered=covered)
        for kind in sorted(expired.OPERATION_KINDS)
    ]


def test_the_kept_types_are_operation_types_and_the_runner_reads_those_results(store: Store) -> None:
    """Every type the rule names exists, and every result a runner decides from is among the kept ones."""
    assert {*KEPT_BOTH, *KEPT_RESULTS} <= types.OPERATION_TYPES
    for name in sorted(types.OPERATION_TYPES):
        assert store.rows(
            "SELECT hub.operation_event_kept('operation.params', %s), hub.operation_event_kept('operation.result', %s)",
            name,
            name,
        ) == [(name in KEPT_BOTH, name in (*KEPT_BOTH, *KEPT_RESULTS))], name
    read = {*records.TASK_COMMIT_TYPES, results.PULL_TYPE, results.PUSH_TYPE, results.VERDICT_TYPE}
    assert read <= {*KEPT_BOTH, *KEPT_RESULTS}


def test_the_contents_of_ended_operations_go_after_14_days(store: Store) -> None:
    gone = [seq for state in FINAL for seq in contents(store, operation(store, state=state))]
    stay = [seq for state in OPEN for seq in contents(store, operation(store, state=state))]
    stay += contents(store, operation(store, "task.todo_add"))
    params, result = contents(store, operation(store, "github.commit"))
    gone.append(params)
    stay.append(result)
    stay += contents(store, new_id())  # an operation the hub does not know
    stay += contents(store, "no-operation")
    young = contents(store, operation(store), timedelta(days=13))
    pool = store.hub.pool
    assert expired.prune(pool, store.now()) == Pruned()  # no business of the other rule
    assert expired.prune_operations(pool, store.now(), events=3) == Pruned(len(gone), 20 * len(gone))
    assert kept(store) == sorted([*stay, *young])
    assert store.pruned() == (len(gone), reduce(xor, gone), 20 * len(gone))
    assert store.count("event_removed") == 0
    # the operation itself stays, and the next pass does not look at the kept events again
    assert store.count("operation") == len(FINAL) + len(OPEN) + 3
    with pool.connection() as connection:
        assert connection.execute("SELECT * FROM hub.prune_expired_operation_events(50, now())").fetchone() == (0, 0, 0)


def test_the_retention_of_operations_waits_for_the_audit_job(store: Store) -> None:
    """It stops in front of the first event not counted yet and goes on from there once it is."""
    first = contents(store, operation(store), timedelta(days=17))
    waiting = contents(store, operation(store), timedelta(days=16), covered=False)
    other = store.event(
        None, "operation.params", 20, scope=OTHER, ref=str(operation(store)), received_at=ago(timedelta(days=15))
    )
    pool = store.hub.pool
    assert expired.prune_operations(pool, store.now()) == Pruned(2, 40)
    assert (kept(store), kept(store, OTHER)) == (waiting, [other])
    store.cover(WG, waiting[-1])
    assert expired.prune_operations(pool, store.now()) == Pruned(3, 60)
    assert kept(store) == kept(store, OTHER) == []
    assert store.pruned() == (4, reduce(xor, [*first, *waiting]), 80)


def test_no_other_content_of_an_operation_leaves_the_table(store: Store, migrated_db: HubDatabase) -> None:
    """The owner's delete is refused without the setting and, with it, for every event the rule does not name."""
    [old, _] = contents(store, operation(store))
    [kept_type, _] = contents(store, operation(store, "task.todo_add"))
    [still_open, _] = contents(store, operation(store, state="executing"))
    [young, _] = contents(store, operation(store), timedelta(days=1))
    statement = "DELETE FROM hub.event WHERE scope_seq = %s"
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as writer:
        writer.execute("SELECT set_config('hub.prune', 'operation-event-expired', false)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute(statement, (old,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute("UPDATE hub.event_expiry_cursor SET scope_seq = 1")
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        for setting, seq in (
            ("", old),
            ("event-expired", old),
            ("operation-event-expired", kept_type),
            ("operation-event-expired", still_open),
            ("operation-event-expired", young),
        ):
            owner.execute("SELECT set_config('hub.prune', %s, false)", (setting,))
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                owner.execute(statement, (seq,))
    with store.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT * FROM hub.prune_expired_operation_events(50, now())")
        assert connection.execute("SELECT current_setting('hub.prune', true)").fetchone() == ("",)


def test_the_contents_of_operations_come_from_their_index(store: Store, migrated_db: HubDatabase) -> None:
    """Among many events of other kinds and behind many kept ones the search reads `event_expiry_operation` from its
    place on, never the table (ADR-1191)."""
    contents(store, operation(store))
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref,"
            " epoch, ts, lh, header_text, ct, sig, size, received_at)"
            " SELECT e.scope_id, 1000 + n, gen_random_uuid(), e.scope, e.org_id, e.wg_id, e.author_id, e.author_kind,"
            " CASE WHEN n % 4 = 0 THEN 'operation.params' ELSE 'session.output' END, 'kept', e.epoch, e.ts, e.lh,"
            " e.header_text, e.ct, e.sig, e.size, e.received_at - interval '1 day' + n * interval '1 second'"
            " FROM (SELECT * FROM hub.event LIMIT 1) e, generate_series(1, 20000) n"
        )
        owner.execute("VACUUM ANALYZE hub.event")
        plan = "\n".join(
            str(row[0])
            for row in owner.execute(
                "EXPLAIN SELECT e.received_at, e.scope_id, e.scope_seq FROM hub.event e"
                " WHERE e.kind IN ('operation.params', 'operation.result')"
                " AND e.received_at < now() - interval '14 days' AND (e.received_at, e.scope_id, e.scope_seq)"
                " > (now() - interval '15 days', '00000000-0000-0000-0000-000000000000'::uuid, 0)"
                " ORDER BY e.received_at, e.scope_id, e.scope_seq LIMIT 50"
            )
        )
    assert "event_expiry_operation" in plan
    assert "Index Cond" in plan
    assert "Seq Scan" not in plan


# --- the read rows that have their place in the audit chain -----------------------------------------------------------


def waiting_row(store: Store, age: timedelta, chained_seq: int | None) -> int:
    """A read row of `age` ago in the waiting table, chained at `chained_seq` unless it still waits; its ID."""
    [(found,)] = store.rows(
        "INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail, chained_seq)"
        " VALUES (%s, 'user', 'read.me', 'ok', '{}'::jsonb, %s) RETURNING id",
        ago(age),
        chained_seq,
    )
    return int(found)


def test_a_chained_read_row_goes_after_a_day_and_a_waiting_one_stays(store: Store) -> None:
    day = timedelta(hours=auditwait.KEEP_HOURS)
    open_row = waiting_row(store, 30 * day, None)
    for seq in range(1, 6):
        waiting_row(store, day + MINUTE * seq, 1_000_000 + seq)
    young = waiting_row(store, day - MINUTE, 1_000_100)
    pool = store.hub.pool
    assert auditwait.prune(pool, rows=3, statements=1) == 2  # the waiting one is among the three oldest
    assert auditwait.prune(pool) == 3
    assert auditwait.prune(pool) == 0
    assert [row[0] for row in store.rows("SELECT id FROM hub.audit_read_wait ORDER BY id")] == [open_row, young]


def test_the_guard_of_the_waiting_rows_lets_only_the_rule_through(store: Store, migrated_db: HubDatabase) -> None:
    old, young = waiting_row(store, timedelta(days=2), 1_000_001), waiting_row(store, MINUTE, 1_000_002)
    still_waiting = waiting_row(store, timedelta(days=2), None)
    statement = "DELETE FROM hub.audit_read_wait WHERE id = %s"
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as writer:
        writer.execute("SELECT set_config('hub.prune', 'audit-read-wait', false)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute(statement, (old,))
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        for setting, row in (("", old), ("audit-read-wait", young), ("audit-read-wait", still_waiting)):
            owner.execute("SELECT set_config('hub.prune', %s, false)", (setting,))
            with pytest.raises(psycopg.errors.RaiseException, match="never removed"):
                owner.execute(statement, (row,))
        with pytest.raises(psycopg.errors.RaiseException, match="never removed"):
            owner.execute("TRUNCATE hub.audit_read_wait")
    assert jobs.audit_wait_retention(store.hub.app.state.hub) == 1
    with store.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT hub.prune_audit_read_wait(5)")
        assert connection.execute("SELECT current_setting('hub.prune', true)").fetchone() == ("",)
