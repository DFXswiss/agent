"""U-HUB-storage (bounded retention, ADR-3022, migrations `20261226200100_bounded_retention`,
`20270101210000_event_retention_rules` and `20270101210100_audit_read_wait_retention`): the archive of removed context
chunks keeps 72 hours (`agent_hub.storage.archive`), the hook, read and tool records of a session and the contents of
the operations a list names 14 days (`agent_hub.storage.expired`), a chained read row one
day (`agent_hub.storage.auditwait`). The rules stand in the database: whoever calls the functions, nothing younger, no
other kind and no other table's row goes, and what leaves `hub.event` is accounted in `event_pruned`."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import reduce
from operator import xor
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.operations import types
from agent_hub.storage import archive, auditwait, expired, jobs
from agent_hub.storage.counts import Pruned
from agent_hub.stream.publish import Audience, MemoryPublisher, Published, set_publisher
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.storage.support import ORG, WG, Store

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
    for kind in (
        *sorted(expired.KINDS),
        *sorted(expired.OPERATION_KINDS),
        "session.output",
        "prompt",
        "workvm.run",
        "workvm.state",
    ):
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
    gone = [store.event(session, kind, 20, received_at=old) for kind in ("session.hook", "platform.read")]
    onward = [store.event(session, kind, 20, received_at=old) for kind in ("session.tool", "session.tool")]
    stay = [store.event(session, kind, 20, received_at=old) for kind in ("session.output", "prompt", "workvm.run")]
    stay.append(store.event(session, "session.hook", 20, received_at=ago(timedelta(days=13))))
    other = store.event(session, "session.hook", 5, scope=OTHER, received_at=old - MINUTE)
    pool = store.hub.pool
    # the oldest first, whatever its scope
    assert expired.prune(pool, store.now(), events=1, statements=1) == Pruned(1, 5)
    assert store.pruned(OTHER) == (1, other, 5)
    assert expired.prune(pool, store.now(), events=2) == Pruned(2, 40)
    assert kept(store) == sorted([*onward, *stay])
    # the other function goes through the events of every kind and takes the tool records, never those of work VMs
    assert expired.prune_onward(pool, store.now(), events=2) == Pruned(2, 40)
    assert kept(store) == stay
    assert store.pruned() == (4, reduce(xor, [*gone, *onward]), 80)
    assert store.count("event_removed") == 0  # no placeholder
    assert expired.prune(pool, store.now()) == expired.prune_onward(pool, store.now()) == Pruned()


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
        ("event-onward", delete_event, young),
        ("event-onward", delete_event, tool),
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
    """Among many events of other kinds the search reads `event_expiry`, never the table (ADR-1191)."""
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
                " WHERE e.kind IN ('session.hook', 'platform.read')"
                " AND e.received_at < now() - interval '14 days'"
                " ORDER BY e.received_at, e.scope_id, e.scope_seq LIMIT 50"
            )
        )
    assert "event_expiry" in plan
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
# The types whose contents may go, named here once more: a type that loses an event without standing in this list fails
# the tests below. Put one here only after reading every reader of its parameters and results (ADR-3022 point 7).
GO_BOTH = (
    "github.bundle",
    "github.checkout",
    "github.get_checks",
    "github.get_issue",
    "github.get_job_logs",
    "github.get_pull_request",
    "github.list_commits",
    "github.list_identities",
    "github.list_issues",
    "github.list_pull_requests",
    "github.list_repositories",
    "github.list_reviews",
    "github.merge_base",
    "pull.note_list",
    "task.todo_list",
)
GO_RESULT = ("dfx.debug", "loki.query")
LATER = "github.something_added_later"
"""A type no list knows."""
READ = GO_BOTH[0]


def operation(store: Store, op_type: str = READ, state: str = "succeeded", age: timedelta = timedelta(days=15)) -> UUID:
    """An operation of the workgroup, created `age` ago and, in a final state, ended then; its ID."""
    found = UUID(new_id())
    store.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " duplicate_of, created_at, finished_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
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
        ago(age),
        ago(age) if state in FINAL else None,
    )
    return found


def named(store: Store, ref: UUID, places: list[int]) -> None:
    """The operation names its two events, as the hub stores them with its steps."""
    params, result = (store.rows("SELECT id FROM hub.event WHERE scope_seq = %s", seq)[0][0] for seq in places)
    store.execute(
        "UPDATE hub.operation SET params_event_id = %s, result_event_id = %s WHERE id = %s", params, result, ref
    )


def contents(store: Store, ref: object, age: timedelta = timedelta(days=15), covered: bool = True) -> list[int]:
    """The two events of an operation stored `age` ago, their places."""
    return [
        store.event(None, kind, 20, ref=str(ref), received_at=ago(age), covered=covered)
        for kind in sorted(expired.OPERATION_KINDS)
    ]


def goes(kind: str, op_type: str) -> bool:
    return op_type in GO_BOTH or (kind == "operation.result" and op_type in GO_RESULT)


def test_only_the_named_types_lose_their_contents(store: Store) -> None:
    """Every operation type there is, and one nobody knows yet, with both events 15 days old: a pass takes exactly what
    the two lists of this test name, and the database and the module hold the same lists."""
    assert {*GO_BOTH, *GO_RESULT} <= types.OPERATION_TYPES
    every = [*sorted(types.OPERATION_TYPES), LATER]
    stored = {}
    for name in every:
        places = contents(store, operation(store, name))
        for kind, seq in zip(sorted(expired.OPERATION_KINDS), places, strict=True):
            stored[seq] = (kind, name)
            assert (kind in expired.CONTENTS.get(name, frozenset())) is goes(kind, name), (kind, name)
            assert store.rows("SELECT hub.operation_event_deletable(%s, %s)", kind, name) == [(goes(kind, name),)], name
    expired.prune(store.hub.pool, store.now())
    expired.prune_onward(store.hub.pool, store.now())
    left = set(kept(store))
    wrongly_gone = [named for seq, named in stored.items() if seq not in left and not goes(*named)]
    assert wrongly_gone == []
    assert [named for seq, named in stored.items() if seq in left and goes(*named)] == []


def test_the_texts_and_the_results_others_read_are_kept() -> None:
    """What a review found missing once: these hold the only text of something, or a page reads them later."""
    for name in ("github.comment", "github.commit", "github.push", "github.rebase", "github.create_pull_request"):
        assert name not in expired.CONTENTS
    for name in ("review.verdict", "security.report", "subagent.request", "subagent.instruct", "task.todo_add"):
        assert name not in expired.CONTENTS
    for name in ("dfx.debug", "loki.query"):  # who asked what of production stays
        assert expired.CONTENTS[name] == {"operation.result"}


def test_the_contents_of_ended_operations_go_after_14_days(store: Store) -> None:
    gone = [seq for state in FINAL for seq in contents(store, operation(store, state=state))]
    stay = [seq for state in OPEN for seq in contents(store, operation(store, state=state))]
    stay += contents(store, operation(store, "github.comment"))
    params, result = contents(store, operation(store, "dfx.debug"))
    gone.append(result)
    stay.append(params)
    stay += contents(store, new_id())  # an operation the hub does not know
    stay += contents(store, "no-operation")
    young = contents(store, operation(store, age=timedelta(days=13)), timedelta(days=13))
    pool = store.hub.pool
    assert expired.prune(pool, store.now()) == Pruned()  # no business of the other function
    assert expired.prune_onward(pool, store.now(), events=3) == Pruned(len(gone), 20 * len(gone))
    assert kept(store) == sorted([*stay, *young])
    assert store.pruned() == (len(gone), reduce(xor, gone), 20 * len(gone))
    assert store.count("event_removed") == 0
    # the operation itself stays, and the next pass does not look at the kept events again
    assert store.count("operation") == len(FINAL) + len(OPEN) + 3
    with pool.connection() as connection:
        assert connection.execute("SELECT * FROM hub.prune_events_onward(50, now())").fetchone() == (0, 0, 0, [])


ENDED = "UPDATE hub.operation SET state = 'succeeded', finished_at = %s WHERE id = %s"


def test_both_contents_go_together_after_the_end_of_a_long_operation(store: Store) -> None:
    """The position passed the parameters while the operation ran: they stay with it, and go with its result. While the
    audit job has not counted one of the two, neither goes."""
    ref = operation(store, state="executing", age=timedelta(days=30))
    params = store.event(None, "operation.params", 20, ref=str(ref), received_at=ago(timedelta(days=30)))
    pool = store.hub.pool
    assert expired.prune_onward(pool, store.now()) == Pruned()
    result = store.event(None, "operation.result", 20, ref=str(ref), received_at=ago(timedelta(days=15)), covered=False)
    named(store, ref, [params, result])
    store.execute(ENDED, ago(timedelta(days=15)), ref)
    assert expired.prune_onward(pool, store.now()) == Pruned()
    assert kept(store) == [params, result]
    store.cover(WG, result)
    assert expired.prune_onward(pool, store.now()) == Pruned(2, 40)
    assert kept(store) == []


def test_parameters_wait_for_a_result_the_audit_job_has_not_counted(store: Store) -> None:
    """Both events of a short operation in one statement, the cover between them: the parameters stay, although the
    position passes them, and go with the result."""
    ref = operation(store)
    params = store.event(None, "operation.params", 20, ref=str(ref), received_at=ago(timedelta(days=15)))
    result = store.event(None, "operation.result", 20, ref=str(ref), received_at=ago(timedelta(days=15)), covered=False)
    named(store, ref, [params, result])
    pool = store.hub.pool
    assert expired.prune_onward(pool, store.now()) == Pruned()
    assert (kept(store), store.count("contents_removed")) == ([params, result], 0)
    store.cover(WG, result)
    assert expired.prune_onward(pool, store.now()) == Pruned(2, 40)
    assert kept(store) == []


def test_an_operation_that_ended_long_after_its_last_event_keeps_its_contents(store: Store) -> None:
    """The rule says so itself, so it does not matter whether a pass looks at the events for the first time long after
    the end, as with the backlog, or while the operation still runs."""
    day = timedelta(days=1)
    # without a result: the parameters are the last event
    alone = operation(store, state="expired", age=15 * day)
    stay = [store.event(None, "operation.params", 20, ref=str(alone), received_at=ago(20 * day))]
    # the result was stored two hours before the operation ended
    late = operation(store)
    for kind, age in (("operation.params", 20 * day), ("operation.result", 15 * day + timedelta(hours=2))):
        stay.append(store.event(None, kind, 20, ref=str(late), received_at=ago(age)))
    named(store, late, stay[1:])
    # without a result, ended within the hour
    soon = operation(store, state="denied", age=15 * day)
    place = store.event(None, "operation.params", 20, ref=str(soon), received_at=ago(15 * day + timedelta(minutes=50)))
    assert expired.prune_onward(store.hub.pool, store.now()) == Pruned(1, 20)
    assert kept(store) == stay
    assert place not in stay
    assert store.rows("SELECT id, parts FROM hub.contents_removed") == [(soon, ["params"])]


def test_the_parameters_of_a_query_stay_when_its_result_goes(store: Store) -> None:
    ref = operation(store, "loki.query")
    params, result = contents(store, ref)
    named(store, ref, [params, result])
    assert expired.prune_onward(store.hub.pool, store.now()) == Pruned(1, 20)
    assert kept(store) == [params]


def test_an_operation_names_only_what_was_removed(store: Store) -> None:
    """`expired_contents` says what the removal stored: nothing before the pass, and nothing of a content that is
    missing for another reason."""
    refs = [operation(store, name) for name in (READ, "loki.query", "github.comment", LATER)]
    for ref in refs:
        named(store, ref, contents(store, ref))
    missing = operation(
        store, "dfx.debug"
    )  # another cleanup took its result: the operation names an event that is gone
    store.execute("UPDATE hub.operation SET result_event_id = %s WHERE id = %s", new_id(), missing)
    refs.append(missing)

    def answer() -> dict[UUID, Any]:
        with store.hub.pool.connection() as connection:
            return expired.expired_contents(connection, refs)

    assert answer() == {}
    at = store.now()
    expired.prune_onward(store.hub.pool, at)
    assert answer() == {
        refs[0]: {"removed_at": at, "parts": ["params", "result"]},
        refs[1]: {"removed_at": at, "parts": ["result"]},
    }


def test_a_task_and_a_session_name_their_newest_removed_tool_record(store: Store) -> None:
    """`expired_before` needs no operation, and says nothing of a task whose records are all there or that had none."""
    older, newest = ago(timedelta(days=20)), ago(timedelta(days=16))
    task = store.task()
    first, second, idle = store.session(task), store.session(task), store.session(task)
    for session, at in ((first, older), (second, newest), (second, older)):
        store.event(session, "session.tool", 20, task=task, received_at=at)
    store.event(idle, "session.output", 20, task=task, received_at=older)

    def before() -> list[datetime | None]:
        with store.hub.pool.connection() as connection:
            return [expired.expired_before(connection, of) for of in (task, first, second, idle)]

    assert before() == [None] * 4
    expired.prune_onward(store.hub.pool, store.now(), events=1)
    assert before() == [newest, older, newest, None]


@pytest.fixture(name="told")
def _told() -> Iterator[MemoryPublisher]:
    recorder = MemoryPublisher()
    previous = set_publisher(recorder)
    yield recorder
    set_publisher(previous)


def test_the_open_pages_are_told_right_after_each_commit(store: Store, told: MemoryPublisher) -> None:
    """One frame per statement and workgroup with what it removed, in the words of `hub.contents_removed`; a statement
    that removed nothing says nothing (KONZEPT E-105)."""
    task, old = store.task(), ago(timedelta(days=15))
    session = store.session(task)
    store.event(session, "session.tool", 20, task=task, received_at=old)
    ref = operation(store, "dfx.debug")
    contents(store, ref)
    store.event(session, "session.output", 20, task=task, received_at=ago(timedelta(days=14, hours=2)))
    at = store.now()
    expired.prune_onward(store.hub.pool, at, events=3)
    [item] = told.items()
    assert (item.frame, item.audience, item.wg_id) == ("contents_removed", Audience("org", ORG), WG)
    assert {key: item.data[key] for key in ("org_id", "wg_id")} == {"org_id": str(ORG), "wg_id": str(WG)}
    entries = [
        {"id": str(task), "parts": ["tool"], "at": format_time(old)},
        {"id": str(session), "parts": ["tool"], "at": format_time(old)},
        {"id": str(ref), "parts": ["result"], "at": format_time(at)},
    ]
    assert item.data["removed"] == sorted(entries, key=lambda entry: str(entry["id"]))


def test_many_removed_rows_go_in_several_frames(told: MemoryPublisher) -> None:
    """A frame stays small enough for the bus, and no frame mixes two workgroups."""
    at, other = datetime(2027, 1, 8, 2, tzinfo=UTC), new_id()
    rows = [
        {"id": new_id(), "org_id": str(ORG), "wg_id": wg, "parts": ["params", "result"], "at": at.isoformat()}
        for wg in (*[str(WG)] * (expired.FRAME_ROWS + 1), other, None)
    ]
    expired.tell(rows)
    frames = [(str(item.wg_id), len(item.data["removed"])) for item in told.items()]
    assert frames == [(str(WG), expired.FRAME_ROWS), (str(WG), 1), (other, 1)]
    assert all(len(json.dumps(dict(item.data))) < 7000 for item in told.items())


def test_a_page_that_cannot_be_told_never_fails_the_removal(store: Store, caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        def publish(self, item: Published) -> None:
            raise OSError("the bus is away")

    contents(store, operation(store))
    previous = set_publisher(Broken())
    try:
        assert expired.prune_onward(store.hub.pool, store.now()) == Pruned(2, 40)
    finally:
        set_publisher(previous)
    assert kept(store) == []
    assert "storage.event_retention not told" in caplog.messages


def test_the_retention_of_operations_waits_for_the_audit_job(store: Store) -> None:
    """It stops in front of the first event not counted yet and goes on from there once it is."""
    oldest, older = timedelta(days=17), timedelta(days=16)
    first = contents(store, operation(store, age=oldest), oldest)
    waiting = contents(store, operation(store, age=older), older, covered=False)
    other = store.event(
        None, "operation.params", 20, scope=OTHER, ref=str(operation(store)), received_at=ago(timedelta(days=15))
    )
    pool = store.hub.pool
    assert expired.prune_onward(pool, store.now()) == Pruned(2, 40)
    assert (kept(store), kept(store, OTHER)) == (waiting, [other])
    store.cover(WG, waiting[-1])
    assert expired.prune_onward(pool, store.now()) == Pruned(3, 60)
    assert kept(store) == kept(store, OTHER) == []
    assert store.pruned() == (4, reduce(xor, [*first, *waiting]), 80)


def test_no_other_content_of_an_operation_leaves_the_table(store: Store, migrated_db: HubDatabase) -> None:
    """The owner's delete is refused without the setting and, with it, for every event the rule does not name."""
    [old, _] = contents(store, operation(store))
    [kept_type, _] = contents(store, operation(store, "github.comment"))
    [still_open, _] = contents(store, operation(store, state="executing"))
    [young, _] = contents(store, operation(store, age=timedelta(days=1)), timedelta(days=15))
    statement = "DELETE FROM hub.event WHERE scope_seq = %s"
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as writer:
        writer.execute("SELECT set_config('hub.prune', 'event-onward', false)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute(statement, (old,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute("UPDATE hub.event_expiry_cursor SET scope_seq = 1")
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        for setting, seq in (
            ("", old),
            ("event-expired", old),
            ("event-onward", kept_type),
            ("event-onward", still_open),
            ("event-onward", young),
        ):
            owner.execute("SELECT set_config('hub.prune', %s, false)", (setting,))
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                owner.execute(statement, (seq,))
    with store.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT * FROM hub.prune_events_onward(50, now())")
        assert connection.execute("SELECT current_setting('hub.prune', true)").fetchone() == ("",)


def test_the_next_events_come_from_the_index_of_their_time(store: Store, migrated_db: HubDatabase) -> None:
    """The search goes on from its place through `event_received`, which exists since the first migration, and never
    through the table (ADR-1191): the rule needs no index of its own."""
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
        for place in ("'-infinity'::timestamptz", "now() - interval '15 days'"):
            plan = "\n".join(
                str(row[0])
                for row in owner.execute(
                    "EXPLAIN SELECT e.received_at, e.scope_id, e.scope_seq FROM hub.event e"
                    f" WHERE e.received_at >= {place} AND e.received_at < now() - interval '14 days'"
                    " AND (e.received_at, e.scope_id, e.scope_seq)"
                    f" > ({place}, '00000000-0000-0000-0000-000000000000'::uuid, 0)"
                    " ORDER BY e.received_at, e.scope_id, e.scope_seq LIMIT 100"
                )
            )
            assert "event_received" in plan, plan
            assert "Seq Scan" not in plan, plan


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


def waiting_ids(store: Store) -> list[int]:
    return [int(row[0]) for row in store.rows("SELECT id FROM hub.audit_read_wait ORDER BY id")]


def test_a_chained_read_row_goes_after_a_day_and_a_waiting_one_stays(store: Store) -> None:
    """However many rows wait at the head of the table, each statement takes as many chained ones as it asked for."""
    day = timedelta(hours=auditwait.KEEP_HOURS)
    still = [waiting_row(store, 30 * day, None) for _ in range(6)]
    for seq in range(1, 6):
        waiting_row(store, day + MINUTE * 10 - MINUTE * seq, 1_000_000 + seq)
    young = [waiting_row(store, day - MINUTE, 1_000_100), waiting_row(store, timedelta(0), 1_000_101)]
    pool = store.hub.pool
    assert auditwait.prune(pool, rows=2, statements=1) == 2
    assert auditwait.prune(pool, rows=2) == 3
    assert auditwait.prune(pool) == 0
    assert waiting_ids(store) == [*still, *young]


def test_a_first_row_stays_until_its_repeat_row_had_its_turn(store: Store) -> None:
    """A waiting repeat row names its first row by its ID here, and the rows are chained in the order of their IDs:
    while no row read a day later has its place, the queue may not have reached the repeat row, however old both are."""
    first = waiting_row(store, timedelta(days=5), 1_000_001)
    repeat = waiting_row(store, timedelta(days=5) - 5 * MINUTE, None)
    pool = store.hub.pool
    assert auditwait.prune(pool) == 0
    store.execute("UPDATE hub.audit_read_wait SET chained_seq = 1000002 WHERE id = %s", repeat)
    assert auditwait.prune(pool) == 0
    later = waiting_row(store, timedelta(days=3), 1_000_003)
    assert auditwait.prune(pool) == 2
    assert waiting_ids(store) == [later]
    assert first < repeat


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
