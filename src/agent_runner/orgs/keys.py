"""Scope-key store of the runner (02-data-model.md section 4 `scope_key`, 04-crypto.md section 2, ADR-022).

A scope key (`org`, `wg` or `cred`, one per epoch) is kept in `runner.scope_key` only sealed with the storage key
(`crypto.storage.seal_local`, purpose `scope_key`, context `<scope>:<scope_id>:<epoch>`), so a row moved to another
scope or epoch does not open. Keys are opened only into memory, for the duration of one use.

`source` is `wrap` (an unwrapped key wrap, reconcile step 3), `former_agent` (a `CK` wrap a former agent of the owner
made, kept only for an epoch not above the newest one the device holds from any other source, `newest_held`; a key
above it, stored before this bound applied or after the bound dropped, is deleted, `drop_former_above`: it opens
records, nothing new is sealed under it, ADR-082 section 9.5; the bound is read again where such a key is stored,
`within_bound`), `package` (an invitation package, org
devices, RUN-06) or `platform` (ADR-470: the platform key itself, scope `platform` with the nil scope ID, or a user's
`CK` that came sealed for the platform key; platform devices only). Such a `CK` keeps the platform device that sealed
it and the `seq` of that device's certification (`wrapped_by`, `wrapper_seq`), so the device can drop it once that
certification is no longer valid (`drop_platform_creds`, which then also applies `drop_former_above`). A stored key
never changes: storing the same slot again is a no-op, so a repeated reconcile is idempotent. The one exception is a
key of source `former_agent`: it holds its slot only until a key of that slot comes from any other source, which
replaces it (the owner's own wrap of that epoch, or the user's `CK` through the platform key). The device does not
rely on the hub keeping one wrap per slot and recipient: when a hub serves another source's key of the slot next to
the former agent's wrap, that key is stored.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from agent_runner.crypto.storage import open_local, scope_key_context, seal_local

FORMER_AGENT = "former_agent"
PLATFORM = "platform"
SOURCES = frozenset({"package", "wrap", FORMER_AGENT, PLATFORM})
Slot = tuple[str, str, int]
"""`(scope, scope_id, epoch)`."""


async def store_scope_key(
    conn: AsyncConnection[Any],
    storage_key: bytes,
    slot: Slot,
    key: bytes,
    *,
    source: str,
    wrapper: tuple[str, int] | None = None,
) -> bool:
    """Seal and store one scope key; True when it was new or replaced a key of source `FORMER_AGENT` (as a key of any
    other source does), False when the slot already held a key. `wrapper` is the platform device that sealed a user's
    `CK` for the platform key and the `seq` of its certification (source `platform`, scope `cred` only)."""
    scope, scope_id, epoch = slot
    if source not in SOURCES:
        raise ValueError(f"unknown scope-key source: {source!r}")
    blob = seal_local(storage_key, "scope_key", scope_key_context(scope, scope_id, epoch), key)
    by, by_seq = (None, None) if wrapper is None else wrapper
    cur = await conn.execute(
        "INSERT INTO runner.scope_key (scope, scope_id, epoch, key_ct, source, wrapped_by, wrapper_seq)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (scope, scope_id, epoch) DO UPDATE SET"
        " key_ct = EXCLUDED.key_ct, source = EXCLUDED.source, wrapped_by = EXCLUDED.wrapped_by,"
        " wrapper_seq = EXCLUDED.wrapper_seq WHERE runner.scope_key.source = %s AND EXCLUDED.source <> %s",
        (scope, scope_id, epoch, blob, source, by, by_seq, FORMER_AGENT, FORMER_AGENT),
    )
    return cur.rowcount == 1


async def platform_cred_wrappers(conn: AsyncConnection[Any]) -> dict[Slot, int]:
    """`slot -> seq of the wrapper's certification` of every user's `CK` this device took through the platform key."""
    cur = await conn.execute(
        "SELECT scope, scope_id::text, epoch, wrapper_seq FROM runner.scope_key"
        " WHERE scope = 'cred' AND source = %s AND wrapper_seq IS NOT NULL",
        (PLATFORM,),
    )
    return {(str(scope), str(owner), int(epoch)): int(seq) for scope, owner, epoch, seq in await cur.fetchall()}


async def drop_platform_creds(conn: AsyncConnection[Any], slots: list[Slot]) -> None:
    """Delete those `CK` taken through the platform key (their wrapper's certification is no longer valid), and then
    every key of source `FORMER_AGENT` above the lowered bound (`drop_former_above`)."""
    for scope, scope_id, epoch in slots:
        await conn.execute(
            "DELETE FROM runner.scope_key WHERE scope = %s AND scope_id = %s AND epoch = %s AND source = %s",
            (scope, scope_id, epoch, PLATFORM),
        )
    await drop_former_above(conn)


async def drop_former_above(conn: AsyncConnection[Any]) -> set[Slot]:
    """Delete every key of source `FORMER_AGENT` whose epoch is above the newest one the device holds for its scope ID
    from any other source (`newest_held`; all of them when there is none): such a key was stored before the bound
    applied, or the bound dropped since (`drop_platform_creds`). Returns the deleted slots."""
    cur = await conn.execute(
        "DELETE FROM runner.scope_key AS k WHERE k.source = %s AND NOT EXISTS (SELECT 1 FROM runner.scope_key AS o"
        " WHERE o.scope = k.scope AND o.scope_id = k.scope_id AND o.source <> %s AND o.epoch > k.epoch)"
        " RETURNING k.scope, k.scope_id::text, k.epoch",
        (FORMER_AGENT, FORMER_AGENT),
    )
    return {(str(scope), str(scope_id), int(epoch)) for scope, scope_id, epoch in await cur.fetchall()}


async def load_scope_key(
    conn: AsyncConnection[Any], storage_key: bytes, scope: str, scope_id: str, epoch: int
) -> bytes | None:
    """The opened key of one slot, None when the device holds no key for it (`decrypt_failed` for a bad row)."""
    cur = await conn.execute(
        "SELECT key_ct FROM runner.scope_key WHERE scope = %s AND scope_id = %s AND epoch = %s",
        (scope, scope_id, epoch),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return open_local(storage_key, "scope_key", scope_key_context(scope, scope_id, epoch), bytes(row[0]))


async def within_bound(conn: AsyncConnection[Any], slot: Slot) -> bool:
    """Whether a key of source `FORMER_AGENT` for `slot` is within its bound now: the device holds a key of the same
    scope ID from another source at an epoch not below it. The key found is locked (`FOR SHARE`) until the transaction
    ends, so `drop_platform_creds` in another transaction either waits for the key stored in this one (and its
    `drop_former_above` sees it) or has lowered the bound before this reads it."""
    scope, scope_id, epoch = slot
    cur = await conn.execute(
        "SELECT 1 FROM runner.scope_key WHERE scope = %s AND scope_id = %s AND source <> %s AND epoch >= %s"
        " LIMIT 1 FOR SHARE",
        (scope, scope_id, FORMER_AGENT, epoch),
    )
    return await cur.fetchone() is not None


async def newest_held(conn: AsyncConnection[Any], scope: str) -> dict[str, int]:
    """Scope ID -> the newest epoch of `scope` the device holds from a source other than `FORMER_AGENT` (the epochs it
    may seal under)."""
    cur = await conn.execute(
        "SELECT scope_id::text, max(epoch) FROM runner.scope_key WHERE scope = %s AND source <> %s GROUP BY scope_id",
        (scope, FORMER_AGENT),
    )
    return {str(scope_id): int(epoch) for scope_id, epoch in await cur.fetchall()}


async def held_slots(conn: AsyncConnection[Any], *, source: str | None = None) -> set[Slot]:
    """Every slot the device holds a key for (the keys stay sealed); with `source` only the slots of that source."""
    cur = await conn.execute(
        "SELECT scope, scope_id::text, epoch FROM runner.scope_key WHERE %s::text IS NULL OR source = %s",
        (source, source),
    )
    return {(str(scope), str(scope_id), int(epoch)) for scope, scope_id, epoch in await cur.fetchall()}
