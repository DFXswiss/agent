"""U-RUN-inbox / orgs: the scope-key store sealed with the storage key (`agent_runner.orgs.keys`)."""

from __future__ import annotations

import asyncio

import pytest

from agent_runner.crypto.errors import CryptoError
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import (
    FORMER_AGENT,
    PLATFORM,
    drop_former_above,
    drop_platform_creds,
    held_slots,
    load_scope_key,
    store_scope_key,
    within_bound,
)

from ..reconcile.rig import Rig, pid


def test_store_load_and_list(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env() as env, session(env.pool) as conn:
            key, wg = bytes(range(32)), pid("wg")
            sk = env.sync.storage_key
            assert await load_scope_key(conn, sk, "wg", wg, 1) is None
            assert await store_scope_key(conn, sk, ("wg", wg, 1), key, source="wrap") is True
            assert await store_scope_key(conn, sk, ("wg", wg, 1), bytes(32), source="package") is False
            assert await load_scope_key(conn, sk, "wg", wg, 1) == key
            assert await held_slots(conn) == {("wg", wg, 1)}
            rows = await env.rows("SELECT key_ct, source FROM runner.scope_key")
            assert key not in bytes(rows[0][0])
            assert rows[0][1] == "wrap"
            with pytest.raises(ValueError, match="source"):
                await store_scope_key(conn, sk, ("wg", wg, 2), key, source="guess")
            await conn.execute("UPDATE runner.scope_key SET epoch = 2")
            with pytest.raises(CryptoError, match="decrypt_failed"):
                await load_scope_key(conn, sk, "wg", wg, 2)

    asyncio.run(body())


def test_a_former_agents_key_holds_its_slot_until_a_key_of_another_source_comes(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env() as env, session(env.pool) as conn:
            owner, sk = pid("alice"), env.sync.storage_key
            slot = ("cred", owner, 2)
            assert await store_scope_key(conn, sk, slot, bytes(32), source=FORMER_AGENT) is True
            assert await store_scope_key(conn, sk, slot, bytes([1] * 32), source=FORMER_AGENT) is False
            assert await held_slots(conn, source=FORMER_AGENT) == {slot}
            assert await store_scope_key(conn, sk, slot, bytes([2] * 32), source="wrap") is True
            assert await load_scope_key(conn, sk, "cred", owner, 2) == bytes([2] * 32)
            assert await store_scope_key(conn, sk, slot, bytes([3] * 32), source=FORMER_AGENT) is False
            assert await store_scope_key(conn, sk, slot, bytes([4] * 32), source="package") is False
            assert await load_scope_key(conn, sk, "cred", owner, 2) == bytes([2] * 32)
            assert await held_slots(conn, source=FORMER_AGENT) == set()
            assert await held_slots(conn) == {slot}

    asyncio.run(body())


def test_a_former_agents_key_above_the_newest_epoch_of_another_source_is_dropped(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env() as env, session(env.pool) as conn:
            alice, bob, carol, sk = pid("alice"), pid("bob"), pid("carol"), env.sync.storage_key
            for slot, source in [
                (("cred", alice, 3), "wrap"),
                (("cred", alice, 2), FORMER_AGENT),  # below the newest epoch of another source: kept
                (("cred", alice, 4), FORMER_AGENT),  # above it
                (("cred", bob, 1), FORMER_AGENT),  # no epoch of another source
                (("cred", carol, 5), PLATFORM),
                (("cred", carol, 4), FORMER_AGENT),
            ]:
                assert await store_scope_key(conn, sk, slot, bytes(32), source=source) is True
            assert await drop_former_above(conn) == {("cred", alice, 4), ("cred", bob, 1)}
            assert await drop_former_above(conn) == set()
            assert await held_slots(conn, source=FORMER_AGENT) == {("cred", alice, 2), ("cred", carol, 4)}
            # dropping carol's key from the platform key lowers her bound: her former agent's key goes with it
            await drop_platform_creds(conn, [("cred", carol, 5)])
            assert await held_slots(conn) == {("cred", alice, 2), ("cred", alice, 3)}

    asyncio.run(body())


def test_the_bound_of_a_former_agents_key_is_read_where_it_is_stored(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env() as env, session(env.pool) as conn:
            alice, bob, sk = pid("alice"), pid("bob"), env.sync.storage_key
            assert await within_bound(conn, ("cred", alice, 1)) is False  # no key of another source
            await store_scope_key(conn, sk, ("cred", alice, 3), bytes(32), source=PLATFORM)
            await store_scope_key(conn, sk, ("cred", bob, 9), bytes(32), source="wrap")
            await store_scope_key(conn, sk, ("cred", alice, 7), bytes(32), source=FORMER_AGENT)
            bounds = [await within_bound(conn, ("cred", alice, epoch)) for epoch in (2, 3, 4)]
            assert bounds == [True, True, False]  # neither bob's key nor a former agent's key raises alice's bound
            await drop_platform_creds(conn, [("cred", alice, 3)])
            assert await within_bound(conn, ("cred", alice, 2)) is False

    asyncio.run(body())
