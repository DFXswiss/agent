"""U-HUB-storage (terminal recording): no terminal recording is kept (rule E-46) - every stored `session.terminal`
event goes through `hub.prune_terminal`, whatever the audit job has looked at and whatever its session, and is
accounted for per scope; nothing else ever leaves `hub.event` (HOT-37, ADR-111 section 2)."""

from __future__ import annotations

from functools import reduce
from operator import xor
from typing import Any
from uuid import UUID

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


def test_every_terminal_event_goes_whatever_the_audit_job_has_looked_at(store: Store) -> None:
    """E-46: the audit job no longer summarises terminal output, so its cover is no condition (an event above it would
    otherwise stay for ever)."""
    session = store.session()
    seqs = [store.event(session, covered=False) for _ in range(4)]
    store.cover(WG, seqs[1])
    assert prune(store, session) == Pruned(4, 400)
    assert store.seqs(session) == []
    assert store.pruned() == (4, reduce(xor, seqs), 400)


def test_the_database_function_removes_uncovered_terminal_events(store: Store, migrated_db: HubDatabase) -> None:
    """`hub.prune_terminal` itself checks only the kind: a writer that names an event above the audit cover, or in a
    scope the audit job has never looked at, removes it and accounts for it."""
    session = store.session()
    covered = store.event(session)
    uncovered = store.event(session, covered=False)
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as connection:
        row = connection.execute(
            "SELECT pruned_events, pruned_bytes FROM hub.prune_terminal(%s, %s::bigint[], %s)",
            (WG, [covered, uncovered], store.now()),
        ).fetchone()
        assert row == (2, 200)
    assert store.seqs(session) == []
    assert store.pruned() == (2, covered ^ uncovered, 200)
    other = store.session()
    seq = store.event(other, scope=ORG, covered=False)
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as connection:
        assert connection.execute(
            "SELECT pruned_events FROM hub.prune_terminal(%s, %s::bigint[], %s)", (ORG, [seq], store.now())
        ).fetchone() == (1,)
    assert store.pruned(ORG) == (1, seq, 100)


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


def test_events_without_a_known_session_go_as_well(store: Store) -> None:
    """The pass by session reaches only sessions the hub knows; what is left - no session, or a session the hub does
    not know - goes in the last step (`rest`), in full batches with a pause after each."""
    known = store.session()
    stranger = UUID("01930037-0000-7000-8000-0000000000ff")
    seqs = [store.event(known), store.event(None), store.event(stranger), store.event(None, covered=False)]
    kept = store.event(None, "session.output")
    with store.hub.pool.connection() as connection:
        assert terminal.sessions(connection) == [known]
        assert sorted(terminal.rest(connection, batch=10)) == [(WG, seq) for seq in seqs]
        assert len(terminal.rest(connection, batch=2)) == 2
        assert terminal.of_session(connection, known) == [(WG, seqs[0])]
    pauses: list[None] = []
    assert terminal.prune_all(store.hub.pool, store.now(), batch=1, pause=lambda: pauses.append(None)) == Pruned(4, 400)
    # batch 1: the session's event (full, pause), its empty look; the rest 1 + 1 + 1 (full, pause each), an empty look
    assert len(pauses) == 4
    with store.hub.pool.connection() as connection:
        assert terminal.rest(connection) == []
        assert connection.execute("SELECT scope_seq FROM hub.event WHERE scope_id = %s", (WG,)).fetchall() == [(kept,)]
    assert store.pruned() == (4, reduce(xor, seqs), 400)


def test_no_job_keeps_deleting(hub: HubHarness) -> None:
    """E-46: the hub refuses the kind, so nothing new arrives; the stored events go with one cleanup run, which the
    operator starts (`storage-cleanup --apply --class terminal`), not a job at the deployment."""
    found = {job.name: job for job in concat_sequences(JOBS) if isinstance(job, Job)}
    assert "storage.terminal_retention" not in found
    assert found["storage.context_retention"].interval_seconds == 3600
    assert found["storage.textfile"].interval_seconds == 60
    assert [job.name for job in jobs.JOBS] == [
        "storage.context_retention",
        "storage.context_archive",
        "storage.event_retention",
        "storage.textfile",
        "storage.blob_sweep",
        "storage.blob_check",
    ]
