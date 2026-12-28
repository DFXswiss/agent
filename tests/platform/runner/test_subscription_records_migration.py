"""The runner migration `20261227183500_subscription_records` (ADR-1882) on real PostgreSQL: every subscription of both
agent programs in one cache and one renewal table, by record ID.

It runs on a store of the release before with every stored shape. No cached login and no pending renewal is lost, the
sealed bytes move as they are, and a store with a renewal that cannot be moved stays as it was."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from agent_runner.store.migrate import MIGRATIONS_DIR, MigrationResult, migrate

STEM = "20261227183500_subscription_records"
FIRST, PROGRAM = "claude_subscription", "openai_subscription"
AT = datetime(2026, 12, 20, 9, tzinfo=UTC)


def _id(number: int) -> str:
    return f"0190f0f0-0000-7000-8000-{number:012d}"


ANNA, BEN, ORG = _id(901), _id(902), _id(903)


def _record(number: int, kind: str, *, ct: str = "sealed") -> dict[str, Any]:
    return {"header": {"id": _id(number), "kind": kind}, "ct": f"{ct}-{number}", "sig": "s"}


def _previous(dsn: str, target: Path) -> None:
    """The store of the release before, empty."""
    target.mkdir()
    for path in MIGRATIONS_DIR.glob("*.sql"):
        if path.stem < STEM:
            shutil.copy(path, target / path.name)
    assert migrate(dsn, target).status == "applied"


def _single(conn: psycopg.Connection[Any], owner: str, record: dict[str, Any], version: int, kind: str = "") -> None:
    conn.execute(
        "INSERT INTO runner.credential_cache (owner_id, kind, version, record) VALUES (%s, %s, %s, %s)",
        (owner, kind or record["header"]["kind"], version, Jsonb(record)),
    )


def _by_id(conn: psycopg.Connection[Any], owner: str, record: dict[str, Any], version: int, *, marked: bool) -> None:
    conn.execute(
        "INSERT INTO runner.subscription_cache (id, owner_id, is_primary, version, record) VALUES (%s, %s, %s, %s, %s)",
        (record["header"]["id"], owner, marked, version, Jsonb(record)),
    )


def _renewal(conn: psycopg.Connection[Any], table: str, owner: str, number: int, base: int) -> dict[str, Any]:
    """A pending renewal in the table of the release before; its sealed next version."""
    kind = FIRST if table == "subscription_renewal" else PROGRAM
    sealed = _record(number, kind, ct=f"{table}-{base}")
    key, value = ("kind", kind) if table == "credential_renewal" else ("id", _id(number))
    conn.execute(
        f"INSERT INTO runner.{table} (owner_id, {key}, base_version, base_record, record, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (owner, value, base, Jsonb(_record(number, kind)), Jsonb(sealed), AT),
    )
    return sealed


def test_every_cached_login_and_every_pending_renewal_moves(runner_dsn: str, tmp_path: Path) -> None:
    _previous(runner_dsn, tmp_path / "previous")
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        # a person's first-program login in both places, the one by ID older; a further one; a mailbox beside them
        _single(conn, ANNA, _record(1, FIRST, ct="newer"), 4)
        _by_id(conn, ANNA, _record(1, FIRST, ct="older"), 3, marked=True)
        _by_id(conn, ANNA, _record(2, FIRST), 2, marked=False)
        _single(conn, ANNA, _record(8, "mailbox"), 1)
        # a person's login of the second program, and one known by ID alone
        _single(conn, ANNA, _record(3, PROGRAM), 7)
        _by_id(conn, BEN, _record(4, FIRST), 1, marked=True)
        # an organization's records of the second program
        _single(conn, ORG, _record(5, PROGRAM), 2)
        _by_id(conn, ORG, _record(6, PROGRAM), 1, marked=False)
        moved = {
            2: (ANNA, FIRST, _renewal(conn, "subscription_renewal", ANNA, 2, 2)),
            3: (ANNA, PROGRAM, _renewal(conn, "credential_renewal", ANNA, 3, 7)),
            6: (ORG, PROGRAM, _renewal(conn, "program_renewal", ORG, 6, 1)),
        }
        # one record in both tables: it was the organization's marked one and is not any more; the newer version stays
        _renewal(conn, "program_renewal", ORG, 5, 1)
        moved[5] = (ORG, PROGRAM, _renewal(conn, "credential_renewal", ORG, 5, 2))
    assert migrate(runner_dsn).status == "applied"
    with psycopg.connect(runner_dsn) as conn:
        cached = conn.execute(
            "SELECT id::text, owner_id::text, version, record->>'ct' FROM runner.subscription_cache ORDER BY id"
        ).fetchall()
        assert cached == [
            (_id(1), ANNA, 4, "newer-1"),
            (_id(2), ANNA, 2, "sealed-2"),
            (_id(3), ANNA, 7, "sealed-3"),
            (_id(4), BEN, 1, "sealed-4"),
            (_id(5), ORG, 2, "sealed-5"),
            (_id(6), ORG, 1, "sealed-6"),
        ]
        named = conn.execute("SELECT owner_id::text, kind, id::text FROM runner.own_order ORDER BY id").fetchall()
        assert named == [
            (ANNA, FIRST, _id(1)),
            (ANNA, PROGRAM, _id(3)),
            (BEN, FIRST, _id(4)),
            (ORG, PROGRAM, _id(5)),
        ]
        assert conn.execute("SELECT kind FROM runner.credential_cache").fetchall() == [("mailbox",)]
        pending = conn.execute(
            "SELECT id::text, owner_id::text, kind, base_record, record, created_at FROM runner.subscription_renewal"
            " ORDER BY id"
        ).fetchall()
        assert pending == [
            (_id(number), owner, kind, _record(number, kind), sealed, AT)
            for number, (owner, kind, sealed) in sorted(moved.items())
        ]


def test_the_gateway_of_a_live_session_names_the_subscription_it_holds(runner_dsn: str, tmp_path: Path) -> None:
    """The first program's holder names its record from now on, as the second program's does: the first renewal after
    the update finds the same holder, and the deletion of another subscription of the owner withdraws nothing."""
    owner = f"owner:{ANNA}"
    rows = [
        (owner, "subscription", "claude-code", f"{owner}:{_id(1)}"),
        (owner, "api_key", "claude-code", owner),
        (owner, "subscription", "codex-app-server", owner),
        (f"owner:{BEN}", "subscription", "claude-code", f"owner:{BEN}"),  # this device caches none of theirs
        ("entry:sub-x", "subscription", "claude-code", "entry:sub-x"),
        (None, None, "claude-code", None),
    ]
    _previous(runner_dsn, tmp_path / "previous")
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        _single(conn, ANNA, _record(1, FIRST), 4)
        for number, (holder, access, program, _expected) in enumerate(rows, start=11):
            conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, depth, state, created_at, held_holder,"
                " held_access, agent_program) VALUES (%s, %s, %s, %s, 0, 'working', %s, %s, %s, %s)",
                (_id(number), _id(700), ORG, _id(701), AT, holder, access, program),
            )
    assert migrate(runner_dsn).status == "applied"
    with psycopg.connect(runner_dsn) as conn:
        kept = conn.execute("SELECT held_holder FROM runner.session ORDER BY id").fetchall()
    assert kept == [(expected,) for *_before, expected in rows]


def test_a_renewal_that_cannot_be_moved_leaves_the_store_as_it_was(runner_dsn: str, tmp_path: Path) -> None:
    _previous(runner_dsn, tmp_path / "previous")
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        _single(conn, ANNA, _record(3, PROGRAM), 7)
        conn.execute(
            "INSERT INTO runner.credential_renewal (owner_id, kind, base_version, base_record, record)"
            " VALUES (%s, %s, 7, '{}', '{}')",
            (ANNA, PROGRAM),
        )
    assert migrate(runner_dsn) == MigrationResult("failed", step=STEM)
    with psycopg.connect(runner_dsn) as conn:
        assert conn.execute("SELECT count(*) FROM runner.credential_renewal").fetchone() == (1,)
        assert conn.execute("SELECT version FROM runner.credential_cache").fetchall() == [(7,)]
        assert conn.execute("SELECT to_regclass('runner.own_order')").fetchone() == (None,)
