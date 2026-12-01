"""U-HUB-storage (terminal recording): no terminal recording is kept (rule E-46) - every `session.terminal` event goes
through `hub.prune_terminal` once the audit job summarised it and is accounted for per scope; nothing else ever leaves
`hub.event` (HOT-37, ADR-111 section 2)."""

from __future__ import annotations

import logging
from functools import reduce
from operator import xor
from typing import Any

import psycopg
import pytest

from agent_hub.jobs import Job
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.storage import jobs, terminal
from agent_hub.storage.counts import Pruned
from tests.platform.hub.conftest import HubDatabase, HubHarness
from tests.platform.hub.storage.support import ORG, WG, Store


def prune(store: Store, session: Any, batch: int = terminal.BATCH) -> Pruned:
    return terminal.prune_session(store.hub.pool, session, store.now(), batch)


def test_every_terminal_event_goes_and_the_conversation_stays(store: Store) -> None:
    """Rule E-46: live or ended, a session keeps no terminal event."""
    session, other = store.session(), store.session()
    seqs = []
    for number in range(10):
        seqs.append(store.event(session))
        if number % 3 == 0:
            store.event(session, "session.output")  # the conversation stays whole
            store.event(other)
    assert prune(store, session) == Pruned(10, 1000)
    assert store.seqs(session) == []
    assert len(store.seqs(session, "session.output")) == 4
    assert len(store.seqs(other)) == 4  # another session is its own pass
    # the scope accounts for what went: count, XOR of the seqs and bytes
    assert store.pruned() == (10, reduce(xor, seqs), 1000)
    # a second pass finds nothing
    assert prune(store, session) == Pruned()


def test_only_what_the_audit_job_summarised_goes(store: Store) -> None:
    """ADR-063 section 4: the audit job counts each event once; an event it has not looked at yet stays until the
    next pass after it did."""
    session = store.session()
    seqs = [store.event(session, covered=False) for _ in range(4)]
    store.cover(WG, seqs[1])
    assert prune(store, session) == Pruned(2, 200)
    assert store.seqs(session) == seqs[2:]
    store.cover(WG, seqs[3])
    assert prune(store, session) == Pruned(2, 200)
    assert store.seqs(session) == []


def test_the_database_function_itself_keeps_what_the_audit_job_has_not_summarised(
    store: Store, migrated_db: HubDatabase
) -> None:
    """Review HOT-37 part 2 no. 2: `hub.prune_terminal` checks the audit cover itself - a writer that names an
    uncovered seq directly removes nothing, a covered one goes."""
    session = store.session()
    covered = store.event(session)
    uncovered = store.event(session, covered=False)
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as connection:
        row = connection.execute(
            "SELECT pruned_events, pruned_bytes FROM hub.prune_terminal(%s, %s::bigint[], %s)",
            (WG, [uncovered], store.now()),
        ).fetchone()
        assert row == (0, 0)
        row = connection.execute(
            "SELECT pruned_events, pruned_bytes FROM hub.prune_terminal(%s, %s::bigint[], %s)",
            (WG, [covered, uncovered], store.now()),
        ).fetchone()
        assert row == (1, 100)
    assert store.seqs(session) == [uncovered]
    assert store.pruned() == (1, covered, 100)
    # a scope the audit job has never looked at keeps everything
    other = store.session()
    seq = store.event(other, scope=ORG, covered=False)
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as connection:
        assert connection.execute(
            "SELECT pruned_events FROM hub.prune_terminal(%s, %s::bigint[], %s)", (ORG, [seq], store.now())
        ).fetchone() == (0,)


def test_batches_keep_transactions_short(store: Store) -> None:
    session = store.session()
    for _ in range(7):
        store.event(session)
    assert prune(store, session, batch=2) == Pruned(7, 700)  # 2 + 2 + 2 + 1
    assert store.seqs(session) == []
    for _ in range(8):
        store.event(session)
    assert prune(store, session, batch=4) == Pruned(8, 800)  # 4 + 4, then an empty look
    assert store.seqs(session) == []


def test_nothing_but_terminal_output_leaves_the_event_table(
    store: Store, migrated_db: HubDatabase, hub: HubHarness
) -> None:
    session = store.session()
    output = store.event(session, "session.output")
    shown = store.event(session)
    # the writer holds no DELETE on the append-only table, whatever it sets
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as connection:
        connection.execute("SELECT set_config('hub.prune', 'session.terminal', false)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute("DELETE FROM hub.event WHERE scope_seq = %s", (shown,))
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as connection:
        # the owner's trigger refuses as before while the setting does not name terminal output ...
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            connection.execute("DELETE FROM hub.event WHERE scope_seq = %s", (shown,))
        # ... and with it every other kind, every update and every truncate
        connection.execute("SELECT set_config('hub.prune', 'session.terminal', false)")
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            connection.execute("DELETE FROM hub.event WHERE scope_seq = %s", (output,))
        for seq in (output, shown):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                connection.execute("UPDATE hub.event SET size = 1 WHERE scope_seq = %s", (seq,))
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            connection.execute("TRUNCATE hub.event")
        connection.execute("SELECT set_config('hub.prune', '', false)")
    # the function removes terminal output only; a named seq of another kind stays
    with hub.pool.connection() as connection, connection.transaction():
        removed = terminal.remove(connection, [(WG, output), (WG, shown)], store.now())
        assert removed == Pruned(1, 100)
        # and resets the setting: a later delete in the same transaction is refused again
        assert connection.execute("SELECT current_setting('hub.prune', true)").fetchone() == ("",)
    assert store.seqs(session, "session.output") == [output]
    assert store.seqs(session) == []
    assert store.pruned() == (1, shown, 100)


def test_every_session_with_terminal_events_is_found_and_emptied(store: Store) -> None:
    live, ended, quiet = (store.session() for _ in range(3))
    for session in (live, ended):
        for _ in range(3):
            store.event(session)
    store.event(quiet, "session.output")
    store.execute("UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE id = %s", store.now(), ended)
    with store.hub.pool.connection() as connection:
        assert terminal.sessions(connection) == sorted([live, ended])
    assert terminal.prune_all(store.hub.pool, store.now()) == Pruned(6, 600)
    with store.hub.pool.connection() as connection:
        assert terminal.sessions(connection) == []


def test_the_job_logs_what_it_removed(store: Store, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="agent_hub.storage")
    context = store.hub.app.state.hub
    assert jobs.terminal_retention(context) == Pruned()
    assert caplog.messages == []
    session = store.session()
    for _ in range(3):
        store.event(session)
    assert jobs.terminal_retention(context) == Pruned(3, 300)
    assert caplog.messages == ["storage.terminal_retention events=3 bytes=300"]


def test_the_jobs_are_registered(hub: HubHarness) -> None:
    found = {job.name: job for job in concat_sequences(JOBS) if isinstance(job, Job)}
    assert found["storage.context_retention"].interval_seconds == 3600
    assert found["storage.terminal_retention"].interval_seconds == 600
    assert found["storage.textfile"].interval_seconds == 60
    names = ["storage.context_retention", "storage.terminal_retention", "storage.textfile"]
    assert [job.name for job in jobs.JOBS] == names
