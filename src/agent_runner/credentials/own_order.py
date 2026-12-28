"""The record a form without an ID means for an owner and a subscription kind (ADR-1882; 02-data-model.md section 4
`own_order`).

Every subscription of both agent programs is one row of `runner.subscription_cache` by its record ID
(`subscriptions.py`); none is a primary one. Two forms name an owner and a kind and no record: the endpoints
`/v1/device/credentials/{owner}/{kind}`, and an order of the source `own` of a hub before `subscriptions.api` 11.
`runner.own_order` keeps which record they mean, as the hub answered last. `cache.py` reads and writes the
subscription kinds through this module alone, so its rules - verification, no rollback, purges - hold for them as for
every other kind.

Each function works on the caller's connection and opens no transaction."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_runner.subscription_kinds import SUBSCRIPTION_KINDS

KINDS = SUBSCRIPTION_KINDS
"""Every registered subscription kind (ADR-3383)."""


async def cached(conn: AsyncConnection[Any], owner: str, kind: str) -> tuple[int, dict[str, Any]] | None:
    """`(version, record)` of the record the form without an ID means."""
    cur = await conn.execute(
        "SELECT s.version, s.record FROM runner.own_order o JOIN runner.subscription_cache s ON s.id = o.id"
        " WHERE o.owner_id = %s AND o.kind = %s",
        (owner, kind),
    )
    row = await cur.fetchone()
    return None if row is None else (int(row[0]), cast(dict[str, Any], row[1]))


async def version_of(conn: AsyncConnection[Any], record_id: str) -> int | None:
    """The version this device caches the record in, whoever it is cached for, its row held `FOR UPDATE`."""
    cur = await conn.execute("SELECT version FROM runner.subscription_cache WHERE id = %s FOR UPDATE", (record_id,))
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def named(conn: AsyncConnection[Any], owner: str, kind: str) -> str | None:
    """The ID of that record, None when none is cached."""
    cur = await conn.execute("SELECT id::text FROM runner.own_order WHERE owner_id = %s AND kind = %s", (owner, kind))
    row = await cur.fetchone()
    return None if row is None else str(row[0])


async def former_owner(conn: AsyncConnection[Any], owner: str, record_id: str) -> str | None:
    """The owner this device caches the record for when that is not `owner`: the record moved."""
    cur = await conn.execute(
        "SELECT owner_id::text FROM runner.subscription_cache WHERE id = %s AND owner_id <> %s", (record_id, owner)
    )
    row = await cur.fetchone()
    return None if row is None else str(row[0])


async def keep(conn: AsyncConnection[Any], owner: str, record_id: str, version: int, record: Mapping[str, Any]) -> None:
    """Cache the record under its ID; a newer cached version stays."""
    await conn.execute(
        "INSERT INTO runner.subscription_cache (id, owner_id, version, record) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (id) DO UPDATE SET owner_id = EXCLUDED.owner_id, version = EXCLUDED.version,"
        " record = EXCLUDED.record WHERE runner.subscription_cache.version <= EXCLUDED.version",
        (record_id, owner, version, Jsonb(dict(record))),
    )


async def point(conn: AsyncConnection[Any], owner: str, kind: str, record_id: str) -> None:
    """The form without an ID means `record_id` from now on, when this device caches it for that owner."""
    await conn.execute(
        "DELETE FROM runner.own_order o USING runner.subscription_cache s WHERE o.id = %s AND s.id = o.id"
        " AND s.owner_id = %s AND (o.owner_id, o.kind) IS DISTINCT FROM (s.owner_id, %s)",
        (record_id, owner, kind),
    )
    await conn.execute(
        "INSERT INTO runner.own_order (owner_id, kind, id)"
        " SELECT owner_id, %s, id FROM runner.subscription_cache WHERE id = %s AND owner_id = %s"
        " ON CONFLICT (owner_id, kind) DO UPDATE SET id = EXCLUDED.id",
        (kind, record_id, owner),
    )


async def release(conn: AsyncConnection[Any], record_id: str) -> None:
    """No form without an ID means the record any more; it stays cached."""
    await conn.execute("DELETE FROM runner.own_order WHERE id = %s", (record_id,))


async def store(conn: AsyncConnection[Any], owner: str, kind: str, version: int, record: Mapping[str, Any]) -> None:
    """Cache the record the hub gave or took for the form without an ID."""
    record_id = str(record["header"]["id"])
    await keep(conn, owner, record_id, version, record)
    await point(conn, owner, kind, record_id)


async def delete(conn: AsyncConnection[Any], owner: str, kind: str, *, but: str | None = None) -> str | None:
    """Delete the record the form without an ID means (unless it is `but`): its ID, None when none was deleted."""
    cur = await conn.execute(
        "DELETE FROM runner.subscription_cache s USING runner.own_order o WHERE o.id = s.id AND o.owner_id = %s"
        " AND o.kind = %s AND o.id::text IS DISTINCT FROM %s RETURNING s.id::text",
        (owner, kind, but),
    )
    row = await cur.fetchone()
    return None if row is None else str(row[0])
