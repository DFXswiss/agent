"""U-HUB-storage (event contents of before 2026-12-14): the cleanup class `event-contents-2026-12` (the owner's decision
of 2026-12-15, `agent_hub.storage.contents`, migration `20261215135002_event_contents_cleanup`, ADR-111 addendum
2026-12-15 on event contents). The dry run counts exactly the events the apply removes - per kind, rows and sealed bytes
-, the apply removes exactly those of every task (a running one too), each with its placeholder and accounted in
`event_pruned`, and a second run finds nothing. The boundaries are the cap (8192 bytes stay, 8193 go) and the date (an
event stored at 2026-12-14 00:00 UTC stays); the database itself holds the rule and the audit cover, whoever calls it.
The signatures of the kept events are proved by the restore (`tests/platform/hub/backup/test_pruned_contents.py`)."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import reduce
from operator import xor
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import open_pool
from agent_hub.events import removed
from agent_hub.storage import classes, cleanup, contents
from agent_hub.storage.counts import Pruned
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.storage.support import WG, Store

Pool = ConnectionPool[psycopg.Connection[Any]]
CUTOFF = datetime(2026, 12, 14, tzinfo=UTC)
CAP = 8192


@pytest.fixture
def owner_pool(migrated_db: HubDatabase) -> Iterator[Pool]:
    pool = open_pool(parse_connection_string(migrated_db.owner_url), min_size=1, max_size=2)
    try:
        yield pool
    finally:
        pool.close()


def dry_run(store: Store) -> dict[str, Any]:
    out = io.StringIO()
    cleanup.dry_run(
        cleanup.Run(store.hub.pool, store.now(), cleanup.Settings(batch=2, pause_ms=0), out), (contents.NAME,)
    )
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    return next(line for line in lines if line.get("class") == contents.NAME)


def apply(pool: Pool, store: Store, batch: int = 2) -> Pruned:
    run = cleanup.Run(pool, store.now(), cleanup.Settings(batch=batch, pause_ms=0), io.StringIO())
    done, skipped = cleanup.apply(run, (contents.NAME,))
    assert skipped == 0
    return done[contents.NAME]


def kept(store: Store) -> list[int]:
    return [int(row[0]) for row in store.rows("SELECT scope_seq FROM hub.event WHERE scope_id = %s ORDER BY 1", WG)]


def placeholders(store: Store) -> list[tuple[Any, ...]]:
    return store.rows(
        "SELECT scope_seq, kind, size, reason, task_id, session_id FROM hub.event_removed WHERE scope_id = %s"
        " ORDER BY scope_seq",
        WG,
    )


def test_the_rule_is_the_owners_decision() -> None:
    assert contents.NAME in classes.NAMES
    assert contents.KINDS == ("session.tool", "operation.result", "workvm.run", "session.file")
    assert contents.CUTOFF == CUTOFF
    assert contents.CAP_BYTES == CAP
    assert classes.BY_NAME[contents.NAME].table == "event"


@pytest.mark.parametrize(
    ("kind", "size", "received_at", "named"),
    [
        ("session.tool", CAP + 1, CUTOFF - timedelta(microseconds=1), True),
        ("operation.result", CAP + 1, CUTOFF - timedelta(days=30), True),
        ("workvm.run", 256 * 1024, CUTOFF - timedelta(hours=1), True),
        ("session.file", CAP + 1, CUTOFF - timedelta(seconds=1), True),
        ("session.tool", CAP, CUTOFF - timedelta(days=1), False),  # at the cap: stays
        ("operation.result", CAP + 1, CUTOFF, False),  # stored at 2026-12-14 00:00 UTC: stays
        ("workvm.run", CAP + 1, CUTOFF + timedelta(days=1), False),
        ("session.output", CAP + 1, CUTOFF - timedelta(days=1), False),  # the conversation stays
        ("operation.params", CAP + 1, CUTOFF - timedelta(days=1), False),
        ("test.run", CAP + 1, CUTOFF - timedelta(days=1), False),
    ],
)
def test_the_database_holds_the_same_rule(
    migrated_db: HubDatabase, kind: str, size: int, received_at: datetime, named: bool
) -> None:
    """`hub.event_contents_2026_12` names exactly what `contents.KINDS`, `CUTOFF` and `CAP_BYTES` name."""
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as connection:
        row = connection.execute("SELECT hub.event_contents_2026_12(%s, %s, %s)", (kind, size, received_at)).fetchone()
    assert row == (named,)
    assert (kind in contents.KINDS and size > contents.CAP_BYTES and received_at < contents.CUTOFF) is named


def test_dry_run_counts_exactly_what_apply_removes_once(store: Store, owner_pool: Pool) -> None:
    """Per kind rows and sealed bytes; the apply removes exactly those (the bytes too), at the cap and from the
    cutoff on everything stays, and a second run finds nothing."""
    task = store.task()
    session = store.session(task)
    old = CUTOFF - timedelta(days=2)
    gone: dict[int, tuple[str, int]] = {}
    stay: list[int] = []
    for number, kind in enumerate(contents.KINDS):
        size = CAP + 1 + number * 1000
        gone[store.event(session, kind, size, received_at=old, task=task)] = (kind, size)
        stay.append(store.event(session, kind, CAP, received_at=old, task=task))
        stay.append(store.event(session, kind, size, received_at=CUTOFF, task=task))
    stay.append(store.event(session, "session.output", 20_000, received_at=old, task=task))
    before = kept(store)

    line = dry_run(store)
    assert line["rows"] == len(gone)
    assert line["kinds"] == {kind: [1, CAP + 1 + number * 1000] for number, kind in enumerate(contents.KINDS)}
    assert kept(store) == before  # the dry run removes nothing
    sealed = sum(size for _kind, size in gone.values())

    assert apply(owner_pool, store) == Pruned(len(gone), sealed)
    assert kept(store) == sorted(stay)
    assert [(row[0], row[1], row[2], row[3]) for row in placeholders(store)] == [
        (seq, kind, size, contents.REASON) for seq, (kind, size) in sorted(gone.items())
    ]
    assert store.pruned() == (len(gone), reduce(xor, gone), sealed)

    # idempotent
    assert dry_run(store)["rows"] == 0
    assert apply(owner_pool, store) == Pruned()
    assert kept(store) == sorted(stay)
    assert store.pruned() == (len(gone), reduce(xor, gone), sealed)


def test_every_task_also_a_running_one(store: Store, owner_pool: Pool) -> None:
    """„bei allen Tasks, auch laufenden“: a working task with a working session, a closed task, an event without a
    task or session."""
    running = store.task(state="working")
    closed = store.task(closed_days=1)
    old = CUTOFF - timedelta(days=1)
    seqs = [
        store.event(store.session(running), "workvm.run", CAP + 1, received_at=old, task=running),
        store.event(store.session(closed), "operation.result", CAP + 1, received_at=old, task=closed),
        store.event(None, "operation.result", CAP + 1, received_at=old),
    ]
    assert apply(owner_pool, store, batch=1) == Pruned(3, 3 * (CAP + 1))
    assert kept(store) == []
    assert [row[0] for row in placeholders(store)] == seqs
    assert [row[4] for row in placeholders(store)] == [running, closed, None]


def test_audited_kinds_go_only_once_the_audit_job_counted_them(store: Store, owner_pool: Pool) -> None:
    """`session.tool` and `session.file`, the kinds the audit job summarised when these events were stored: above its
    cover they stay until it moved on (a later run takes them); the other kinds go whatever the cover."""
    session = store.session()
    old = CUTOFF - timedelta(days=1)
    covered = store.event(session, "session.tool", CAP + 1, received_at=old)
    above = store.event(session, "session.file", CAP + 1, received_at=old, covered=False)
    result = store.event(session, "operation.result", CAP + 1, received_at=old, covered=False)
    store.cover(WG, covered)
    assert dry_run(store)["kinds"]["session.file"] == [0, 0]
    assert apply(owner_pool, store) == Pruned(2, 2 * (CAP + 1))
    assert kept(store) == [above]
    store.cover(WG, result)
    assert apply(owner_pool, store) == Pruned(1, CAP + 1)
    assert kept(store) == []


def test_nothing_else_leaves_the_event_table(store: Store, migrated_db: HubDatabase) -> None:
    """The function removes only what the rule names; the writer cannot delete, the owner's trigger refuses every other
    delete also with the setting, and the function resets the setting."""
    session = store.session()
    old = CUTOFF - timedelta(days=1)
    small = store.event(session, "operation.result", CAP, received_at=old)
    output = store.event(session, "session.output", CAP + 1, received_at=old)
    big = store.event(session, "operation.result", CAP + 1, received_at=old)
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as connection:
        connection.execute("SELECT set_config('hub.prune', %s, false)", (contents.SETTING,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute("DELETE FROM hub.event WHERE scope_seq = %s", (big,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute("INSERT INTO hub.event_removed SELECT * FROM hub.event_removed")
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as connection:
        connection.execute("SELECT set_config('hub.prune', %s, false)", (contents.SETTING,))
        for seq in (small, output):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                connection.execute("DELETE FROM hub.event WHERE scope_seq = %s", (seq,))
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            connection.execute("UPDATE hub.event SET size = 1 WHERE scope_seq = %s", (big,))
        connection.execute("SELECT set_config('hub.prune', '', false)")
    with store.hub.pool.connection() as connection, connection.transaction():
        assert contents.remove(connection, WG, [small, output, big], store.now()) == Pruned(1, CAP + 1)
        assert connection.execute("SELECT current_setting('hub.prune', true)").fetchone() == ("",)
    assert kept(store) == [small, output]
    # a placeholder is never changed or removed
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as connection:
        for statement in (
            "UPDATE hub.event_removed SET size = 1",
            "DELETE FROM hub.event_removed",
            "TRUNCATE hub.event_removed",
        ):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                connection.execute(statement)


def test_the_history_reader_shows_the_placeholders(store: Store, owner_pool: Pool) -> None:
    """`removed_of_task`: the task's placeholders, newest first, paged; another task's stay out."""
    task, other = store.task(), store.task()
    session = store.session(task)
    old = CUTOFF - timedelta(days=1)
    seqs = [store.event(session, "workvm.run", CAP + 1, received_at=old, task=task) for _ in range(3)]
    store.event(session, "session.output", 10, received_at=old, task=task)
    foreign = store.event(store.session(other), "workvm.run", CAP + 1, received_at=old, task=other)
    apply(owner_pool, store)
    with store.hub.pool.connection() as connection:
        found, next_before = removed.removed_of_task(connection, WG, task)
        assert [item.scope_seq for item in found] == seqs[::-1]
        assert next_before is None
        assert {(item.kind, item.task, item.session, item.reason) for item in found} == {
            ("workvm.run", task, session, "cleanup-2026-12")
        }
        page, next_before = removed.removed_of_task(connection, WG, task, limit=2)
        assert ([item.scope_seq for item in page], next_before) == (seqs[:0:-1], seqs[1])
        rest, last = removed.removed_of_task(connection, WG, task, before=next_before, limit=2)
        assert ([item.scope_seq for item in rest], last) == ([seqs[0]], None)
        assert [item.scope_seq for item in removed.removed_of_task(connection, WG, other)[0]] == [foreign]
        assert found[0].to_json()["reason"] == "cleanup-2026-12"
        assert found[0].to_json()["session"] == str(session)


def test_a_placeholder_without_task_or_session() -> None:
    """An event of the org or of no session keeps `null` there (the contract's `anyOf` with `null`)."""
    at = CUTOFF - timedelta(days=1)
    author = UUID("01930037-0000-7000-8000-0000000000aa")
    item = removed.Placeholder(7, "operation.result", at, None, None, author, at, CUTOFF, contents.REASON)
    assert item.to_json() == {
        "scope_seq": 7,
        "kind": "operation.result",
        "ts": format_time(at),
        "task": None,
        "session": None,
        "author": str(author),
        "received_at": format_time(at),
        "removed_at": format_time(CUTOFF),
        "reason": "cleanup-2026-12",
    }
