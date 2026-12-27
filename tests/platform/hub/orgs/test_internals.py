"""The hub's own view of stored logs (`agent_hub.orgs.logs`), the events interface, the rebuilders and the append
service's extension step."""

from __future__ import annotations

import contextlib
import gc
import json
import threading
import time
import tracemalloc
import uuid
from collections.abc import Iterator
from itertools import chain, repeat
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.log import vectors
from agent_hub.log.verify import verify_log
from agent_hub.orgs import logs
from agent_hub.orgs.append import AppendResult, append_batch, hub_error
from agent_hub.orgs.projections import REBUILDERS, rebuild_org
from agent_hub.registry import PROJECTION_REBUILDERS, merge_mappings
from tests.platform.hub.conftest import HubDatabase, start_hub
from tests.platform.hub.orgs.support import OrgDraft, PlatformLog, World, insert_platform_entries, new_id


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


def test_many_logs_are_refused_when_one_has_no_founder(world: World) -> None:
    """`verified_logs` reads the founders of several logs in one statement and refuses the log without one, as
    `verified_log` does."""
    drafts = (world.public_org(), world.public_org())
    logs.ORG_LOGS.clear()
    with world.hub.pool.connection() as connection:
        found = [logs.org_row(connection, uuid.UUID(draft.id)) for draft in drafts]
        orgs = [org for org in found if org is not None]
        connection.execute("DELETE FROM hub.user_identity WHERE user_id = %s", (drafts[1].founder.id,))
        with pytest.raises(logs.StoredLogInvalid, match=logs.NO_FOUNDER):
            logs.verified_logs(connection, orgs, None)
        connection.rollback()
        assert logs.ORG_LOGS.get(orgs[1].id, orgs[1].head_seq, orgs[1].head_hash) is None
        logs.ORG_LOGS.clear()
        assert set(logs.verified_logs(connection, orgs, None)) == {uuid.UUID(draft.id) for draft in drafts}


def kept(world: World, org: str) -> bool:
    """Whether this process keeps the verified log of the org at its stored head."""
    with world.hub.pool.connection() as connection:
        row = logs.org_row(connection, uuid.UUID(org))
    assert row is not None
    return logs.ORG_LOGS.get(row.id, row.head_seq, row.head_hash) is not None


def three_orgs(world: World) -> tuple[OrgDraft, OrgDraft, OrgDraft]:
    """An organization with four entries and, created before it, two with one each; no log of them is kept."""
    first, second, long = (world.public_org() for _ in range(3))
    for _ in range(3):
        wg = new_id()
        long.add("wg_create", long.founder, wg=wg, epoch=1)
        assert long.post(long.founder, long.wraps(long.founder, "wg", wg, 1, [long.founder])).status_code == 200
    logs.ORG_LOGS.clear()
    return long, first, second


@pytest.mark.parametrize(("ticks", "verified"), [(6, [True, False, False]), (4, [False, False, False])])
def test_the_start_verifies_the_longest_log_first_and_ends_in_time(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, ticks: int, verified: list[bool]
) -> None:
    """The clock is read at the start, before each log and after each entry: the limit passes after the first log (6
    readings) or within it (4)."""
    drafts = three_orgs(world)
    clock = chain(repeat(0.0, ticks), repeat(9.0))
    with monkeypatch.context() as patched:
        patched.setattr(logs, "monotonic", lambda: next(clock))
        logs.warm_org_logs(world.hub.pool, world.hub.config.platform_root_key, limit=5.0)
    assert [kept(world, draft.id) for draft in drafts] == verified
    assert f"{sum(verified)} of 3 verified before the hub serves" in caplog.text


def test_the_start_verifies_at_most_the_longest_logs(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    drafts = three_orgs(world)
    root = world.hub.config.platform_root_key
    monkeypatch.setattr(logs, "WARM_ORGS", 1)
    assert not logs.warm_org_logs(world.hub.pool, root)
    assert [kept(world, draft.id) for draft in drafts] == [True, False, False]
    assert "only the 1 longest are verified" in caplog.text
    monkeypatch.setattr(logs, "WARM_ORGS", 3)
    assert logs.warm_org_logs(world.hub.pool, root)
    assert [kept(world, draft.id) for draft in drafts] == [True, True, True]


@pytest.mark.parametrize(
    ("change", "complete"),
    [
        (
            "UPDATE hub.membership_entry SET entry_text = '[' || repeat('{},', 4000000) || '{}]' WHERE org_id = %s",
            False,
        ),
        ("UPDATE hub.org SET log_head_hash = repeat('x', 20000000) WHERE id = %s", True),
    ],
    ids=["entry", "head"],
)
def test_the_start_reads_no_text_longer_than_an_entry_or_a_head(
    world: World, migrated_db: HubDatabase, change: str, complete: bool
) -> None:
    """Decoded, the entry takes about 300 MB; the start gives its log up by the length alone and goes on."""
    long, broken, short = three_orgs(world)
    with migrated_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")
        admin.execute("ALTER TABLE hub.membership_entry DISABLE TRIGGER USER")
        admin.execute(change, (broken.id,))
    tracemalloc.start()
    try:
        assert logs.warm_org_logs(world.hub.pool, world.hub.config.platform_root_key) is complete
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8 * 2**20
    assert (kept(world, long.id), kept(world, short.id)) == (True, True)
    assert broken.founder.browser.get(f"/v1/orgs/{broken.id}/catch-up").status_code == 503


@pytest.fixture
def later(world: World) -> Iterator[logs.LaterLogs]:
    """The logs of a start that left every log out."""
    logs.LATER.begin(world.hub.pool, world.hub.config.platform_root_key)
    try:
        yield logs.LATER
    finally:
        logs.LATER.stop()


def idle() -> None:
    """Wait until nothing is left to verify outside the requests."""
    deadline = time.monotonic() + 10
    while logs.LATER._worker is not None:
        assert time.monotonic() < deadline
        time.sleep(0.005)


def test_a_log_the_start_left_out_is_verified_outside_the_request(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first request is refused for now, the next one is answered from the kept log; the stop of the hub ends it."""
    draft, other, _ = three_orgs(world)
    monkeypatch.setattr(logs, "WARM_BYTES", 0)
    path = f"/v1/orgs/{draft.id}/catch-up"
    with contextlib.contextmanager(start_hub)(world.hub.config, world.hub.pool, world.hub.clock):
        assert not kept(world, draft.id)
        first = draft.founder.browser.get(path)
        assert (first.status_code, first.json(), first.headers["retry-after"]) == (503, {"error": "unavailable"}, "1")
        idle()
        assert kept(world, draft.id)
        assert not kept(world, other.id)  # nothing needed it
        assert draft.founder.browser.get(path).status_code == 200
        with world.hub.pool.connection() as connection:  # work that is no request verifies the log itself
            row = logs.org_row(connection, uuid.UUID(other.id))
            assert row is not None
            assert logs.verified_logs(connection, [row], None)[row.id].head.seq == 0
        logs.ORG_LOGS.clear()
    assert draft.founder.browser.get(path).status_code == 200  # the hub that left it out has stopped


@pytest.mark.usefixtures("later")
def test_a_left_out_log_that_does_not_verify_is_refused_by_the_requests(world: World, migrated_db: HubDatabase) -> None:
    draft = three_orgs(world)[1]
    with migrated_db.admin() as admin:
        admin.execute("UPDATE hub.org SET log_head_hash = repeat('x', 43) WHERE id = %s", (draft.id,))
    path = f"/v1/orgs/{draft.id}/catch-up"
    assert draft.founder.browser.get(path).headers["retry-after"] == "1"
    idle()
    refused = draft.founder.browser.get(path)
    assert (refused.status_code, refused.headers.get("retry-after")) == (503, None)


@pytest.mark.usefixtures("later")
def test_no_request_reads_a_left_out_text_longer_than_the_hub_can_have_stored(
    world: World, migrated_db: HubDatabase
) -> None:
    draft = three_orgs(world)[1]
    with migrated_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")
        admin.execute("ALTER TABLE hub.membership_entry DISABLE TRIGGER USER")
        admin.execute(
            "UPDATE hub.membership_entry SET entry_text = '[' || repeat('{},', 4000000) || '{}]' WHERE org_id = %s",
            (draft.id,),
        )
    path = f"/v1/orgs/{draft.id}/catch-up"
    assert draft.founder.browser.get(path).headers["retry-after"] == "1"
    idle()
    tracemalloc.start()
    try:
        refused = draft.founder.browser.get(path)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert (refused.status_code, refused.headers.get("retry-after")) == (503, None)
    assert peak < 8 * 2**20


def test_a_verification_that_cannot_start_is_started_by_a_later_request(
    world: World, later: logs.LaterLogs, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = three_orgs(world)[1]
    with world.hub.pool.connection() as connection:
        row = logs.org_row(connection, uuid.UUID(draft.id))
    assert row is not None

    def refused(_thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patched:
        patched.setattr(logs.LaterLogs, "_for_a_request", staticmethod(lambda: True))
        patched.setattr(threading.Thread, "start", refused)
        with pytest.raises(RuntimeError, match="new thread"):
            later.ask([row])
    path = f"/v1/orgs/{draft.id}/catch-up"
    assert draft.founder.browser.get(path).headers["retry-after"] == "1"
    idle()
    assert draft.founder.browser.get(path).status_code == 200


def test_a_lock_holds_neither_the_verification_nor_the_stop_up(
    world: World,
    later: logs.LaterLogs,
    migrated_db: HubDatabase,
    caplog: pytest.LogCaptureFixture,
) -> None:
    draft = three_orgs(world)[1]
    path = f"/v1/orgs/{draft.id}/catch-up"
    with migrated_db.admin() as admin, admin.transaction():
        admin.execute("LOCK TABLE hub.membership_entry IN ACCESS EXCLUSIVE MODE")
        assert draft.founder.browser.get(path).headers["retry-after"] == "1"
        later.stop()  # returns while the lock is held
        assert not kept(world, draft.id)
    assert "the next request asks again" in caplog.text


def test_a_log_verified_meanwhile_is_not_verified_again(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The log is kept, also at a later head than the request's row, between the look into the cache and the question to
    `LATER`: the request takes it, cut to its row."""
    long, other, _ = three_orgs(world)
    with world.hub.pool.connection() as connection:
        rows = [logs.org_row(connection, uuid.UUID(draft.id)) for draft in (long, other)]
        newest, second = (row for row in rows if row is not None)
        whole = logs.verified_log(connection, newest, None)
        logs.verified_log(connection, second, None)
        older = logs.replace_head(newest, 1, whole.states[1].head)
        monkeypatch.setattr(logs.ORG_LOGS, "get", lambda *_: None)
        monkeypatch.setattr(logs, "_verified", None)  # nothing is verified again
        assert logs.verified_log(connection, newest, None) is whole
        cut = logs.verified_log(connection, older, None)
        assert (cut.head.seq, cut.head.hash, cut.entries) == (1, older.head_hash, whole.entries[:2])
        assert set(logs.verified_logs(connection, [older, second], None)) == {newest.id, second.id}
    assert logs.ORG_LOGS.upto(newest.id, 1, "x") is None
    assert logs.ORG_LOGS.upto(newest.id, 9, "x") is None


def test_a_left_out_log_that_cannot_be_read_is_asked_for_again(
    world: World, later: logs.LaterLogs, caplog: pytest.LogCaptureFixture
) -> None:
    draft = three_orgs(world)[1]
    path = f"/v1/orgs/{draft.id}/catch-up"
    closed: Any = ConnectionPool("", open=False)
    later.begin(closed, world.hub.config.platform_root_key)
    assert draft.founder.browser.get(path).status_code == 503
    idle()
    assert "the next request asks again" in caplog.text
    later.begin(world.hub.pool, world.hub.config.platform_root_key)
    assert draft.founder.browser.get(path).headers["retry-after"] == "1"
    idle()
    assert draft.founder.browser.get(path).status_code == 200


def test_the_start_gives_a_log_over_the_bound_of_the_memory_up(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    drafts = three_orgs(world)
    with world.hub.pool.connection() as connection:
        row = logs.org_row(connection, uuid.UUID(drafts[0].id))
        assert row is not None
        size = logs._verified_within(connection, row, None, 2**30, float("inf"))
        assert logs._verified_within(connection, row, None, 0, 0.0) == 0  # kept already
        logs.ORG_LOGS.clear()
        texts = connection.execute(logs._TEXTS_TO, (row.id, row.head_seq)).fetchone()
        assert texts is not None
        room = int(texts[0]) * logs.WARM_PER_TEXT - 1
        with monkeypatch.context() as patched:
            patched.setattr(logs, "_ENTRIES_TO", "no statement")  # refused by its texts, none of them read
            with pytest.raises(logs._LeftOut):
                logs._verified_within(connection, row, None, room, float("inf"))
    logs.ORG_LOGS.clear()
    monkeypatch.setattr(logs, "WARM_BYTES", size - 1)
    logs.warm_org_logs(world.hub.pool, world.hub.config.platform_root_key)
    assert [kept(world, draft.id) for draft in drafts] == [False, True, True]
    logs.ORG_LOGS.clear()
    monkeypatch.setattr(logs, "WARM_BYTES", size)  # the longest takes all of it
    logs.warm_org_logs(world.hub.pool, world.hub.config.platform_root_key)
    assert [kept(world, draft.id) for draft in drafts] == [True, False, False]


def rotations(count: int) -> vectors.LogBuilder:
    """A log of key rotations: every state names every epoch before it."""
    log = vectors.LogBuilder()
    log.genesis()
    for epoch in range(2, count + 2):
        log.add("rotate", "alice", scope="org", scope_id=vectors.ORG, epoch=epoch)
    return log


def members(count: int, workgroups: int) -> vectors.LogBuilder:
    """A log of members who each get access to every workgroup by one entry: few entries, large states."""
    log = vectors.LogBuilder()
    log.genesis()
    wgs = [vectors.pid(f"workgroup{number}") for number in range(workgroups)]
    for wg in wgs:
        log.add("wg_create", "alice", wg=wg, epoch=1)
    for number in range(count):
        log.invite_user("alice", f"member{number}", wgs=dict.fromkeys(wgs, "read"))
        log.accept(f"member{number}")
    return log


def agents(count: int) -> vectors.LogBuilder:
    """A log of a user's agents who each confirm its membership; one entry then removes the user with all of them."""
    log = vectors.LogBuilder()
    log.genesis()
    log.invite_user("alice", "bob")
    log.accept("bob")
    for number in range(count):
        log.agent_add("bob", f"agent{number}", "bob", number + 1, alongside=True)
        log.add("trust", f"agent{number}", subject=vectors.pid("bob"))
    log.add("remove", "alice", subject=vectors.pid("bob"))
    return log


@pytest.mark.parametrize("log", [rotations(300), members(60, 30), agents(150)], ids=["rotations", "members", "agents"])
def test_the_counted_memory_of_a_log_covers_what_it_takes(log: vectors.LogBuilder) -> None:
    """`_grown` and the texts count at least what a decoded and verified log holds, and at most three times as much."""
    texts = [json.dumps(entry, separators=(",", ":")) for entry in log.entries]
    gc.collect()
    tracemalloc.start()
    try:
        verified = verify_log([json.loads(text) for text in texts], vectors.sig_pk("alice"))
        gc.collect()
        held = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    before = (None, *verified.states[:-1])
    counted = sum(len(text) * logs.WARM_PER_TEXT for text in texts)
    counted += sum(logs._grown(old, new) for old, new in zip(before, verified.states, strict=True))
    print(f"memory of {len(texts)} entries: held {held}, counted {counted}")
    assert held <= counted <= 3 * held


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.user_identity SET sig_pub = decode(repeat('01', 32), 'hex') WHERE user_id = %(founder)s",
        "DELETE FROM hub.user_identity WHERE user_id = %(founder)s",
        "DELETE FROM hub.membership_entry WHERE org_id = %(org)s",
        "UPDATE hub.org SET log_head_hash = repeat('x', 43) WHERE id = %(org)s",
        "UPDATE hub.membership_entry SET entry_text = 'no JSON' WHERE org_id = %(org)s",
    ],
    ids=["other founder", "no founder", "no entries", "other head", "no JSON"],
)
def test_a_log_that_does_not_verify_holds_no_other_back(
    world: World, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture, change: str
) -> None:
    long, broken, short = three_orgs(world)
    with migrated_db.admin() as admin:
        # tables changed by hand: no foreign key and not the trigger of the append-only table refuse it
        admin.execute("SET session_replication_role = replica")
        admin.execute("ALTER TABLE hub.membership_entry DISABLE TRIGGER USER")
        admin.execute(change, {"founder": broken.founder.id, "org": broken.id})
    ids = [row[0] for row in world.rows("SELECT id::text FROM hub.org ORDER BY log_head_seq DESC, id")]
    assert ids == [long.id, broken.id, short.id]
    logs.warm_org_logs(world.hub.pool, world.hub.config.platform_root_key)
    assert [kept(world, draft.id) for draft in (long, broken, short)] == [True, False, True]
    assert "2 of 3 verified before the hub serves" in caplog.text


@pytest.mark.parametrize(
    ("table", "logged"), [("membership_entry", "0 of 1 verified"), ("org", "not verified before the hub serves")]
)
def test_a_held_lock_never_holds_the_start_up(
    world: World, owner: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture, table: str, logged: str
) -> None:
    """The database ends the holder after 5 s, so that a start without its limit fails here instead of waiting."""
    draft = world.public_org()
    logs.ORG_LOGS.clear()
    owner.execute("SET idle_in_transaction_session_timeout = '5s'")
    with owner.transaction():
        owner.execute(f"LOCK TABLE hub.{table} IN ACCESS EXCLUSIVE MODE")
        logs.warm_org_logs(world.hub.pool, world.hub.config.platform_root_key)
    assert logged in caplog.text
    assert not kept(world, draft.id)
    logs.warm_org_logs(world.hub.pool, world.hub.config.platform_root_key)  # the connection has its own limits again
    assert kept(world, draft.id)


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
    logs.warm_org_logs(world.hub.pool, world.hub.config.platform_root_key)  # the platform log is not verified
    assert "as the platform log is not" in caplog.text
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
