"""U-HUB-ghmirror (timing, ADR-1191): every statement of the owner mapping (ADR-2032 S3b, `agent_hub.ghmirror.owners`)
stays within 100 ms on each single call, on a real PostgreSQL, with `MAPPINGS` rows of `hub.gh_owner_map` of which
every `OPEN_EVERY`th is open - far more GitHub owners than the platform's organizations will ever map. Each statement
reads its row by the partial unique index `gh_owner_map_open` or by the primary key (asserted from its plan). Each
call of `CONFIRM` and `END`, the untimed first one as well, takes an open row of its own and updates exactly that row,
so every timed call writes the row and its history row (`hub.keep_row`) as a confirmation and an end do."""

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
OWNERS = MAPPINGS // OPEN_EVERY
"""Owners with an open row each; every owner has `OPEN_EVERY` rows, the others ended."""
ORG = UUID("01a2a000-0000-7000-8000-0000000000d0")
USER = UUID("01a2a000-0000-7000-8000-0000000000d1")
NOW = FIXED_NOW


def _seed(owner: psycopg.Connection[Any]) -> None:
    owner.execute(
        "INSERT INTO hub.gh_owner_map (id, owner, org_id, requested_by, requested_at, ended_by, ended_at)"
        " SELECT gen_random_uuid(), 'owner-' || ((n - 1) %% %s), %s, %s, %s,"
        " CASE WHEN n <= %s THEN NULL ELSE %s::uuid END, CASE WHEN n <= %s THEN NULL ELSE %s END"
        " FROM generate_series(1, %s) n",
        (OWNERS, ORG, USER, NOW, OWNERS, USER, OWNERS, NOW, MAPPINGS),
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


@pytest.mark.timing
def test_every_statement_of_the_owner_mapping_stays_within_100_ms(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _seed(owner)
    quiet(migrated_db, "hub.gh_owner_map")
    known = "owner-0"  # one open row and OPEN_EVERY - 1 ended ones
    open_row = writer.execute(owners.OPEN.replace(" FOR UPDATE", ""), (known,)).fetchone()
    assert open_row is not None
    assert "gh_owner_map_open" in _plan(writer, owners.OPEN, (known,))
    assert "gh_owner_map_open" in _plan(writer, owners.INSERT, (UUID(int=1), "new-owner", ORG, USER, NOW))
    for statement in (owners.CONFIRM, owners.END):
        assert "gh_owner_map_pkey" in _plan(writer, statement, (USER, NOW, open_row[0]))
    assert set(owners.STATEMENTS) == {owners.OPEN, owners.INSERT, owners.CONFIRM, owners.END}
    with writer.transaction(force_rollback=True):
        _each_call("owners.OPEN", lambda: writer.execute(owners.OPEN, (known,)).fetchone())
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
