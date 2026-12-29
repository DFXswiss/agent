"""U-RUN-09 (credential cache, second program's direct access): `cache.put_renewal` - the renewal write of the one
renewing device without a request - and `cache.open_record` - the body of a given record - against the hub double of
the kit (`CredHub`: contract check of every body, author signature, `CK` epoch, `expected_version`, and the renewal
rule the hub must keep: only a subscription, only for an owner it names this device for).
Every case runs for both kinds.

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
from tests.platform.kind_cases import each_kind

from .kit import ALICE, Env, kit_env, make_record, pid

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


async def stored(env: Env, kind: str) -> dict[str, Any]:
    """The owner's current record, fetched and cached; the hub's current record of the kind is version 1."""
    env.hub.records[(ALICE, kind)] = make_record(login(), kind=kind)
    await env.add_ck()
    found = await cache.fetch(env.context, ALICE, kind)
    assert found is not None
    return found


async def next_version(env: Env, record: dict[str, Any], kind: str, **changes: Any) -> dict[str, Any]:
    return await cache.seal(env.context, ALICE, kind, record["header"]["id"], version=1, body=login(**changes))


def puts(env: Env) -> list[Any]:
    return [r.body for r in env.hub.requests if r.method == "PUT"]


@each_kind()
def test_a_renewal_is_written_without_a_request_cached_at_once_and_told(
    store_dsn: str, subscription_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[tuple[str, str]] = []

    async def listener(owner: str, kind: str) -> None:
        told.append((owner, kind))

    async def body(env: Env) -> None:
        record = await stored(env, subscription_kind)
        env.hub.renewers.add(ALICE)
        cache.subscribe_stored(env.context, listener)
        sealed = await next_version(env, record, subscription_kind, token="access-two", refresh_token="refresh-two")
        assert await cache.put_renewal(env.context, ALICE, subscription_kind, sealed, 1, sig=record["sig"]) == 2
        [put] = puts(env)
        assert (put["renewal"], put["expected_version"], "request_id" in put) == (True, 1, False)
        assert put["record"] == sealed
        assert env.hub.records[(ALICE, subscription_kind)] == sealed
        assert env.hub.records[(ALICE, subscription_kind)]["header"]["author"] == pid("rdev")
        assert [(owner, kind, version, row) for owner, kind, version, row in await env.cache_rows()] == [
            (ALICE, subscription_kind, 2, sealed)
        ]
        assert told == [(ALICE, subscription_kind)]
        assert f"runner.credentials stored owner={ALICE} kind={subscription_kind} version=2 renewal=true" in env.log()
        for secret in ("access-two", "refresh-two"):
            assert secret not in env.log()
        async with cache.opened(env.context, ALICE, subscription_kind) as opened:
            assert (opened["token"], opened["refresh_token"]) == ("access-two", "refresh-two")

    run(store_dsn, body)


@each_kind()
@pytest.mark.parametrize("older", [False, True])
def test_a_write_replaces_only_the_record_with_the_signature_it_read(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, subscription_kind: str, older: bool
) -> None:
    """A record deleted and created again under its ID has the same version: the renewal names the signature it read and
    leaves the new one alone. A hub from before the field points at the body and is asked once more without it."""

    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        env.hub.records[(ALICE, subscription_kind)] = make_record(login(), kind=subscription_kind)
        record = await cache.fetch(env.context, ALICE, subscription_kind)
        assert record is not None
        record_id = record["header"]["id"]
        sealed = await cache.seal(
            env.context, ALICE, subscription_kind, record_id, version=1, body=login(token="access-two")
        )
        if older:
            env.hub.put_refusals.append((400, {"error": "request_invalid", "detail": {"pointers": [""]}}))
        else:
            again = make_record(login(token="access-again"), kind=subscription_kind, record_id=record_id)
            env.hub.records[(ALICE, subscription_kind)] = again
            assert await cache.put_renewal(env.context, ALICE, subscription_kind, sealed, 1, sig=record["sig"]) is None
            assert env.hub.records[(ALICE, subscription_kind)] == again
            env.hub.records[(ALICE, subscription_kind)] = record
        assert await cache.put_renewal(env.context, ALICE, subscription_kind, sealed, 1, sig=record["sig"]) == 2
        assert [put.get("expected_sig") for put in puts(env)] == [record["sig"], None if older else record["sig"]]

    run(store_dsn, body)


@each_kind()
@pytest.mark.parametrize("older", [0, 1, 2])
def test_a_renewal_says_so_unless_the_hub_is_from_before_the_word(
    store_dsn: str, subscription_kind: str, older: int
) -> None:
    """The hub ends the older claims of other devices for a login the provider gave (`renewed`, ADR-092 section 2). A
    hub from before the word is asked again without it and still compares the signature; one from before that as well is
    asked with neither."""

    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        env.hub.records[(ALICE, subscription_kind)] = make_record(login(), kind=subscription_kind)
        record = await cache.fetch(env.context, ALICE, subscription_kind)
        assert record is not None
        record_id, renewed = record["header"]["id"], login(token="access-two")
        sealed = await cache.seal(env.context, ALICE, subscription_kind, record_id, version=1, body=renewed)
        for _refusal in range(older):
            env.hub.put_refusals.append((400, {"error": "request_invalid", "detail": {"pointers": [""]}}))
        sig = record["sig"]
        assert await cache.put_renewal(env.context, ALICE, subscription_kind, sealed, 1, sig=sig, renewed=True) == 2
        asked = [(put.get("renewed"), put.get("expected_sig")) for put in puts(env)]
        assert asked == [(True, record["sig"]), (None, record["sig"]), (None, None)][: older + 1]

    run(store_dsn, body)


@each_kind()
def test_a_version_conflict_is_none_and_changes_nothing(
    store_dsn: str, subscription_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env) -> None:
        record = await stored(env, subscription_kind)
        env.hub.renewers.add(ALICE)
        newer = make_record(
            login(refresh_token="newer"), kind=subscription_kind, version=2, record_id=record["header"]["id"]
        )
        env.hub.records[(ALICE, subscription_kind)] = newer  # another write reached the hub first
        sealed = await next_version(env, record, subscription_kind)
        assert await cache.put_renewal(env.context, ALICE, subscription_kind, sealed, 1, sig=record["sig"]) is None
        assert env.hub.records[(ALICE, subscription_kind)] == newer
        assert [(version, row) for _o, _k, version, row in await env.cache_rows()] == [(1, record)]

    run(store_dsn, body)


@each_kind()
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
    subscription_kind: str,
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
        record = await stored(env, subscription_kind)
        if renewer:
            env.hub.renewers.add(ALICE)
        if refusal is not None:
            env.hub.put_refusals.append(refusal)
        env.hub.ck_epoch = epoch
        cache.subscribe_stored(env.context, listener)
        with pytest.raises(CredentialUnavailable) as failed:
            await cache.put_renewal(
                env.context,
                ALICE,
                subscription_kind,
                await next_version(env, record, subscription_kind),
                1,
                sig=record["sig"],
            )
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
            await cache.put_renewal(env.context, ALICE, "openai_api_key", sealed, 1, sig=record["sig"])
        assert failed.value.code == "forbidden"

    run(store_dsn, body)


@each_kind()
def test_open_record_opens_a_given_record_of_the_owner(
    store_dsn: str, subscription_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env) -> None:
        record = await stored(env, subscription_kind)
        replaced = make_record(
            login(note="kept"), kind=subscription_kind, version=1
        )  # never cached: given by the caller
        assert await cache.open_record(env.context, ALICE, subscription_kind, replaced) == login(note="kept")
        assert await cache.open_record(env.context, ALICE, subscription_kind, record) == login()
        sealed = await next_version(env, record, subscription_kind, token="access-two")  # authored by this device
        assert (await cache.open_record(env.context, ALICE, subscription_kind, sealed))["token"] == "access-two"

    run(store_dsn, body)


@each_kind()
@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda kind: make_record(login(), kind=kind, author="bob"), "invalid"),  # an author not eligible for the CK
        (lambda _kind: make_record(login(), kind="github"), "invalid"),  # a record of another kind
        (lambda kind: make_record(login(), kind=kind, key=b"\x01" * 32), "invalid"),  # does not open under the CK
        (lambda kind: make_record([1, 2], kind=kind), "invalid"),  # type: ignore[arg-type]  # no object
        (lambda _kind: {"header": {"v": 9}}, "invalid"),
        (lambda kind: make_record(login(), kind=kind, epoch=2), "key_missing"),  # no CK of the record's epoch
    ],
)
def test_open_record_refuses_what_cannot_be_used(
    store_dsn: str, subscription_kind: str, monkeypatch: pytest.MonkeyPatch, make: Callable[[str], Any], reason: str
) -> None:
    async def body(env: Env) -> None:
        await env.add_ck()
        with pytest.raises(CredentialUnavailable) as failed:
            await cache.open_record(env.context, ALICE, subscription_kind, make(subscription_kind))
        assert failed.value.reason == reason
        assert "access-one" not in env.log()

    run(store_dsn, body)


def _ids(rows: list[tuple[Any, ...]]) -> list[tuple[int, str]]:
    return [(version, row["header"]["id"]) for _owner, _kind, version, row in rows]


@each_kind()
def test_another_record_of_the_login_at_a_lower_version_takes_the_cached_ones_place(
    store_dsn: str, subscription_kind: str
) -> None:
    """Second review of #2302, finding 2: the owner's login of version 12 is cached; it moved away, and another login
    moved to the owner as version 2, while this device missed the `404` between them. The fetch takes the new record
    in the cached one's place, though its version is lower: another ID is another record, not a rollback - opened for a
    provisioning and renewed as the new record. An older version of that same record stays refused."""

    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.records[(ALICE, subscription_kind)] = make_record(
            login(token="access-former"), kind=subscription_kind, version=12
        )
        await cache.fetch(env.context, ALICE, subscription_kind)
        moved_in = make_record(login(token="access-moved-in"), kind=subscription_kind, version=2)
        record_id = moved_in["header"]["id"]
        env.hub.records[(ALICE, subscription_kind)] = moved_in
        assert await cache.fetch(env.context, ALICE, subscription_kind) == moved_in
        assert _ids(await env.cache_rows()) == [(2, record_id)]
        assert f"runner.credentials record_changed owner={ALICE} kind={subscription_kind} version=2" in env.log()
        async with cache.opened_header(env.context, ALICE, subscription_kind) as (header, opened):
            assert (header["id"], opened["token"]) == (record_id, "access-moved-in")
        env.hub.records[(ALICE, subscription_kind)] = make_record(
            login(), kind=subscription_kind, version=1, record_id=record_id
        )
        with pytest.raises(RecordRefused) as refused:
            await cache.fetch(env.context, ALICE, subscription_kind)
        assert refused.value.code == "version_conflict"
        assert _ids(await env.cache_rows()) == [(2, record_id)]
        # the renewal of the new record: its next version, cached as that record
        env.hub.records[(ALICE, subscription_kind)] = moved_in
        env.hub.renewers.add(ALICE)
        sealed = await cache.seal(
            env.context, ALICE, subscription_kind, record_id, version=2, body=login(token="access-three")
        )
        assert await cache.put_renewal(env.context, ALICE, subscription_kind, sealed, 2, sig=moved_in["sig"]) == 3
        assert _ids(await env.cache_rows()) == [(3, record_id)]
        async with cache.opened(env.context, ALICE, subscription_kind) as opened:
            assert opened["token"] == "access-three"

    run(store_dsn, body)


@each_kind()
def test_a_write_of_another_record_replaces_the_cached_one_whose_move_was_missed(
    store_dsn: str, subscription_kind: str
) -> None:
    """The same with the device's own write: the cache holds the former login of version 12 and the hub another one of
    version 2 this device has not fetched; the write of that record's version 3 (`put_renewal`, as `put`) is cached in
    the former one's place - the guard by version would keep the former login for good."""

    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.records[(ALICE, subscription_kind)] = make_record(
            login(token="access-former"), kind=subscription_kind, version=12
        )
        await cache.fetch(env.context, ALICE, subscription_kind)
        moved_in = make_record(login(token="access-moved-in"), kind=subscription_kind, version=2)
        env.hub.records[(ALICE, subscription_kind)] = moved_in
        env.hub.renewers.add(ALICE)
        record_id = moved_in["header"]["id"]
        sealed = await cache.seal(
            env.context, ALICE, subscription_kind, record_id, version=2, body=login(token="access-three")
        )
        assert await cache.put_renewal(env.context, ALICE, subscription_kind, sealed, 2, sig=moved_in["sig"]) == 3
        assert _ids(await env.cache_rows()) == [(3, record_id)]

    run(store_dsn, body)


@each_kind()
def test_the_answer_of_an_earlier_fetch_never_replaces_that_of_a_later_one(
    store_dsn: str, subscription_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fetches of one record run one after the other (`cache._fetch_lock`): a first fetch reads the former login
    and is held before it caches it; the record changes at the hub and a second fetch starts. The second reads the
    hub only after the first cached what it read, so the newer record is the one that stays - a fetch whose answer
    arrives late never puts the former login back in the place of the one that replaced it."""

    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.records[(ALICE, subscription_kind)] = make_record(
            login(token="access-former"), kind=subscription_kind, version=12
        )
        real, held, release = cache.verify_record, asyncio.Event(), asyncio.Event()
        calls: list[str] = []

        async def verify(context: Any, owner: str, kind: str, record: Any) -> Any:
            calls.append(record["header"]["id"])
            if len(calls) == 1:
                held.set()
                await release.wait()
            return await real(context, owner, kind, record)

        monkeypatch.setattr(cache, "verify_record", verify)
        first = asyncio.create_task(cache.fetch(env.context, ALICE, subscription_kind))
        await held.wait()
        moved_in = make_record(login(token="access-moved-in"), kind=subscription_kind, version=2)
        env.hub.records[(ALICE, subscription_kind)] = moved_in
        second = asyncio.create_task(cache.fetch(env.context, ALICE, subscription_kind))
        await asyncio.wait({second}, timeout=0.2)
        assert not second.done()  # it waits for the first fetch's lock, before its read of the hub
        assert len(calls) == 1
        release.set()
        await first
        assert await second == moved_in
        assert _ids(await env.cache_rows()) == [(2, moved_in["header"]["id"])]

    run(store_dsn, body)


@each_kind()
def test_the_purge_of_an_empty_slot_never_deletes_a_record_cached_after_its_read(
    store_dsn: str, subscription_kind: str, monkeypatch: pytest.MonkeyPatch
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
        slot = asyncio.create_task(cache.current_slot(env.context, ALICE, subscription_kind))
        await held.wait()
        appeared = make_record(login(token="access-new"), kind=subscription_kind, version=1)
        env.hub.records[(ALICE, subscription_kind)] = appeared
        fetching = asyncio.create_task(cache.fetch(env.context, ALICE, subscription_kind))
        await asyncio.wait({fetching}, timeout=0.2)
        assert not fetching.done()  # it waits for the slot's lock
        release.set()
        version, _new_id, sig = await slot
        assert (version, sig) == (0, None)
        assert await fetching == appeared
        assert _ids(await env.cache_rows()) == [(1, appeared["header"]["id"])]

    run(store_dsn, body)


@each_kind()
def test_a_login_opened_while_another_record_replaces_it_names_the_record_of_its_secret(
    store_dsn: str, subscription_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2311 at 1c9925ac, L1 and C1, with the real cache: the owner's login A of version 1 is cached and
    opened; while it is open a fetch puts another record B of version 1 in its place (a login moved away and another
    one moved in). What the opening answers (`access.owner_opened`, `source`) is A's ID
    with A's secret - never B's ID with A's secret, which would make the next renewal take B for held. The next
    opening answers B with B's secret, and its ID differs from the one the gateway holds, so B gets provisioned."""
    from types import SimpleNamespace  # noqa: PLC0415

    from agent_runner.model import access  # noqa: PLC0415

    async def body(env: Env) -> None:
        await env.add_ck()
        former = make_record(login(token="access-a"), kind=subscription_kind, version=1)
        env.hub.records[(ALICE, subscription_kind)] = former
        await cache.fetch(env.context, ALICE, subscription_kind)
        moved_in = make_record(login(token="access-b"), kind=subscription_kind, version=1)
        real = cache._open
        replaced: list[bool] = []

        async def opening(context: Any, owner: str, kind: str, record: object) -> dict[str, Any]:
            opened_body = await real(context, owner, kind, record)
            if not replaced:
                replaced.append(True)
                env.hub.records[(ALICE, subscription_kind)] = moved_in
                assert await cache.fetch(context, owner, kind) == moved_in  # B in A's place, while A is open
            return opened_body

        monkeypatch.setattr(cache, "_open", opening)
        session_env = SimpleNamespace(context=env.context, log=lambda _text: None)
        held = await access.owner_opened(session_env, ALICE, subscription_kind)
        assert isinstance(held, access.Opened)
        assert (held.secret, held.version, held.source) == ("access-a", 1, former["header"]["id"])
        assert _ids(await env.cache_rows()) == [(1, moved_in["header"]["id"])]
        renewed = await access.owner_opened(session_env, ALICE, subscription_kind)
        assert isinstance(renewed, access.Opened)
        assert (renewed.secret, renewed.version, renewed.source) == ("access-b", 1, moved_in["header"]["id"])
        # the comparison of `gateways.owner_target`: the cached record is another one than the held stamp names
        async with env.pool.connection() as conn:
            assert access.record_of(await cache.cached(conn, ALICE, subscription_kind)) != held.source

    run(store_dsn, body)


@each_kind()
def test_a_late_fetch_never_replaces_a_record_this_device_wrote_after_it(
    store_dsn: str, subscription_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2311, D1: a fetch reads the former login and is held before it caches it; the former login is
    deleted at the hub and this device writes a new record (a new ID, version 1). The write and its caching wait for
    the fetch's lock (`cache._fetch_lock`, held by `put` and `put_renewal` around the hub's write and `_written`), so
    the fetch caches the former login first and the write then takes its place: the cache keeps the new record, never
    the former one the late fetch read."""

    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.records[(ALICE, subscription_kind)] = make_record(
            login(token="access-former"), kind=subscription_kind, version=1
        )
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
        fetching = asyncio.create_task(cache.fetch(env.context, ALICE, subscription_kind))
        await held.wait()
        del env.hub.records[(ALICE, subscription_kind)]  # the former login deleted at the hub
        new_id = str(uuid7())
        written = await cache.seal(
            env.context, ALICE, subscription_kind, new_id, version=0, body=login(token="access-new")
        )
        writing = asyncio.create_task(cache.put_renewal(env.context, ALICE, subscription_kind, written, 0, sig=None))
        await asyncio.wait({writing}, timeout=0.2)
        assert not writing.done()  # it waits for the fetch's lock before it writes
        release.set()
        await fetching
        assert await writing == 1
        assert _ids(await env.cache_rows()) == [(1, new_id)]
        async with cache.opened(env.context, ALICE, subscription_kind) as opened:
            assert opened["token"] == "access-new"

    run(store_dsn, body)
