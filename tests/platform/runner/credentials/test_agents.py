"""U-RUN-credentials: credential records and `CK` wraps of the owner's agents (ADR-082 sections 9.5 and 9.14): a record
of the owner's active agent verifies; a record of a former agent of the owner (removed or replaced) is refused like
anybody else's until the owner's client re-signs it, so no session is offered what the owner's readers call
unverifiable; a `CK` wrap of a former agent still opens for an epoch not above the newest one the owner's readers gave
the device, but the device never seals a new record under an epoch only a former agent wrapped, and a former agent's
wrap of a newer epoch is refused and keeps no slot."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest

from agent_runner.catchup import plan
from agent_runner.credentials import cache
from agent_runner.credentials.cache import RecordRefused
from agent_runner.crypto.log import vectors as v
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import FORMER_AGENT, held_slots, store_scope_key
from agent_runner.reconcile import wraps

from ..reconcile.rig import World, wrap_for
from .kit import ALICE, Env, github_body, kit_env, make_record, pid, world_with_users


def agent_world(step: Callable[[v.LogBuilder], object] = lambda log: None) -> World:
    """`world_with_users` with alice's agent `bot` (generation 1) in org `a`, then `step`."""
    world = world_with_users()
    log = world.orgs[pid("a/org")].log
    log.agent_add("alice", "bot", "alice", 1)
    step(log)
    return world


async def held(env: Env) -> list[tuple[int, str]]:
    """`(epoch, source)` of every `CK` of alice the device holds."""
    return [
        (int(epoch), str(source))
        for epoch, source in await env.rows(
            "SELECT epoch, source FROM runner.scope_key WHERE scope = 'cred' AND scope_id = %s ORDER BY epoch", ALICE
        )
    ]


def test_a_record_of_the_owners_active_agent_verifies_with_the_agents_key(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        env.hub.records[(ALICE, "github")] = make_record(github_body(), author="bot")
        await env.add_ck()
        async with cache.opened(env.context, ALICE, "github") as opened:
            assert opened["login"] == "octo-user"

    async def main() -> None:
        async with kit_env(store_dsn, agent_world()) as env:
            await body(env)

    asyncio.run(main())


@pytest.mark.parametrize(
    "step",
    [
        lambda log: log.add("remove", "alice", subject=pid("bot")),
        lambda log: log.agent_add("alice", "bot2", "alice", 2),
    ],
    ids=["removed", "replaced"],
)
def test_a_record_of_a_former_agent_of_the_owner_is_refused_until_it_is_re_signed(
    store_dsn: str, step: Callable[[v.LogBuilder], object]
) -> None:
    """An agent that wrote a record before it was removed or replaced: the record is refused - never cached, never
    used for a session - until the owner's client re-signs it (ADR-082 section 9.14)."""

    async def main() -> None:
        async with kit_env(store_dsn, agent_world(step)) as env:
            env.hub.records[(ALICE, "github")] = make_record(github_body(), author="bot")
            await env.add_ck()
            with pytest.raises(RecordRefused) as refused:
                await cache.fetch(env.context, ALICE, "github")
            assert refused.value.code == "wrap_unauthorized"
            # the owner re-signed it: it opens
            env.hub.records[(ALICE, "github")] = make_record(github_body(), author="alice", version=2)
            async with cache.opened(env.context, ALICE, "github") as opened:
                assert opened["login"] == "octo-user"
            # an author the verified logs do not know stays refused
            env.hub.records[(ALICE, "github")] = make_record(github_body(), author="bot5", version=3)
            with pytest.raises(RecordRefused) as refused:
                await cache.fetch(env.context, ALICE, "github")
            assert refused.value.code == "wrap_unauthorized"

    asyncio.run(main())


def test_a_ck_wrap_of_a_former_agent_opens_but_is_never_sealed_under(store_dsn: str) -> None:
    def removed(log: v.LogBuilder) -> None:
        log.add("remove", "alice", subject=pid("bot"))
        log.invite_user("alice", "bob5", wgs={})
        log.accept("bob5")
        log.agent_add("bob5", "bot5", "bob5", 1)

    world = agent_world(removed)
    forged = {**wrap_for("zed", "cred", ALICE, 2), "wrapped_by": pid("bot")}
    world.wraps += [
        wrap_for("alice", "cred", ALICE, 1),
        wrap_for("bot", "cred", ALICE, 2),  # the former agent rotated before it was removed
        wrap_for("alice", "cred", ALICE, 3),  # the owner rotated after the removal
        forged,  # a signature that is not the former agent's
        wrap_for("bob", "cred", ALICE, 4),  # a stranger
        wrap_for("bot5", "cred", ALICE, 5),  # the agent of another user
        wrap_for("bot", "cred", ALICE, 6),  # the former agent, above every epoch the owner's readers gave
    ]

    async def main() -> None:
        async with kit_env(store_dsn, world) as env:
            # epoch 2 came before the owner's epoch 3 in the same answer: judged again after it, kept, not audited
            assert await held(env) == [(1, "wrap"), (2, "former_agent"), (3, "wrap")]
            assert await cache.newest_epoch(env.context, ALICE) == 3
            assert await cache.newest_epoch(env.context, pid("bob")) is None
            codes = sorted(a["detail"]["code"] for a in await env.audits())
            assert codes == ["signature_invalid", *["wrap_unauthorized"] * 3]

    asyncio.run(main())


def test_a_ck_wrap_of_a_former_agent_above_the_readers_epochs_is_refused_and_keeps_no_slot(store_dsn: str) -> None:
    """A former agent's wrap of an epoch the owner's readers have not given the device (here none yet): refused, so the
    record of that epoch does not open with its key, and the owner's own wrap of that epoch is stored when it comes; a
    refused wrap of an older epoch is judged again once the owner's newer epoch is held, in a later run, and its key
    gives the slot up to the owner's own wrap of that epoch."""
    world = agent_world(lambda log: log.add("remove", "alice", subject=pid("bot")))
    world.wraps += [wrap_for("bot", "cred", ALICE, 5), wrap_for("bot", "cred", ALICE, 7)]

    async def main() -> None:
        async with kit_env(store_dsn, world) as env:
            assert await held(env) == []
            assert [a["detail"]["code"] for a in await env.audits()] == ["wrap_unauthorized"] * 2
            env.hub.records[(ALICE, "personal_rules")] = make_record(
                {"text": "rules"}, kind="personal_rules", version=2, epoch=7, author="alice"
            )
            with pytest.raises(cache.CredentialUnavailable) as missing:
                async with cache.opened(env.context, ALICE, "personal_rules"):
                    pass
            assert missing.value.reason == "key_missing"
            world.wraps.append(wrap_for("alice", "cred", ALICE, 7))
            await env.verify_logs()  # the refusals of epochs 5 and 7 still hold for the epoch held at their start
            assert await held(env) == [(7, "wrap")]
            assert await cache.newest_epoch(env.context, ALICE) == 7
            async with cache.opened(env.context, ALICE, "personal_rules") as opened:
                assert opened == {"text": "rules"}
            await env.verify_logs()  # the owner's epoch 7 is held now: epoch 5 is judged again and kept
            assert await held(env) == [(5, "former_agent"), (7, "wrap")]
            assert [a["detail"]["code"] for a in await env.audits()] == ["wrap_unauthorized"] * 2
            # the device does not rely on the hub's one wrap per slot: it may serve the owner's wrap next to the other
            world.wraps.append(wrap_for("alice", "cred", ALICE, 5))
            await env.verify_logs()  # the owner's own wrap of epoch 5 takes the slot the former agent's key held
            assert await held(env) == [(5, "wrap"), (7, "wrap")]
            await env.verify_logs()
            assert await held(env) == [(5, "wrap"), (7, "wrap")]
            assert [a["detail"]["code"] for a in await env.audits()] == ["wrap_unauthorized"] * 2

    asyncio.run(main())


def test_a_former_agents_key_above_the_readers_epochs_is_deleted_before_it_is_wrapped_onward(store_dsn: str) -> None:
    """A former agent's key above the newest epoch the owner's readers gave the device (stored before that bound
    applied): the next run deletes it, so it is no longer the epoch the device plans to wrap for the owner's other
    readers; a key of a former agent below that epoch stays."""
    world = agent_world(lambda log: log.add("remove", "alice", subject=pid("bot")))
    world.wraps.append(wrap_for("alice", "cred", ALICE, 3))

    async def main() -> None:
        async with kit_env(store_dsn, world) as env:
            assert await held(env) == [(3, "wrap")]
            async with session(env.pool) as conn:
                for epoch in (2, 5):
                    slot = ("cred", ALICE, epoch)
                    await store_scope_key(conn, env.sync.storage_key, slot, bytes(32), source=FORMER_AGENT)
                assert plan._cred_owners(book_for(env.context), await held_slots(conn))[ALICE] == [5]
            run = await env.verify_logs()
            assert await held(env) == [(2, "former_agent"), (3, "wrap")]
            async with session(env.pool) as conn:
                assert plan._cred_owners(run.book, await held_slots(conn))[ALICE] == [3]

    asyncio.run(main())


def test_a_former_agents_key_is_stored_only_within_the_bound_read_at_the_store(store_dsn: str) -> None:
    """The bound a run read at its start may have dropped before a former agent's key is stored (another step dropped
    the key that raised it): the store reads it again and keeps no key above it; the wrap is judged in the next run."""
    world = agent_world(lambda log: log.add("remove", "alice", subject=pid("bot")))
    world.wraps.append(wrap_for("alice", "cred", ALICE, 3))

    async def main() -> None:
        async with kit_env(store_dsn, world) as env:
            run = await env.verify_logs()
            stale = {ALICE: 6}  # what the run read before the key of epoch 6 went
            async with session(env.pool) as conn:
                stored = [
                    await wraps._store(
                        run,
                        conn,
                        (("cred", ALICE, epoch), bytes(32), FORMER_AGENT),
                        fingerprint=("wrap", epoch),
                        held=set(),
                        provisional=set(),
                        newest=stale,
                    )
                    for epoch in (5, 2)
                ]
            assert stored == [False, True]
            assert await held(env) == [(2, "former_agent"), (3, "wrap")]

    asyncio.run(main())
