"""ADR-1300: the verified platform-log state of a hub process (`agent_hub.orgs.logs.platform_state`) - verified whole
once before the hub serves, then at a new head only for the entries after the newest kept state, each with every check
of the whole verification, and whole again when the stored entries do not extend a kept state; a stored log or head
that does not verify is never used."""

from __future__ import annotations

import contextlib
import secrets
from datetime import datetime
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.config import HubConfig
from agent_hub.crypto import invite as invite_format
from agent_hub.crypto.encoding import b64u_encode, canonical
from agent_hub.crypto.errors import CryptoError
from agent_hub.log import platform
from agent_hub.log.entries import entry_hash
from agent_hub.log.platform import PlatformState, verify_platform_log
from agent_hub.orgs import logs
from tests.platform.hub.conftest import FixedClock, root_private_key, start_hub
from tests.platform.hub.orgs.support import PlatformLog, World, insert_platform_entries

Pool = ConnectionPool[psycopg.Connection[Any]]


def invites(log: PlatformLog, count: int) -> PlatformLog:
    """`count` more `device_invite` entries (and the root entry first while the log is empty)."""
    if not log.entries:
        log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    for _ in range(count):
        found = invite_format.invite_secrets(secrets.token_bytes(16))
        log.add("device_invite", invite_id=found.invite_id, pk_inv=found.pk_inv, expires="2026-12-21T12:00:00.000Z")
    return log


def stored(pool: Pool, log: PlatformLog, now: datetime, first: int = 0) -> None:
    insert_platform_entries(pool, log.entries[first:], now, first=first)


def state_of(pool: Pool, root_key: bytes) -> PlatformState | None:
    with pool.connection() as connection:
        return logs.platform_state(connection, root_key)


def whole(log: PlatformLog) -> PlatformState:
    """The state a verification of the whole log gives."""
    return verify_platform_log(log.entries, b64u_encode(log.root.public_key().public_bytes_raw())).state


@pytest.fixture(autouse=True)
def no_kept_states() -> Any:
    logs.PLATFORM_LOGS.clear()
    yield
    logs.PLATFORM_LOGS.clear()


def test_a_new_head_verifies_only_the_entries_after_the_kept_state(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool, now, root_key = world.hub.pool, world.hub.clock(), world.hub.config.platform_root_key
    log = invites(PlatformLog(), 3)
    stored(pool, log, now)
    first = state_of(pool, root_key)
    assert first is not None
    assert first.seq == 3
    invites(log, 2)
    stored(pool, log, now, first=4)
    applied: list[int] = []
    verify = platform.apply_platform

    def counted(state: PlatformState | None, entry: Any, root: str) -> PlatformState:
        applied.append(entry["body"]["seq"])
        return verify(state, entry, root)

    monkeypatch.setattr(logs, "apply_platform", counted)  # counts and calls the real verification
    extended = state_of(pool, root_key)
    assert applied == [4, 5]  # the two new entries, each verified on top of the kept state
    assert extended == whole(log)
    assert state_of(pool, root_key) is extended
    # a reader whose snapshot still has the older head finds the older state kept
    assert logs.PLATFORM_LOGS.get(first.root, first.seq, first.head) is first
    logs.PLATFORM_LOGS.clear()
    assert state_of(pool, root_key) == extended
    assert applied[2:] == [0, 1, 2, 3, 4, 5]  # without a kept state: the whole log


def test_entries_that_do_not_extend_the_kept_state_verify_the_whole_log(world: World) -> None:
    pool, now, root_key = world.hub.pool, world.hub.clock(), world.hub.config.platform_root_key
    elsewhere = invites(PlatformLog(), 2)  # the log of another database of the same root, kept by this process
    logs.PLATFORM_LOGS.put(whole(elsewhere))
    log = invites(PlatformLog(), 4)
    stored(pool, log, now)
    assert state_of(pool, root_key) == whole(log)


def test_a_new_entry_that_breaks_the_rules_is_never_used(world: World) -> None:
    pool, now, root_key = world.hub.pool, world.hub.clock(), world.hub.config.platform_root_key
    log = invites(PlatformLog(), 1)
    stored(pool, log, now)
    assert state_of(pool, root_key) is not None
    found = invite_format.invite_secrets(secrets.token_bytes(16))
    log.add("device_invite", invite_id=found.invite_id, pk_inv=found.pk_inv, expires="2026-12-21T12:00:00.000Z")
    log.add("device_invite", invite_id=found.invite_id, pk_inv=found.pk_inv, expires="2026-12-21T12:00:00.000Z")
    stored(pool, log, now, first=2)  # the same invitation twice: a type rule refuses the second
    with pytest.raises(logs.StoredLogInvalid, match="does not verify"):
        state_of(pool, root_key)


def test_a_stored_head_that_does_not_match_its_entry_is_never_used(world: World) -> None:
    pool, now, root_key = world.hub.pool, world.hub.clock(), world.hub.config.platform_root_key
    log = invites(PlatformLog(), 1)
    stored(pool, log, now)
    assert state_of(pool, root_key) is not None
    invites(log, 1)
    entry = log.entries[-1]
    with pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.platform_entry (seq, entry_text, entry_hash, type, subject_id, received_at)"
            " VALUES (%s, %s, %s, %s, NULL, %s)",
            (2, canonical(entry).decode("ascii"), "x" * 43, "device_invite", now),
        )
    assert entry_hash(entry) != "x" * 43
    with pytest.raises(logs.StoredLogInvalid, match="does not match"):
        state_of(pool, root_key)
    logs.PLATFORM_LOGS.clear()
    with pytest.raises(logs.StoredLogInvalid, match="does not match"):
        state_of(pool, root_key)


def test_kept_states_are_the_newest_heads() -> None:
    kept = logs.PlatformStates(kept=2)
    a0, a1, a2 = (PlatformState(root="A", seq=seq, head=f"a{seq}") for seq in range(3))
    b5 = PlatformState(root="B", seq=5, head="b5")
    for state in (a1, a0, b5):
        kept.put(state)
    assert (kept.get("A", 0, "a0"), kept.get("A", 1, "a1"), kept.get("B", 5, "b5")) == (None, a1, b5)
    assert kept.get("A", 1, "other") is None
    kept.put(a2)
    assert (kept.get("A", 1, "a1"), kept.get("A", 2, "a2")) == (None, a2)
    assert kept.before("A", 9) is a2
    assert [kept.before("A", 2), kept.before("B", 5), kept.before("C", 9)] == [None, None, None]
    assert kept.before("B", 6) is b5
    kept.clear()
    assert kept.before("A", 9) is None


def test_the_hub_verifies_the_stored_log_before_it_serves(
    hub_config: HubConfig, hub_pool: Pool, clock: FixedClock
) -> None:
    log = invites(PlatformLog(), 3)
    stored(hub_pool, log, clock())
    head = log.entries[-1]
    root = b64u_encode(root_private_key().public_key().public_bytes_raw())
    with contextlib.contextmanager(start_hub)(hub_config, hub_pool, clock):
        kept = logs.PLATFORM_LOGS.get(root, 3, entry_hash(head))
        assert kept == whole(log)
        assert state_of(hub_pool, hub_config.platform_root_key) is kept


DAMAGED = {
    "no JSON": "not json",
    "nested deeper than the decoder goes": "[" * 100_000 + "]" * 100_000,
    "a JSON value of another form": "[1]",
    "an entry without its body": '{"sig": "x"}',
}


def damaged_row(pool: Pool, seq: int, text: str, now: datetime) -> None:
    """A row of `platform_entry` whose text is damaged, written by the hub's writer role."""
    with pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.platform_entry (seq, entry_text, entry_hash, type, subject_id, received_at)"
            " VALUES (%s, %s, %s, 'device_invite', NULL, %s)",
            (seq, text, f"damaged-{seq}", now),
        )


@pytest.mark.parametrize("damage", list(DAMAGED))
def test_a_damaged_entry_after_the_kept_state_does_not_verify(world: World, damage: str) -> None:
    pool, now, root_key = world.hub.pool, world.hub.clock(), world.hub.config.platform_root_key
    stored(pool, invites(PlatformLog(), 1), now)
    assert state_of(pool, root_key) is not None
    damaged_row(pool, 2, DAMAGED[damage], now)
    with pytest.raises(logs.StoredLogInvalid, match="does not verify") as refused:
        state_of(pool, root_key)
    # the refusal carries nothing of the stored text (`agent_hub.crypto.errors.fail`)
    assert (refused.value.__context__, refused.value.__cause__) == (None, None)
    response = world.org().create()
    assert (response.status_code, response.json()) == (503, {"error": "unavailable"})


@pytest.mark.parametrize("text", ['{"body": {"type": "root", "secret": "x"', "[" * 100_000 + "]" * 100_000])
def test_the_refusal_of_an_entry_that_cannot_be_decoded_carries_no_context(text: str) -> None:
    """A decode error keeps the whole text it read; the refusal comes after it was left, so it holds none of it."""
    with pytest.raises(CryptoError) as refused:
        logs._stored_entry(text)
    assert refused.value.code == "header_invalid"
    assert (refused.value.__context__, refused.value.__cause__) == (None, None)


@pytest.mark.parametrize("damage", list(DAMAGED))
def test_the_hub_starts_over_a_damaged_entry_and_leaves_it_to_the_requests(
    hub_config: HubConfig, hub_pool: Pool, clock: FixedClock, damage: str
) -> None:
    """As before ADR-1300: the hub starts, its health answers, and a request that needs the platform state answers
    `503 unavailable`."""
    damaged_row(hub_pool, 0, DAMAGED[damage], clock())
    with contextlib.contextmanager(start_hub)(hub_config, hub_pool, clock) as harness:
        assert logs.PLATFORM_LOGS.before(b64u_encode(hub_config.platform_root_key), 1) is None
        assert harness.anon.get("/v1/health").status_code == 200
        response = World(harness).org().create()
        assert (response.status_code, response.json()) == (503, {"error": "unavailable"})


def test_a_start_that_cannot_read_the_log_still_starts(hub_config: HubConfig, caplog: pytest.LogCaptureFixture) -> None:
    closed: Pool = ConnectionPool("", open=False)  # every connection is refused
    logs.warm_platform_state(closed, hub_config.platform_root_key)
    assert "not verified before the hub serves" in caplog.text


def test_the_start_leaves_a_log_that_does_not_verify_to_the_requests(world: World) -> None:
    pool, now, root_key = world.hub.pool, world.hub.clock(), world.hub.config.platform_root_key
    logs.warm_platform_state(pool, root_key)  # an empty log: nothing to verify
    assert logs.PLATFORM_LOGS.before(b64u_encode(root_key), 1) is None
    foreign = PlatformLog()
    foreign.add("root", pub="A" * 43)
    stored(pool, foreign, now)
    logs.warm_platform_state(pool, root_key)
    assert logs.PLATFORM_LOGS.before(b64u_encode(root_key), 1) is None
    response = world.org().create()
    assert (response.status_code, response.json()) == (503, {"error": "unavailable"})
