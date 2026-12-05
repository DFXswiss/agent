"""U-RUN-terminal (KONZEPT E-58, ADR-680): the device records every `write` terminal connection on a session's pane with
the person its signed request acts for - before the VM's `sshd` starts and until it ended -, records no reader, never
leaves an unrecorded writer (a connection it cannot record only watches), and counts an end it could not store as
lasting. Real PostgreSQL; the terminal path is the one of `test_requests.py` (the hub's real relay, `cat` for the
`sshd`)."""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner.terminal import requests as terminal
from agent_runner.terminal import writers

from .test_requests import BODY, KEY, SESSION, SPAWNED, Flow, Wire, cat, client, options, paired

ALICE = "0193000a-0000-7000-8000-00000000000a"
REQUEST = "01930060-0000-7000-8000-000000000201"
"""The request ID of a `FakeFlow` (`..vnc.kit`)."""


class Pool:
    """Connections to the test database, as the daemon's pool hands them out (each its own transaction, committed)."""

    def __init__(self, dsn: str, *, fail_from: int | None = None) -> None:
        self.dsn = dsn
        self.fail_from = fail_from
        self.opened = 0

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        self.opened += 1
        if self.fail_from is not None and self.opened >= self.fail_from:
            raise psycopg.OperationalError("the device's database went away: secret detail")
        async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as conn:
            yield conn


def rows(dsn: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn) as conn:
        return conn.execute(
            "SELECT request_id::text, session_id::text, user_id::text, boot::text, detached_at IS NULL"
            " FROM runner.terminal_writer ORDER BY attached_at, request_id"
        ).fetchall()


def attach(dsn: str, access: str, *, pool: Pool | None = None) -> tuple[Flow, list[list[tuple[Any, ...]]]]:
    """One whole connection of alice with `access` over the real record; the rows the `sshd` saw when it started."""
    seen: list[list[tuple[Any, ...]]] = []

    async def spawn(context: Any, vm: str, argv: Any) -> Any:
        seen.append(rows(dsn))  # what is recorded once the `sshd` starts
        return await cat(context, vm, argv)

    async def main() -> Flow:
        wire = Wire(text=paired(access=access))
        flow = Flow(dict(BODY), user=ALICE)
        flow.context.pool = pool or Pool(dsn)
        flow.context.terminal_options = options(wire, spawn=spawn, writer=writers.held)
        handler = asyncio.ensure_future(terminal.terminal_attach(flow))  # type: ignore[arg-type]
        assert await client(wire, flow, b"x") == b"x"
        await asyncio.wait_for(handler, 10)
        return flow

    return asyncio.run(main()), seen


def test_a_write_connection_is_recorded_before_its_sshd_and_ended_after_it(store_dsn: str) -> None:
    flow, seen = attach(store_dsn, "write")
    assert seen == [[(REQUEST, SESSION, ALICE, writers.BOOT, True)]]  # recorded, open, before the `sshd` ran
    assert rows(store_dsn) == [(REQUEST, SESSION, ALICE, writers.BOOT, False)]  # ended with it
    assert SPAWNED[-1].argv == ["sshd", SESSION, "write", KEY]
    assert flow.responses[-1] == ({"step": "done", "reason": "closed"}, True)
    assert "writer_" not in flow.log()


def test_a_reader_is_not_recorded(store_dsn: str) -> None:
    _flow, seen = attach(store_dsn, "read")
    assert seen == [[]]
    assert rows(store_dsn) == []
    assert SPAWNED[-1].argv == ["sshd", SESSION, "read", KEY]


def test_a_writer_that_cannot_be_recorded_only_watches(store_dsn: str) -> None:
    flow, seen = attach(store_dsn, "write", pool=Pool(store_dsn, fail_from=1))
    assert seen == [[]]
    assert SPAWNED[-1].argv == ["sshd", SESSION, "read", KEY]  # nobody types unrecorded
    assert "runner.terminal writer_unrecorded error=OperationalError" in flow.log()
    assert "secret detail" not in flow.log()


def _flow(pool: Pool) -> Any:
    return SimpleNamespace(id=REQUEST, user=ALICE, context=SimpleNamespace(pool=pool, log=io.StringIO()))


def test_an_end_that_cannot_be_stored_leaves_the_connection_counted(store_dsn: str) -> None:
    flow = _flow(Pool(store_dsn, fail_from=2))

    async def main() -> str:
        async with writers.held(flow, SESSION, "write") as access:
            return access

    assert asyncio.run(main()) == "write"
    assert rows(store_dsn) == [(REQUEST, SESSION, ALICE, writers.BOOT, True)]  # still lasting: more count, never fewer
    log = flow.context.log.getvalue()
    assert "runner.terminal writer_unclosed error=OperationalError" in log
    assert "secret detail" not in log


def test_an_error_of_the_connection_still_ends_its_record(store_dsn: str) -> None:
    flow = _flow(Pool(store_dsn))

    async def main() -> None:
        async with writers.held(flow, SESSION, "write"):
            raise RuntimeError("the tunnel broke")

    with pytest.raises(RuntimeError, match="the tunnel broke"):
        asyncio.run(main())
    assert rows(store_dsn) == [(REQUEST, SESSION, ALICE, writers.BOOT, False)]


def test_a_record_keeps_its_first_row_and_end_and_old_rows_go(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rows of a session this device does not run (any more) go a day after their end; an open row of an earlier
    daemon run ended when this run began (here three days ago); an open row of this run stays."""
    monkeypatch.setattr(writers, "BOOT_AT", datetime.now(UTC) - timedelta(days=3))
    other = "0193000b-0000-7000-8000-00000000000b"
    old_end, old_run, recent = (f"01930061-0000-7000-8000-00000000000{n}" for n in (1, 2, 3))

    async def main() -> None:
        async with await psycopg.AsyncConnection.connect(store_dsn, autocommit=True) as conn:
            await conn.execute(
                "INSERT INTO runner.terminal_writer (request_id, session_id, user_id, boot, attached_at, detached_at)"
                " VALUES (%s, %s, %s, %s, now() - interval '3 days', now() - interval '2 days'),"
                " (%s, %s, %s, gen_random_uuid(), now() - interval '4 days', NULL),"
                " (%s, %s, %s, %s, now() - interval '1 hour', NULL)",
                (old_end, SESSION, ALICE, writers.BOOT, old_run, SESSION, ALICE, recent, SESSION, ALICE, writers.BOOT),
            )
            await writers.attached(conn, request_id=REQUEST, session_id=SESSION, user_id=ALICE)
            await writers.attached(conn, request_id=REQUEST, session_id=SESSION, user_id=other)  # a repeat
            await writers.detached(conn, REQUEST)
            first = await (await conn.execute("SELECT detached_at FROM runner.terminal_writer WHERE request_id = %s",
                                              (REQUEST,))).fetchone()  # fmt: skip
            await writers.detached(conn, REQUEST)
            again = await (await conn.execute("SELECT detached_at FROM runner.terminal_writer WHERE request_id = %s",
                                              (REQUEST,))).fetchone()  # fmt: skip
            assert first == again  # the first end stays

    asyncio.run(main())
    found = {row[0]: row for row in rows(store_dsn)}
    assert set(found) == {REQUEST, recent}  # ended two days ago, and open of a run that ended three days ago: gone
    assert found[REQUEST][2] == ALICE  # the repeat kept the first row
    assert writers.params() == {"boot": writers.BOOT, "boot_at": writers.BOOT_AT}
