"""The hub's own view of stored logs (`agent_hub.orgs.logs`), the events interface, the rebuilders and the append
service's extension step."""

from __future__ import annotations

import contextlib
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg_pool import ConnectionPool

from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.orgs import logs
from agent_hub.orgs.append import AppendResult, append_batch, hub_error
from agent_hub.orgs.projections import REBUILDERS, rebuild_org
from agent_hub.registry import PROJECTION_REBUILDERS, merge_mappings
from tests.platform.hub.conftest import start_hub
from tests.platform.hub.orgs.support import PlatformLog, World, insert_platform_entries, new_id


def test_log_cache_evicts_the_least_recently_used() -> None:
    cache = logs.LogCache(size=2)
    cache.put("a", 1)
    cache.put("b", 2)
    assert cache.get("a") == 1
    cache.put("c", 3)
    assert (cache.get("a"), cache.get("b"), cache.get("c")) == (1, None, 3)
    cache.clear()
    assert cache.get("a") is None


def fake_log(seq: int, entry_hash: str = "h") -> Any:
    """A verified log as `OrgLogs` reads it: its head only."""
    return SimpleNamespace(head=SimpleNamespace(seq=seq, hash=entry_hash))


def sweep(cache: logs.OrgLogs, orgs: list[uuid.UUID]) -> int:
    """One pass over the orgs in order, as `device_view` goes through a device's orgs: the hits; a miss is verified
    (here: made) and put."""
    hits = 0
    for org in orgs:
        if cache.get(org, 3, "h") is None:
            cache.put(org, fake_log(3))
        else:
            hits += 1
    return hits


def test_the_org_log_cache_keeps_one_log_per_org_so_a_sweep_never_evicts_itself() -> None:
    """2026-12-10: `GET /v1/device/state` took about 10 s on the platform devices with many orgs. It verifies the log
    of every org of the device in the order of their IDs; the former LRU of 256 logs evicted each log right before the
    next sweep needed it - not one hit for a sweep over 257 orgs -, so every request verified every log again. One log
    per org: the second sweep over any number of orgs hits every one."""
    lru = logs.LogCache(size=256)
    hits = []
    for _ in range(3):
        hits.append(0)
        for key in range(257):  # each org: read, and verified and put on a miss
            if lru.get(key) is None:
                lru.put(key, key)
            else:
                hits[-1] += 1
    assert hits == [0, 0, 0]
    cache = logs.OrgLogs()
    orgs = sorted(uuid.uuid4() for _ in range(5000))
    assert (sweep(cache, orgs), sweep(cache, orgs)) == (0, 5000)
    first = orgs[0]
    assert cache.get(first, 4, "h") is None  # another head: verified again
    assert cache.get(first, 3, "other") is None
    cache.put(first, fake_log(4))
    assert cache.get(first, 4, "h") is not None
    cache.put(first, fake_log(3))  # an older head (read before an append committed) keeps the newer one
    assert (cache.get(first, 4, "h") is not None, cache.get(first, 3, "h")) == (True, None)
    cache.clear()
    assert cache.get(first, 4, "h") is None


def test_stored_logs_that_do_not_verify_are_never_used(world: World) -> None:
    draft = world.public_org()
    founder = draft.founder
    logs.ORG_LOGS.clear()
    with world.hub.pool.connection() as connection:
        org = logs.org_row(connection, uuid.UUID(draft.id))
        assert org is not None
        with pytest.raises(logs.StoredLogInvalid, match="head"):
            logs.verified_log(connection, logs.replace_head(org, 0, "x" * 43), None)
        assert logs.verified_log(connection, org, None).head.seq == 0
        assert logs.verified_log(connection, org, None) is logs.verified_log(connection, org, None)
        logs.ORG_LOGS.clear()
        connection.execute("DELETE FROM hub.user_identity WHERE user_id = %s", (founder.id,))
        with pytest.raises(logs.StoredLogInvalid, match="identity"):
            logs.verified_log(connection, org, None)
        connection.rollback()
        logs.ORG_LOGS.clear()
        connection.execute("UPDATE hub.user_identity SET sig_pub = %s WHERE user_id = %s", (b"\x01" * 32, founder.id))
        with pytest.raises(logs.StoredLogInvalid, match="membership"):
            logs.verified_log(connection, org, None)
        connection.rollback()
    response = founder.browser.get(f"/v1/orgs/{draft.id}/catch-up")
    assert response.status_code == 200


def kept(world: World, org: str) -> bool:
    """Whether this process keeps the verified log of the org at its stored head."""
    with world.hub.pool.connection() as connection:
        row = logs.org_row(connection, uuid.UUID(org))
    assert row is not None
    return logs.ORG_LOGS.get(row.id, row.head_seq, row.head_hash) is not None


def test_the_start_verifies_the_longest_logs_first_and_leaves_a_broken_one(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pool, root_key = world.hub.pool, world.hub.config.platform_root_key
    broken, short, long = (world.public_org() for _ in range(3))
    for _ in range(2):
        wg = new_id()
        long.add("wg_create", long.founder, wg=wg, epoch=1)
        assert long.post(long.founder, long.wraps(long.founder, "wg", wg, 1, [long.founder])).status_code == 200
    logs.ORG_LOGS.clear()
    clock = iter([0.0, 0.0, 9.0])  # the start, before the first log, before the second
    with monkeypatch.context() as patched:
        patched.setattr(logs, "monotonic", lambda: next(clock))
        logs.warm_org_logs(pool, root_key, limit=5.0)
    assert [kept(world, draft.id) for draft in (long, short, broken)] == [True, False, False]
    assert "1 of 3 verified before the hub serves" in caplog.text
    # a log over the bound of the memory is left out, the shorter ones are not
    logs.ORG_LOGS.clear()
    with monkeypatch.context() as patched:
        patched.setattr(logs, "WARM_WEIGHT", 8)  # three entries weigh 9, one weighs 1
        logs.warm_org_logs(pool, root_key)
    assert [kept(world, draft.id) for draft in (long, short, broken)] == [False, True, True]
    # one founder's identity no longer fits its log: that log alone is left to the requests, also when another follows
    with pool.connection() as connection:
        connection.execute(
            "UPDATE hub.user_identity SET sig_pub = %s WHERE user_id = %s", (b"\x01" * 32, broken.founder.id)
        )
    logs.ORG_LOGS.clear()
    caplog.clear()
    ids = [row[0] for row in world.rows("SELECT id::text FROM hub.org ORDER BY log_head_seq DESC, id")]
    assert ids == [long.id, broken.id, short.id]
    logs.warm_org_logs(pool, root_key)
    assert [kept(world, draft.id) for draft in (long, short, broken)] == [True, True, False]
    assert "2 of 3 verified before the hub serves" in caplog.text


def test_a_start_that_cannot_verify_the_membership_logs_still_starts(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    draft = world.public_org()
    logs.ORG_LOGS.clear()
    closed: Any = ConnectionPool("", open=False)  # every connection is refused
    logs.warm_org_logs(closed, world.hub.config.platform_root_key)
    assert "membership logs: not verified before the hub serves" in caplog.text
    foreign = PlatformLog()
    foreign.add("root", pub="A" * 43)
    insert_platform_entries(world.hub.pool, foreign.entries, world.hub.clock())
    logs.warm_org_logs(world.hub.pool, world.hub.config.platform_root_key)  # the platform log does not verify
    assert not kept(world, draft.id)


def test_the_hub_verifies_the_membership_logs_before_it_serves(world: World) -> None:
    draft = world.public_org()
    logs.ORG_LOGS.clear()
    with contextlib.contextmanager(start_hub)(world.hub.config, world.hub.pool, world.hub.clock):
        assert kept(world, draft.id)


def test_a_stored_platform_log_that_does_not_verify_is_refused(world: World) -> None:
    platform = PlatformLog()
    platform.add("root", pub="A" * 43)
    insert_platform_entries(world.hub.pool, platform.entries, world.hub.clock())
    with world.hub.pool.connection() as connection, pytest.raises(logs.StoredLogInvalid):
        logs.platform_state(connection, world.hub.config.platform_root_key)
    draft = world.org()
    response = draft.create()
    assert (response.status_code, response.json()) == (503, {"error": "unavailable"})


def test_platform_state_is_cached_by_head(world: World) -> None:
    device = world.device("platform")
    platform = PlatformLog()
    platform.certify(device)
    insert_platform_entries(world.hub.pool, platform.entries, world.hub.clock())
    with world.hub.pool.connection() as connection:
        first = logs.platform_state(connection, world.hub.config.platform_root_key)
        assert first is not None
        assert logs.platform_state(connection, world.hub.config.platform_root_key) is first


def test_hub_error_keeps_codes_and_maps_reader_codes() -> None:
    assert hub_error(CryptoError("log_rights")).code == "log_rights"
    assert hub_error(CryptoError("log_fork")).code == "header_invalid"
    assert hub_error(CryptoError("log_rollback")).code == "request_invalid"


def test_rebuilders_are_discovered_and_refuse_unknown_orgs(world: World) -> None:
    assert merge_mappings(PROJECTION_REBUILDERS)["orgs"] is REBUILDERS["orgs"]
    with world.hub.pool.connection() as connection, pytest.raises(LookupError):
        rebuild_org(connection, uuid.UUID(new_id()), world.hub.config.platform_root_key)


def test_append_runs_the_extra_step_in_the_same_transaction(world: World) -> None:
    draft = world.public_org()
    admin = draft.founder
    wg = new_id()
    draft.add("wg_create", admin, wg=wg, epoch=1)
    seen: list[AppendResult] = []

    def extra(connection: Any, result: AppendResult) -> None:
        seen.append(result)
        raise HubError("id_conflict")

    with pytest.raises(HubError), world.hub.pool.connection() as connection, connection.transaction():
        append_batch(
            connection,
            org_id=uuid.UUID(draft.id),
            appender=admin.appender,
            expected_seq=1,
            entries=draft.pending(),
            wraps=draft.wraps(admin, "wg", wg, 1, [admin]),
            events=[],
            now=world.hub.clock(),
            root_key=world.hub.config.platform_root_key,
            extra=extra,
        )
    assert seen[0].head.seq == 1
    assert world.rows("SELECT log_head_seq FROM hub.org") == [(0,)]
    # the rolled-back batch left no cached log (E-19): only a committed append is cached, after its commit
    rolled_back = seen[0].head
    assert logs.ORG_LOGS.get(uuid.UUID(draft.id), rolled_back.seq, rolled_back.hash) is None
    assert draft.post(admin, draft.wraps(admin, "wg", wg, 1, [admin])).status_code == 200
    head = world.rows("SELECT log_head_seq, log_head_hash FROM hub.org")[0]
    assert logs.ORG_LOGS.get(uuid.UUID(draft.id), head[0], head[1]) is not None


def test_every_caller_of_append_batch_adds_agents_only_alongside(world: World) -> None:
    """ADR-432: `append_batch` itself refuses an agent entry without `alongside` (`client_outdated`), not only the
    routes."""
    draft = world.public_org()
    admin = draft.founder
    entry = {"body": {"type": "agent_add", "by": admin.appender.id, "subject": new_id()}, "sig": "x"}
    with pytest.raises(HubError) as refused, world.hub.pool.connection() as connection, connection.transaction():
        append_batch(
            connection,
            org_id=uuid.UUID(draft.id),
            appender=admin.appender,
            expected_seq=1,
            entries=[entry],
            wraps=[],
            events=[],
            now=world.hub.clock(),
            root_key=world.hub.config.platform_root_key,
        )
    assert refused.value.code == "client_outdated"


def test_malformed_entries_reach_the_format_check(world: World) -> None:
    draft = world.public_org()
    body = {"expected_seq": 1, "entries": ["not an entry"], "wraps": [], "events": []}
    response = draft.founder.browser.post(f"/v1/orgs/{draft.id}/log", json=body, extensions={"contract": False})
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": ["/entries/0"]}}
    body = {"expected_seq": 1, "entries": [{"body": "x", "sig": "x"}], "wraps": [], "events": []}
    response = draft.founder.browser.post(f"/v1/orgs/{draft.id}/log", json=body, extensions={"contract": False})
    assert response.json() == {"error": "header_invalid"}
