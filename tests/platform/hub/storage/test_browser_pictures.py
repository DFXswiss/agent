"""U-HUB-storage (browser pictures): the stored `browser.action` events - the platform browser's record, with a JPEG
of the page per action before 2026-12-12 and text only since (ADR-085 amendment: the hub stores no pictures) - go the
same way as the terminal recording, through `hub.prune_browser` and into the same account, but only when an operator
names the cleanup phase `browser`; no default run touches them (the phase removes the text record too, rule E-66;
HOT-37, migration 0051). The phase ran on production on 2026-12-12 (19,155 events, 1.13 GB); for DEV and STG no run
is recorded."""

from __future__ import annotations

import io
import json
import os
from functools import reduce
from operator import xor

import psycopg
import pytest
from psycopg import sql

from agent_hub.cli import main
from agent_hub.clock import system_clock
from agent_hub.storage import cleanup, cli, terminal
from agent_hub.storage.counts import Pruned
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.storage.support import WG, Store

BROWSER = "browser.action"


def test_a_default_run_keeps_the_pictures(store: Store) -> None:
    session = store.session()
    pictures = [store.event(session, BROWSER, size=500) for _ in range(3)]
    screen = store.event(session)
    done = cleanup.cleanup(cleanup.Run(store.hub.pool, store.now(), cleanup.Settings(), io.StringIO()))
    assert "browser" not in done
    assert done["terminal"] == Pruned(1, 100)
    assert store.seqs(session, BROWSER) == pictures
    assert store.pruned() == (1, screen, 100)


def test_the_browser_phase_removes_them_into_the_same_account(store: Store) -> None:
    session = store.session()
    screen = store.event(session)
    pictures = [store.event(session, BROWSER, size=500) for _ in range(3)]
    orphan = store.event(None, BROWSER, size=500)
    output = store.event(session, "session.output")
    out = io.StringIO()
    run = cleanup.Run(store.hub.pool, store.now(), cleanup.Settings(batch=2, pause_ms=0), out)
    assert cleanup.cleanup(run, ("browser",)) == {"browser": Pruned(4, 2000)}
    assert store.seqs(session, BROWSER) == []
    assert store.seqs(session) == [screen]  # the phase removes nothing but pictures
    assert store.seqs(session, "session.output") == [output]
    assert store.pruned() == (4, reduce(xor, [*pictures, orphan]), 2000)
    assert [json.loads(line).get("phase") for line in out.getvalue().splitlines()] == [None, "browser", None]


def test_the_database_lets_each_function_remove_only_its_kind(store: Store, migrated_db: HubDatabase) -> None:
    session = store.session()
    screen = store.event(session)
    picture = store.event(session, BROWSER)
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as connection:
        for function, removed in (("prune_browser", picture), ("prune_terminal", screen)):
            query = sql.SQL("SELECT pruned_events FROM {}(%s, %s::bigint[], %s)").format(
                sql.Identifier("hub", function)
            )
            row = connection.execute(query, (WG, [screen, picture], store.now())).fetchone()
            assert row == (1,), (function, removed)
    assert store.pruned() == (2, screen ^ picture, 200)
    # the switch of one kind does not let the other through, and the owner is refused without it
    other = store.event(session, BROWSER)
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as connection:
        connection.execute("SELECT set_config('hub.prune', 'session.terminal', false)")
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            connection.execute("DELETE FROM hub.event WHERE scope_seq = %s", (other,))
        connection.execute("SELECT set_config('hub.prune', '', false)")
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            connection.execute("DELETE FROM hub.event WHERE scope_seq = %s", (other,))
    with store.hub.pool.connection() as connection, connection.transaction():
        assert terminal.remove(connection, [(WG, other)], store.now(), BROWSER) == Pruned(1, 100)


def test_the_command_runs_the_phase_only_when_named(
    store: Store, migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]
) -> None:
    session = store.session()
    store.event(session, BROWSER)
    cli.CLOCK[0] = store.hub.clock
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(os, "environ", hub_environ(migrated_db))
            assert main(["storage-cleanup", "--pause-ms", "0"]) == 0
            assert len(store.seqs(session, BROWSER)) == 1
            assert main(["storage-cleanup", "--pause-ms", "0", "--phase", "browser"]) == 0
    finally:
        cli.CLOCK[0] = system_clock
    assert store.seqs(session, BROWSER) == []
    phases = [json.loads(line).get("phase") for line in capsys.readouterr().out.splitlines()]
    assert phases == [None, *cleanup.DEFAULT_PHASES, None, None, "browser", None]
