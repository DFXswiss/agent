"""U-HUB-ghmirror (timing, ADR-1191): every statement of the owner mapping (ADR-2032 S3b, `agent_hub.ghmirror.owners`)
stays within 100 ms on each single call, on a real PostgreSQL, with `MAPPINGS` rows of `hub.gh_owner_map` of which
every `OPEN_EVERY`th is open - far more GitHub owners than the platform's organizations will ever map. Each statement
reads its row by the partial unique index `gh_owner_map_open` or by the primary key (asserted from its plan). Each
call of `CONFIRM` and `END`, the untimed first one as well, takes an open row of its own and updates exactly that row,
so every timed call writes the row and its history row (`hub.keep_row`) as a confirmation and an end do.

The timed test runs only in a measuring run of the response times (ADR-3753). The plans and the one row each statement
updates are judged in every test run by `test_every_statement_of_the_owner_mapping_reads_its_row_by_its_index`, on
`SMALL` rows and without a clock."""

from __future__ import annotations

import time
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.ghmirror import owners
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.quiet import quiet

BOUND = 0.100
CALLS = 20
MAPPINGS = 100_000
OPEN_EVERY = 10
"""Every owner has `OPEN_EVERY` rows, its first open and the others ended."""
SMALL = 2_000
ORG = UUID("01a2a000-0000-7000-8000-0000000000d0")
USER = UUID("01a2a000-0000-7000-8000-0000000000d1")
NOW = FIXED_NOW


def _seed(owner: psycopg.Connection[Any], mappings: int) -> None:
    owners_open = mappings // OPEN_EVERY
    owner.execute(
        "INSERT INTO hub.gh_owner_map (id, owner, org_id, requested_by, requested_at, ended_by, ended_at)"
        " SELECT gen_random_uuid(), 'owner-' || ((n - 1) %% %s), %s, %s, %s,"
        " CASE WHEN n <= %s THEN NULL ELSE %s::uuid END, CASE WHEN n <= %s THEN NULL ELSE %s END"
        " FROM generate_series(1, %s) n",
        (owners_open, ORG, USER, NOW, owners_open, USER, owners_open, NOW, mappings),
    )  # each owner's first row open, its other rows ended
    owner.execute("ANALYZE hub.gh_owner_map")


def _plan(connection: psycopg.Connection[Any], statement: str, params: Any) -> str:
    rows = connection.execute("EXPLAIN " + statement, params).fetchall()
    return " ".join(str(row[0]) for row in rows)


def _each_call(label: str, call: Any) -> None:
    call()
    for index in range(CALLS):
        started = time.perf_counter()
        call()
        took = time.perf_counter() - started
        assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"


def _open_ids(connection: psycopg.Connection[Any], first: int) -> list[Any]:
    """The open rows of the owners `owner-<first>` to `owner-<first + CALLS>`: one for each call of `_each_call`."""
    found = [
        connection.execute(owners.OPEN.replace(" FOR UPDATE", ""), (f"owner-{number}",)).fetchone()
        for number in range(first, first + CALLS + 1)
    ]
    assert all(row is not None for row in found)
    return [row[0] for row in found if row is not None]


def _updates_one(connection: psycopg.Connection[Any], statement: str, row_id: Any) -> None:
    """`statement` (`CONFIRM` or `END`) on the open row `row_id`: it updates exactly that row."""
    assert connection.execute(statement, (USER, NOW, row_id)).rowcount == 1


KNOWN = "owner-0"
"""An owner with one open row and `OPEN_EVERY` - 1 ended ones."""


def _plans(connection: psycopg.Connection[Any]) -> None:
    """Every statement of the mapping reads its row by the index of the open rows or by the primary key."""
    open_row = connection.execute(owners.OPEN.replace(" FOR UPDATE", ""), (KNOWN,)).fetchone()
    assert open_row is not None
    assert "gh_owner_map_open" in _plan(connection, owners.OPEN, (KNOWN,))
    assert "gh_owner_map_open" in _plan(connection, owners.INSERT, (UUID(int=1), "new-owner", ORG, USER, NOW))
    for statement in (owners.CONFIRM, owners.END):
        assert "gh_owner_map_pkey" in _plan(connection, statement, (USER, NOW, open_row[0]))
    assert set(owners.STATEMENTS) == {owners.OPEN, owners.INSERT, owners.CONFIRM, owners.END}


def test_every_statement_of_the_owner_mapping_reads_its_row_by_its_index(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """The plan of every statement of the owner mapping names its index, and a confirmation and an end update exactly
    the row they name. Sequential scans are switched off, so the small table is read whole only where no index serves
    the statement."""
    _seed(owner, SMALL)
    writer.execute("SET enable_seqscan = off")
    _plans(writer)
    confirmed, ended = _open_ids(writer, 1)[:2]
    with writer.transaction(force_rollback=True):
        _updates_one(writer, owners.CONFIRM, confirmed)
        _updates_one(writer, owners.END, ended)


@pytest.mark.timing
def test_every_statement_of_the_owner_mapping_stays_within_100_ms(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _seed(owner, MAPPINGS)
    quiet(migrated_db, "hub.gh_owner_map")
    _plans(writer)
    with writer.transaction(force_rollback=True):
        _each_call("owners.OPEN", lambda: writer.execute(owners.OPEN, (KNOWN,)).fetchone())
        counter = iter(range(2, 10_000))
        _each_call(
            "owners.INSERT",
            lambda: writer.execute(
                owners.INSERT, (UUID(int=next(counter)), f"new-owner-{next(counter)}", ORG, USER, NOW)
            ).fetchone(),
        )
        confirming = iter(_open_ids(writer, 1))  # owner-1 to owner-21, each open and not confirmed
        _each_call("owners.CONFIRM", lambda: _updates_one(writer, owners.CONFIRM, next(confirming)))
        ending = iter(_open_ids(writer, CALLS + 2))  # owner-22 to owner-42, each open
        _each_call("owners.END", lambda: _updates_one(writer, owners.END, next(ending)))
