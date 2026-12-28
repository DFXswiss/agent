"""U-RUN-09 (credential cache, second program's direct access): `cache.put_renewal` - the renewal write of the one
renewing device without a request - and `cache.open_record` - the body of a given record - against the hub double of
the kit (`CredHub`: contract check of every body, author signature, `CK` epoch, `expected_version`, and the renewal
rule the hub must keep: only `openai_subscription`, only for an owner it names this device for).

The runner's cache, store and keys are real; the record kinds of the family are in the closed list of credential kinds
(`crypto.credential.KINDS`, `common.json`, #1071).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from agent_runner.credentials import cache
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.crypto.ids import uuid7
from agent_runner.sync.http import HubRefusal

from .kit import ALICE, Env, kit_env, make_record, pid

KIND = "openai_subscription"
Body = Callable[[Env], Awaitable[None]]


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await body(env)

    asyncio.run(main())


def login(**changes: Any) -> dict[str, Any]:
    return {
        "token": "access-one",
        "refresh_token": "refresh-one",
        "account_id": "acct-1",
        "expires_at": "2026-12-14T10:00:00.000Z",
        "kind": "oauth_login",
        **changes,
    }


async def stored(env: Env) -> dict[str, Any]:
    """The owner's current record, fetched and cached; the hub's current record of the kind is version 1."""
    env.hub.records[(ALICE, KIND)] = make_record(login(), kind=KIND)
    await env.add_ck()
    found = await cache.fetch(env.context, ALICE, KIND)
    assert found is not None
    return found


async def next_version(env: Env, record: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return await cache.seal(env.context, ALICE, KIND, record["header"]["id"], version=1, body=login(**changes))


def puts(env: Env) -> list[Any]:
    return [r.body for r in env.hub.requests if r.method == "PUT"]


def test_a_renewal_is_written_without_a_request_cached_at_once_and_told(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[tuple[str, str]] = []

    async def listener(owner: str, kind: str) -> None:
        told.append((owner, kind))

    async def body(env: Env) -> None:
        record = await stored(env)
        env.hub.renewers.add(ALICE)
        cache.subscribe_stored(env.context, listener)
        sealed = await next_version(env, record, token="access-two", refresh_token="refresh-two")
        assert await cache.put_renewal(env.context, ALICE, KIND, sealed, 1) == 2
        [put] = puts(env)
        assert (put["renewal"], put["expected_version"], "request_id" in put) == (True, 1, False)
        assert put["record"] == sealed
        assert env.hub.records[(ALICE, KIND)] == sealed
        assert env.hub.records[(ALICE, KIND)]["header"]["author"] == pid("rdev")
        assert [(owner, kind, version, row) for owner, kind, version, row in await env.cache_rows()] == [
            (ALICE, KIND, 2, sealed)
        ]
        assert told == [(ALICE, KIND)]
        assert f"runner.credentials stored owner={ALICE} kind={KIND} version=2 renewal=true" in env.log()
        for secret in ("access-two", "refresh-two"):
            assert secret not in env.log()
        async with cache.opened(env.context, ALICE, KIND) as opened:
            assert (opened["token"], opened["refresh_token"]) == ("access-two", "refresh-two")

    run(store_dsn, body)


def test_a_version_conflict_is_none_and_changes_nothing(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env) -> None:
        record = await stored(env)
        env.hub.renewers.add(ALICE)
        newer = make_record(login(refresh_token="newer"), kind=KIND, version=2, record_id=record["header"]["id"])
        env.hub.records[(ALICE, KIND)] = newer  # another write reached the hub first
        sealed = await next_version(env, record)
        assert await cache.put_renewal(env.context, ALICE, KIND, sealed, 1) is None
        assert env.hub.records[(ALICE, KIND)] == newer
        assert [(version, row) for _o, _k, version, row in await env.cache_rows()] == [(1, record)]

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("renewer", "epoch", "refusal", "code"),
    [
        (True, 2, None, "epoch_stale"),  # the owner's CK rotated at the hub: the record is under an older epoch
        (False, 1, None, "forbidden"),  # the hub names another device for the owner
        (True, 1, (200, {"version": True}), "response_invalid"),
        (True, 1, (200, {"version": 0}), "response_invalid"),
        (True, 1, (200, {}), "response_invalid"),
    ],
)
def test_any_other_answer_is_a_refusal_and_caches_nothing(
    *,
    store_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
    renewer: bool,
    epoch: int,
    refusal: tuple[int, dict[str, Any]] | None,
    code: str,
) -> None:
    told: list[tuple[str, str]] = []

    async def listener(owner: str, kind: str) -> None:
        told.append((owner, kind))

    async def body(env: Env) -> None:
        record = await stored(env)
        if renewer:
            env.hub.renewers.add(ALICE)
        if refusal is not None:
            env.hub.put_refusals.append(refusal)
        env.hub.ck_epoch = epoch
        cache.subscribe_stored(env.context, listener)
        with pytest.raises(CredentialUnavailable) as failed:
            await cache.put_renewal(env.context, ALICE, KIND, await next_version(env, record), 1)
        assert (failed.value.reason, failed.value.code) == ("refused", code)
        assert [(version, row) for _o, _k, version, row in await env.cache_rows()] == [(1, record)]
        assert told == []

    run(store_dsn, body)


def test_the_hub_takes_a_renewal_only_of_the_subscription_login(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        env.hub.records[(ALICE, "openai_api_key")] = make_record({"key": "k-1"}, kind="openai_api_key")
        record = await cache.fetch(env.context, ALICE, "openai_api_key")
        assert record is not None
        sealed = await cache.seal(env.context, ALICE, "openai_api_key", record["header"]["id"], version=1, body={})
        with pytest.raises(CredentialUnavailable) as failed:
            await cache.put_renewal(env.context, ALICE, "openai_api_key", sealed, 1)
        assert failed.value.code == "forbidden"

    run(store_dsn, body)


def test_open_record_opens_a_given_record_of_the_owner(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env) -> None:
        record = await stored(env)
        replaced = make_record(login(note="kept"), kind=KIND, version=1)  # never cached: given by the caller
        assert await cache.open_record(env.context, ALICE, KIND, replaced) == login(note="kept")
        assert await cache.open_record(env.context, ALICE, KIND, record) == login()
        sealed = await next_version(env, record, token="access-two")  # authored by this device
        assert (await cache.open_record(env.context, ALICE, KIND, sealed))["token"] == "access-two"

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda: make_record(login(), kind=KIND, author="bob"), "invalid"),  # an author not eligible for the CK
        (lambda: make_record(login(), kind="github"), "invalid"),  # a record of another kind
        (lambda: make_record(login(), kind=KIND, key=b"\x01" * 32), "invalid"),  # does not open under the CK
        (lambda: make_record([1, 2], kind=KIND), "invalid"),  # type: ignore[arg-type]  # no object
        (lambda: {"header": {"v": 9}}, "invalid"),
        (lambda: make_record(login(), kind=KIND, epoch=2), "key_missing"),  # no CK of the record's epoch
    ],
)
def test_open_record_refuses_what_cannot_be_used(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, make: Callable[[], Any], reason: str
) -> None:
    async def body(env: Env) -> None:
        await env.add_ck()
        with pytest.raises(CredentialUnavailable) as failed:
            await cache.open_record(env.context, ALICE, KIND, make())
        assert failed.value.reason == reason
        assert "access-one" not in env.log()

    run(store_dsn, body)


def _ids(rows: list[tuple[Any, ...]]) -> list[tuple[int, str]]:
    return [(version, row["header"]["id"]) for _owner, _kind, version, row in rows]


def test_another_record_of_the_login_at_a_lower_version_takes_the_cached_ones_place(store_dsn: str) -> None:
    """Second review of #2302, finding 2: the owner's login of version 12 is cached; it moved away, and another login
    moved to the owner as version 2, while this device missed the `404` between them. The fetch takes the new record
    in the cached one's place, though its version is lower: another ID is another record, not a rollback - opened for a
    provisioning and renewed as the new record. An older version of that same record stays refused."""

    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.records[(ALICE, KIND)] = make_record(login(token="access-former"), kind=KIND, version=12)
        await cache.fetch(env.context, ALICE, KIND)
        moved_in = make_record(login(token="access-moved-in"), kind=KIND, version=2)
        record_id = moved_in["header"]["id"]
        env.hub.records[(ALICE, KIND)] = moved_in
        assert await cache.fetch(env.context, ALICE, KIND) == moved_in
        assert _ids(await env.cache_rows()) == [(2, record_id)]
        assert f"runner.credentials record_changed owner={ALICE} kind={KIND} version=2" in env.log()
        async with cache.opened_header(env.context, ALICE, KIND) as (header, opened):
            assert (header["id"], opened["token"]) == (record_id, "access-moved-in")
        env.hub.records[(ALICE, KIND)] = make_record(login(), kind=KIND, version=1, record_id=record_id)
        with pytest.raises(RecordRefused) as refused:
            await cache.fetch(env.context, ALICE, KIND)
        assert refused.value.code == "version_conflict"
        assert _ids(await env.cache_rows()) == [(2, record_id)]
        # the renewal of the new record: its next version, cached as that record
        env.hub.records[(ALICE, KIND)] = moved_in
        env.hub.renewers.add(ALICE)
        sealed = await cache.seal(env.context, ALICE, KIND, record_id, version=2, body=login(token="access-three"))
        assert await cache.put_renewal(env.context, ALICE, KIND, sealed, 2) == 3
        assert _ids(await env.cache_rows()) == [(3, record_id)]
        async with cache.opened(env.context, ALICE, KIND) as opened:
            assert opened["token"] == "access-three"

    run(store_dsn, body)


def test_another_record_of_the_first_program_at_a_lower_version_becomes_the_one_meant(store_dsn: str) -> None:
    """Review 1 of #3322: the owner took the own use from the subscription A of version 12 and gave it to another one, B
    of version 2. The guard of the form without an ID compares versions of the same record only: B is another record
    and becomes the one meant here, and A, which still exists, stays cached under its ID. An older version of either
    record stays refused, and A in its cached version is taken again."""
    kind = "claude_subscription"

    def body_of(token: str) -> dict[str, Any]:
        return {"token": token}

    async def body(env: Env) -> None:
        async def refused(record: dict[str, Any]) -> str:
            env.hub.records[(ALICE, kind)] = record
            with pytest.raises(RecordRefused) as failed:
                await cache.fetch(env.context, ALICE, kind)
            return failed.value.code

        async def versions() -> dict[str, int]:
            return dict(await env.rows("SELECT id::text, version FROM runner.subscription_cache"))

        await env.add_ck()
        former = make_record(body_of("token-a"), kind=kind, version=12)
        other = make_record(body_of("token-b"), kind=kind, version=2)
        former_id, other_id = former["header"]["id"], other["header"]["id"]
        env.hub.records[(ALICE, kind)] = former
        assert await cache.fetch(env.context, ALICE, kind) == former
        env.hub.records[(ALICE, kind)] = other
        assert await cache.fetch(env.context, ALICE, kind) == other
        assert _ids(await env.cache_rows()) == [(2, other_id)]
        assert await versions() == {former_id: 12, other_id: 2}
        assert f"runner.credentials record_changed owner={ALICE} kind={kind} version=2" in env.log()
        older = make_record(body_of("token-b"), kind=kind, version=1, record_id=other_id)
        assert await refused(older) == "version_conflict"
        older = make_record(body_of("token-a"), kind=kind, version=11, record_id=former_id)
        assert await refused(older) == "version_conflict"
        assert _ids(await env.cache_rows()) == [(2, other_id)]
        assert await versions() == {former_id: 12, other_id: 2}
        env.hub.records[(ALICE, kind)] = former
        assert await cache.fetch(env.context, ALICE, kind) == former
        assert _ids(await env.cache_rows()) == [(12, former_id)]

    run(store_dsn, body)


def test_a_write_of_another_record_replaces_the_cached_one_whose_move_was_missed(store_dsn: str) -> None:
    """The same with the device's own write: the cache holds the former login of version 12 and the hub another one of
    version 2 this device has not fetched; the write of that record's version 3 (`put_renewal`, as `put`) is cached in
    the former one's place - the guard by version would keep the former login for good."""

    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.records[(ALICE, KIND)] = make_record(login(token="access-former"), kind=KIND, version=12)
        await cache.fetch(env.context, ALICE, KIND)
        moved_in = make_record(login(token="access-moved-in"), kind=KIND, version=2)
        env.hub.records[(ALICE, KIND)] = moved_in
        env.hub.renewers.add(ALICE)
        record_id = moved_in["header"]["id"]
        sealed = await cache.seal(env.context, ALICE, KIND, record_id, version=2, body=login(token="access-three"))
        assert await cache.put_renewal(env.context, ALICE, KIND, sealed, 2) == 3
        assert _ids(await env.cache_rows()) == [(3, record_id)]

    run(store_dsn, body)


def test_the_answer_of_an_earlier_fetch_never_replaces_that_of_a_later_one(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fetches of one record run one after the other (`cache._fetch_lock`): a first fetch reads the former login
    and is held before it caches it; the record changes at the hub and a second fetch starts. The second reads the
    hub only after the first cached what it read, so the newer record is the one that stays - a fetch whose answer
    arrives late never puts the former login back in the place of the one that replaced it."""

    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.records[(ALICE, KIND)] = make_record(login(token="access-former"), kind=KIND, version=12)
        real, held, release = cache.verify_record, asyncio.Event(), asyncio.Event()
        calls: list[str] = []

        async def verify(context: Any, owner: str, kind: str, record: Any) -> Any:
            calls.append(record["header"]["id"])
            if len(calls) == 1:
                held.set()
                await release.wait()
            return await real(context, owner, kind, record)

        monkeypatch.setattr(cache, "verify_record", verify)
        first = asyncio.create_task(cache.fetch(env.context, ALICE, KIND))
        await held.wait()
        moved_in = make_record(login(token="access-moved-in"), kind=KIND, version=2)
        env.hub.records[(ALICE, KIND)] = moved_in
        second = asyncio.create_task(cache.fetch(env.context, ALICE, KIND))
        await asyncio.wait({second}, timeout=0.2)
        assert not second.done()  # it waits for the first fetch's lock, before its read of the hub
        assert len(calls) == 1
        release.set()
        await first
        assert await second == moved_in
        assert _ids(await env.cache_rows()) == [(2, moved_in["header"]["id"])]

    run(store_dsn, body)


def test_the_purge_of_an_empty_slot_never_deletes_a_record_cached_after_its_read(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2311 at 6c03a8e4, L2: `cache.current_slot` reads the hub and purges on its `404` under the record's
    fetch lock. Its read finds no record and is held before the purge; a new record appears at the hub and a fetch of
    it starts - it waits for the lock, so the purge runs first and the fetch caches the new record after it. The
    purge never deletes a record cached after its read."""

    async def body(env: Env) -> None:
        await env.add_ck()
        client = env.sync.client
        real, held, release = client.request, asyncio.Event(), asyncio.Event()

        async def request(method: str, target: str, *args: Any, **kwargs: Any) -> Any:
            try:
                return await real(method, target, *args, **kwargs)
            except HubRefusal:
                if method == "GET" and not held.is_set():
                    held.set()
                    await release.wait()  # the slot's read answered `404`, its purge not yet decided
                raise

        monkeypatch.setattr(client, "request", request)
        slot = asyncio.create_task(cache.current_slot(env.context, ALICE, KIND))
        await held.wait()
        appeared = make_record(login(token="access-new"), kind=KIND, version=1)
        env.hub.records[(ALICE, KIND)] = appeared
        fetching = asyncio.create_task(cache.fetch(env.context, ALICE, KIND))
        await asyncio.wait({fetching}, timeout=0.2)
        assert not fetching.done()  # it waits for the slot's lock
        release.set()
        version, _new_id = await slot
        assert version == 0
        assert await fetching == appeared
        assert _ids(await env.cache_rows()) == [(1, appeared["header"]["id"])]

    run(store_dsn, body)


def test_a_login_opened_while_another_record_replaces_it_names_the_record_of_its_secret(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2311 at 1c9925ac, L1 and C1, with the real cache: the owner's login A of version 1 is cached and
    opened; while it is open a fetch puts another record B of version 1 in its place (a login moved away and another
    one moved in). What the opening answers (`access.owner_opened`, the record of a provisioning's stamp) is A's ID
    with A's secret - never B's ID with A's secret, which would make the next renewal take B for held. The next
    opening answers B with B's secret, and its ID differs from the one the gateway holds, so B gets provisioned."""
    from types import SimpleNamespace  # noqa: PLC0415

    from agent_runner.model import access  # noqa: PLC0415

    async def body(env: Env) -> None:
        await env.add_ck()
        former = make_record(login(token="access-a"), kind=KIND, version=1)
        env.hub.records[(ALICE, KIND)] = former
        await cache.fetch(env.context, ALICE, KIND)
        moved_in = make_record(login(token="access-b"), kind=KIND, version=1)
        real = cache._open
        replaced: list[bool] = []

        async def opening(context: Any, owner: str, kind: str, record: object) -> dict[str, Any]:
            opened_body = await real(context, owner, kind, record)
            if not replaced:
                replaced.append(True)
                env.hub.records[(ALICE, KIND)] = moved_in
                assert await cache.fetch(context, owner, kind) == moved_in  # B in A's place, while A is open
            return opened_body

        monkeypatch.setattr(cache, "_open", opening)
        session_env = SimpleNamespace(context=env.context, log=lambda _text: None)
        held = await access.owner_opened(session_env, ALICE, KIND)
        assert isinstance(held, access.Opened)
        assert (held.secret, held.version, held.record) == ("access-a", 1, former["header"]["id"])
        assert _ids(await env.cache_rows()) == [(1, moved_in["header"]["id"])]
        renewed = await access.owner_opened(session_env, ALICE, KIND)
        assert isinstance(renewed, access.Opened)
        assert (renewed.secret, renewed.version, renewed.record) == ("access-b", 1, moved_in["header"]["id"])
        # the comparison of `gateways.owner_target`: the cached record is another one than the held stamp names
        async with env.pool.connection() as conn:
            assert access.record_of(await cache.cached(conn, ALICE, KIND)) != held.record

    run(store_dsn, body)


def test_a_late_fetch_never_replaces_a_record_this_device_wrote_after_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2311, D1: a fetch reads the former login and is held before it caches it; the former login is
    deleted at the hub and this device writes a new record (a new ID, version 1). The write and its caching wait for
    the fetch's lock (`cache._fetch_lock`, held by `put` and `put_renewal` around the hub's write and `_written`), so
    the fetch caches the former login first and the write then takes its place: the cache keeps the new record, never
    the former one the late fetch read."""

    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.records[(ALICE, KIND)] = make_record(login(token="access-former"), kind=KIND, version=1)
        env.hub.renewers.add(ALICE)
        real, held, release = cache.verify_record, asyncio.Event(), asyncio.Event()
        calls: list[str] = []

        async def verify(context: Any, owner: str, kind: str, record: Any) -> Any:
            calls.append(record["header"]["id"])
            if len(calls) == 1:
                held.set()
                await release.wait()
            return await real(context, owner, kind, record)

        monkeypatch.setattr(cache, "verify_record", verify)
        fetching = asyncio.create_task(cache.fetch(env.context, ALICE, KIND))
        await held.wait()
        del env.hub.records[(ALICE, KIND)]  # the former login deleted at the hub
        new_id = str(uuid7())
        written = await cache.seal(env.context, ALICE, KIND, new_id, version=0, body=login(token="access-new"))
        writing = asyncio.create_task(cache.put_renewal(env.context, ALICE, KIND, written, 0))
        await asyncio.wait({writing}, timeout=0.2)
        assert not writing.done()  # it waits for the fetch's lock before it writes
        release.set()
        await fetching
        assert await writing == 1
        assert _ids(await env.cache_rows()) == [(1, new_id)]
        async with cache.opened(env.context, ALICE, KIND) as opened:
            assert opened["token"] == "access-new"

    run(store_dsn, body)
