"""U-RUN-dfxkeys: what a compromised or confused hub cannot make the issuer do (ADR-081 section 7) - create keys
without room, a second live key for a device, more than `DFX_KEY_MAX_PER_ORG` live keys of an organization or
`DFX_KEY_MAX_KEYS` in total, grant more room per UTC day than `DFX_KEY_MAX_USD_PER_DAY`, or touch a key that is not
named `dfx-...` (the platform key, say); and the sweep of `dfx-...` keys nobody lists."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from agent_runner.dfxkeys import openrouter
from agent_runner.dfxkeys.issuer import SWEEP_AFTER_S, Issuer, issuer_for
from agent_runner.orgs.db import session
from agent_runner.sessions.records import time_text
from agent_runner.sync.outbox import set_state

from ..reconcile.rig import pid
from .kit import (
    FALLBACK,
    NOW,
    OTHER_ORG,
    REQUEST,
    REQUEST_TWO,
    Issuing,
    double,
    issuer_env,
    issuer_state,
    key_entry,
    request_entry,
)
from .test_issuer import faulty, key_calls

REQUEST_THREE = "01930050-0000-7000-8000-000000000003"


def issuer(issuing: Issuing) -> Issuer:
    found = issuer_for(issuing.context)
    assert found is not None
    return found


async def issued_refs(issuing: Issuing) -> list[str]:
    return [item["key_ref"] for item in await issuing.items("dfx_key_issued")]


def test_no_key_without_room(store_dsn: str, tmp_path: Path) -> None:
    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                found = issuer(issuing)
                without = {key: value for key, value in request_entry().items() if key != "headroom_usd"}
                await found.observe(issuer_state([without, request_entry(REQUEST_TWO, headroom_usd=0)]))
                for at in (NOW, NOW + 5):
                    await found.tick(at)
                assert started.keys.documents() == []
                log = issuing.env.log()
                assert log.count(f"request_refused request_id={REQUEST} reason=no_headroom") == 1
                assert log.count(f"request_refused request_id={REQUEST_TWO} reason=no_headroom") == 1
                # the hub grants room: the key is created with it
                await found.observe(issuer_state([request_entry(headroom_usd=2.0)]))
                await found.tick(NOW + 10)
                assert [doc["limit"] for doc in started.keys.documents()] == [2.0]

    asyncio.run(main())


def test_one_live_key_per_device_until_the_hub_revokes_it(store_dsn: str, tmp_path: Path) -> None:
    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                found = issuer(issuing)
                # two requests for the same device in one state: only the first gets a key
                await found.observe(issuer_state([request_entry(), request_entry(REQUEST_TWO)]))
                await found.tick(NOW)
                [first] = await issued_refs(issuing)
                await found.tick(NOW + 5)
                assert len(started.keys.documents()) == 1
                log = issuing.env.log()
                assert log.count(f"request_refused request_id={REQUEST_TWO} reason=device_has_key") == 1
                # the hub lists the first key with `revoke`: the new request may be answered
                await found.observe(issuer_state([request_entry(REQUEST_TWO)], [key_entry(first, revoke=True)]))
                await found.tick(NOW + 10)
                refs = await issued_refs(issuing)
                assert len(refs) == 2
                assert started.keys.get(first) is None  # revoked in the same round
                assert [row[0] for row in await issuing.env.rows("SELECT key_ref FROM runner.dfx_key_issued")] == [
                    refs[1]
                ]

    asyncio.run(main())


def test_live_keys_per_organization_are_bounded(store_dsn: str, tmp_path: Path) -> None:
    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                issuing.context.config.dfx_key_max_per_org = 2
                found = issuer(issuing)
                requests = [
                    request_entry(REQUEST, device="odev"),
                    request_entry(REQUEST_TWO, device="odev2"),
                    request_entry(REQUEST_THREE, device="odev3"),
                    request_entry("01930050-0000-7000-8000-000000000004", device="odev4", org=OTHER_ORG),
                ]
                await found.observe(issuer_state(requests))
                await found.tick(NOW)
                await found.tick(NOW + 5)
                assert len(await issued_refs(issuing)) == 3  # two of the org, one of the other org
                log = issuing.env.log()
                assert log.count(f"request_refused request_id={REQUEST_THREE} reason=org_limit") == 1

    asyncio.run(main())


def test_live_keys_of_the_issuer_are_bounded_in_total(store_dsn: str, tmp_path: Path) -> None:
    """Requests of several organizations count together against the issuer's total."""

    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                issuing.context.config.dfx_key_max_keys = 2
                found = issuer(issuing)
                requests = [
                    request_entry(REQUEST, device="odev"),
                    request_entry(REQUEST_TWO, device="odev2", org=OTHER_ORG),
                    request_entry(REQUEST_THREE, device="odev3", org=pid("y/org")),
                ]
                await found.observe(issuer_state(requests))
                await found.tick(NOW)
                await found.tick(NOW + 5)
                first, _ = await issued_refs(issuing)
                assert len(started.keys.documents()) == 2
                assert issuing.env.log().count(f"request_refused request_id={REQUEST_THREE} reason=issuer_limit") == 1
                # a key the hub lists with `revoke` counts until it is deleted at the provider
                faults = faulty(issuing, {("DELETE", "/v1/keys/"): 500})
                delattr(issuing.context, "dfx_key_issuer")
                found = issuer(issuing)
                await found.observe(issuer_state(requests, [key_entry(first, revoke=True)]))
                await found.tick(NOW + 10)
                await found.tick(NOW + 80)
                assert len(await issued_refs(issuing)) == 2
                assert started.keys.get(first) is not None
                # deleted: the hub lists the requests still waiting, and the refused one is answered
                faults.faults = {}
                await found.tick(NOW + 140)
                assert started.keys.get(first) is None
                await found.observe(issuer_state(requests[1:]))
                await found.tick(NOW + 145)
                issued = await issuing.items("dfx_key_issued")
                assert [item["request_id"] for item in issued] == [REQUEST, REQUEST_TWO, REQUEST_THREE]
                assert len(started.keys.documents()) == 2

    asyncio.run(main())


def test_a_key_gone_at_the_provider_no_longer_counts(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key deleted at the provider by someone else (another issuer after a failover, a person) frees its place once
    the provider confirms it no longer has the key; a key the listing only did not reach keeps it."""

    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                issuing.context.config.dfx_key_max_keys = 1
                faults = faulty(issuing, {})
                found = issuer(issuing)
                await found.observe(issuer_state([request_entry()]))
                await found.tick(NOW)
                [first] = await issued_refs(issuing)
                waiting = issuer_state([request_entry(REQUEST_TWO, device="odev2")], [key_entry(first)])
                await found.observe(waiting)
                await found.tick(NOW + 61)
                refused = f"request_refused request_id={REQUEST_TWO} reason=issuer_limit"
                assert issuing.env.log().count(refused) == 1
                # the listing ends before it reaches the key: the provider still has it, the row stays
                monkeypatch.setattr(openrouter, "MAX_PAGES", 0)
                await found.tick(NOW + 122)
                monkeypatch.undo()
                assert len(await issued_rows(issuing)) == 1
                # deleted at the provider, but the read of the key fails: the row stays
                assert started.keys.delete(first)
                faults.faults = {("GET", f"/v1/keys/{first}"): 503}
                await found.tick(NOW + 183)
                await found.tick(NOW + 244)
                assert len(await issued_rows(issuing)) == 1
                log = issuing.env.log()
                assert log.count(f"prune_failed key_ref={first} reason=status_503") == 1
                # the provider answers that it does not know the key: the row goes, the waiting request is answered
                faults.faults = {}
                await found.tick(NOW + 305)
                assert await issued_rows(issuing) == []
                assert issuing.env.log().count(f"issued_dropped key_ref={first}") == 1
                await found.tick(NOW + 366)
                assert len(await issued_rows(issuing)) == 1
                assert len(started.keys.documents()) == 1

    asyncio.run(main())


def issued_rows(issuing: Issuing) -> Any:
    return issuing.env.rows("SELECT key_ref FROM runner.dfx_key_issued")


def granted_rows(issuing: Issuing) -> Any:
    return issuing.env.rows("SELECT value FROM runner.sync_state WHERE key = 'dfx_key_granted'")


def limit_of(issuing: Issuing, key_ref: str) -> float | None:
    key = issuing.double.keys.get(key_ref)
    assert key is not None
    return key.limit


def test_the_room_of_a_day_bounds_every_limit(store_dsn: str, tmp_path: Path) -> None:
    """The room of the day bounds the sum of the new limits and raises of all keys, across a restart of the daemon,
    and starts again on the next UTC day."""

    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                issuing.context.config.dfx_key_max_usd_per_day = 12
                found = issuer(issuing)
                await found.observe(issuer_state([request_entry(headroom_usd=1000.0)]))
                await found.tick(NOW)
                [ref] = await issued_refs(issuing)
                entry = key_entry(ref, headroom=1000.0)
                rounds = []
                for i in range(1, 5):
                    key = started.keys.get(ref)
                    limit = limit_of(issuing, ref)
                    assert key is not None
                    assert limit is not None
                    started.keys.charge(key, limit - key.usage)  # the whole room is spent
                    await found.observe(issuer_state([], [entry]))
                    await found.tick(NOW + 61 * i)
                    key = started.keys.get(ref)
                    assert key is not None
                    rounds.append((round(key.usage, 6), key.limit))
                assert rounds == [(5.0, 10.0), (10.0, 12.0), (12.0, 12.0), (12.0, 12.0)]
                day = time_text(NOW)[:10]
                assert await granted_rows(issuing) == [(f"{day} 12000000",)]
                assert issuing.env.log().count(f"day_limit day={day}") == 1
                # no new key either, also after a restart of the daemon
                waiting = issuer_state([request_entry(REQUEST_TWO, device="odev2", headroom_usd=1.0)], [entry])
                await found.observe(waiting)
                await found.tick(NOW + 300)
                delattr(issuing.context, "dfx_key_issuer")
                again = issuer(issuing)
                assert again is not found
                await again.observe(waiting)
                await again.tick(NOW + 400)
                assert len(started.keys.documents()) == 1
                refused = f"request_refused request_id={REQUEST_TWO} reason=day_limit"
                assert issuing.env.log().count(refused) == 2  # once per daemon
                # the next UTC day: the waiting request gets its key, the listed key its room again
                tomorrow = NOW + 86_400
                await again.tick(tomorrow)
                assert len(await issued_refs(issuing)) == 2
                assert limit_of(issuing, ref) == 17.0
                assert await granted_rows(issuing) == [(f"{time_text(tomorrow)[:10]} 6000000",)]
                # a lower limit takes no room
                await again.observe(issuer_state([], [key_entry(ref, headroom=1.0)]))
                await again.tick(tomorrow + 61)
                assert limit_of(issuing, ref) == 13.0
                assert await granted_rows(issuing) == [(f"{time_text(tomorrow)[:10]} 6000000",)]

    asyncio.run(main())


def test_a_raise_counts_before_the_change_and_once(store_dsn: str, tmp_path: Path) -> None:
    """A raise whose answer is lost counts all the same; repeating it counts nothing more."""

    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                faults = faulty(issuing, {})
                found = issuer(issuing)
                await found.observe(issuer_state([request_entry(headroom_usd=1000.0)]))
                await found.tick(NOW)
                [ref] = await issued_refs(issuing)
                key = started.keys.get(ref)
                assert key is not None
                started.keys.charge(key, 5.0)
                faults.faults = {("PATCH", "/v1/keys/"): None}
                await found.observe(issuer_state([], [key_entry(ref, headroom=1000.0)]))
                await found.tick(NOW + 61)
                assert limit_of(issuing, ref) == 5.0
                day = time_text(NOW)[:10]
                assert await granted_rows(issuing) == [(f"{day} 10000000",)]
                assert issuing.env.log().count(f"update_failed key_ref={ref} reason=") == 1
                faults.faults = {}
                await found.tick(NOW + 122)
                assert limit_of(issuing, ref) == 10.0
                assert await granted_rows(issuing) == [(f"{day} 10000000",)]

    asyncio.run(main())


def test_a_new_key_lowered_and_raised_back_counts_once(store_dsn: str, tmp_path: Path) -> None:
    """The limit a new key was issued with counts as its highest counted limit: lowered and raised back to it, the key
    takes no further room of the day; a raise above it counts only the difference."""

    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                found = issuer(issuing)
                await found.observe(issuer_state([request_entry(headroom_usd=1000.0)]))
                await found.tick(NOW)
                [ref] = await issued_refs(issuing)
                day = time_text(NOW)[:10]
                assert limit_of(issuing, ref) == 5.0
                assert await granted_rows(issuing) == [(f"{day} 5000000",)]
                # lowered
                await found.observe(issuer_state([], [key_entry(ref, headroom=1.0)]))
                await found.tick(NOW + 61)
                assert limit_of(issuing, ref) == 1.0
                # raised back to the limit it was issued with: nothing more counts
                await found.observe(issuer_state([], [key_entry(ref, headroom=1000.0)]))
                await found.tick(NOW + 122)
                assert limit_of(issuing, ref) == 5.0
                assert await granted_rows(issuing) == [(f"{day} 5000000",)]
                # spent and raised above it: only the difference counts
                key = started.keys.get(ref)
                assert key is not None
                started.keys.charge(key, 2.0)
                await found.tick(NOW + 183)
                assert limit_of(issuing, ref) == 7.0
                assert await granted_rows(issuing) == [(f"{day} 7000000",)]
                # the key's row goes: so does its counted limit
                await found.forget(ref)
                assert ref not in found.counted

    asyncio.run(main())


def test_an_unreadable_record_of_the_day_grants_no_room(store_dsn: str, tmp_path: Path) -> None:
    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                unlimited, _ = started.keys.create({"name": "dfx-without-limit", "limit": None})
                async with session(issuing.context.pool) as conn, conn.transaction():
                    await set_state(conn, "dfx_key_granted", "not a record")
                found = issuer(issuing)
                await found.observe(issuer_state([request_entry()], [key_entry(unlimited.hash)]))
                await found.tick(NOW)
                assert await issued_refs(issuing) == []
                assert limit_of(issuing, unlimited.hash) == 0.0  # a key without a limit gets no room above its spend
                log = issuing.env.log()
                assert log.count(f"request_refused request_id={REQUEST} reason=day_limit") == 1
                assert log.count(f"day_limit day={time_text(NOW)[:10]}") == 1
                # a record of an earlier day leaves the whole room of this one
                async with session(issuing.context.pool) as conn, conn.transaction():
                    await set_state(conn, "dfx_key_granted", "2000-01-01 999000000")
                await found.tick(NOW + 61)
                assert len(await issued_refs(issuing)) == 1
                assert limit_of(issuing, unlimited.hash) == 1.0
                assert await granted_rows(issuing) == [(f"{time_text(NOW)[:10]} 1250000",)]

    asyncio.run(main())


def test_a_key_not_named_for_the_issuer_is_never_touched(store_dsn: str, tmp_path: Path) -> None:
    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                platform, _ = started.keys.create({"name": "platform", "limit": None})
                found = issuer(issuing)
                await found.observe(issuer_state([], [key_entry(platform.hash, disabled=True, revoke=True)]))
                await found.tick(NOW)
                await found.observe(issuer_state([], [key_entry(platform.hash, revoke=True)]))
                await found.tick(NOW + 61)
                document = started.keys.get(platform.hash)
                assert document is not None
                assert (document.disabled, document.limit) == (False, None)
                assert await issuing.items("dfx_key_usage") == []
                assert key_calls(started, platform.hash) == 1  # read once for its name, then left alone
                assert issuing.env.log().count(f"key_refused key_ref={platform.hash} reason=foreign") == 1

    asyncio.run(main())


def test_the_sweep_deletes_dfx_keys_nobody_lists(store_dsn: str, tmp_path: Path) -> None:
    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                stray, _ = started.keys.create({"name": "dfx-left-by-another-issuer", "limit": 1})
                listed, _ = started.keys.create({"name": "dfx-listed", "limit": 1})
                other, _ = started.keys.create({"name": "platform", "limit": None})
                found = issuer(issuing)
                # not elected (no `dfx_keys` in the state): no sweep at all
                await found.observe(FALLBACK)
                await found.tick(NOW)
                await found.tick(NOW + SWEEP_AFTER_S + 100)
                assert len(started.keys.documents()) == 3
                # elected: a key nobody lists is deleted after 10 min, a requested or listed one never
                state = issuer_state([request_entry()], [key_entry(listed.hash)])
                await found.observe(state)
                start = NOW + 1000
                await found.tick(start)
                [issued] = await issued_refs(issuing)
                await found.tick(start + SWEEP_AFTER_S - 60)
                assert started.keys.get(stray.hash) is not None
                await found.tick(start + SWEEP_AFTER_S)
                assert started.keys.get(stray.hash) is None
                assert started.keys.get(listed.hash) is not None
                assert started.keys.get(other.hash) is not None
                assert started.keys.get(issued) is not None
                # the issued key that the hub then forgets (neither requested nor listed) goes too, with its row
                await found.observe(issuer_state([], [key_entry(listed.hash)]))
                await found.tick(start + SWEEP_AFTER_S + 60)
                await found.tick(start + 2 * SWEEP_AFTER_S + 120)
                assert started.keys.get(issued) is None
                assert await issuing.env.rows("SELECT key_ref FROM runner.dfx_key_issued") == []
                log = issuing.env.log()
                assert log.count(f"orphan_swept key_ref={stray.hash}") == 1
                assert log.count(f"orphan_swept key_ref={issued}") == 1

    asyncio.run(main())


def test_sweep_failures_are_logged_once(store_dsn: str, tmp_path: Path) -> None:
    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                stray, _ = started.keys.create({"name": "dfx-stray", "limit": 1})
                faults = faulty(issuing, {("GET", "/v1/keys"): 503})
                found = issuer(issuing)
                await found.observe(issuer_state())
                for minute in range(3):
                    await found.tick(NOW + 60 * minute)
                faults.faults = {("DELETE", "/v1/keys/"): 500}
                for minute in range(3, 16):
                    await found.tick(NOW + 60 * minute)
                assert started.keys.get(stray.hash) is not None
                faults.faults = {}
                await found.tick(NOW + 60 * 16)
                assert started.keys.get(stray.hash) is None
                log = issuing.env.log()
                assert log.count("sweep_failed reason=status_503") == 1
                assert log.count(f"delete_failed key_ref={stray.hash} reason=status_500") == 1

    asyncio.run(main())


def test_the_logged_memory_is_bounded(store_dsn: str, tmp_path: Path) -> None:
    async def main() -> None:
        with double() as started:
            async with issuer_env(store_dsn, started, tmp_path) as issuing:
                found = issuer(issuing)
                found.logged = {("x", str(i)) for i in range(10_000)}
                found.once(("y",), "bounded")
                assert found.logged == {("y",)}
                assert "runner.dfxkeys bounded" in issuing.env.log()

    asyncio.run(main())
