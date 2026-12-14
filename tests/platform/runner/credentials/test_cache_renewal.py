"""U-RUN-09 (credential cache, second program's direct access): `cache.put_renewal` - the renewal write of the one
renewing device without a request - and `cache.open_record` - the body of a given record - against the hub double of
the kit (`CredHub`: contract check of every body, author signature, `CK` epoch, `expected_version`, and the renewal
rule the hub must keep: only `openai_subscription`, only for an owner it names this device for).

The runner's cache, store and keys are real; the record kinds of the family are admitted with `with_family_kinds` (the
closed list is the hub's side, PR-A/B).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from agent_runner.credentials import cache
from agent_runner.credentials.cache import CredentialUnavailable

from .kit import ALICE, Env, kit_env, make_record, pid, with_family_kinds

KIND = "openai_subscription"
Body = Callable[[Env], Awaitable[None]]


def run(dsn: str, monkeypatch: pytest.MonkeyPatch, body: Body) -> None:
    with_family_kinds(monkeypatch)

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

    run(store_dsn, monkeypatch, body)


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

    run(store_dsn, monkeypatch, body)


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

    run(store_dsn, monkeypatch, body)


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

    run(store_dsn, monkeypatch, body)


def test_open_record_opens_a_given_record_of_the_owner(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env) -> None:
        record = await stored(env)
        replaced = make_record(login(note="kept"), kind=KIND, version=1)  # never cached: given by the caller
        assert await cache.open_record(env.context, ALICE, KIND, replaced) == login(note="kept")
        assert await cache.open_record(env.context, ALICE, KIND, record) == login()
        sealed = await next_version(env, record, token="access-two")  # authored by this device
        assert (await cache.open_record(env.context, ALICE, KIND, sealed))["token"] == "access-two"

    run(store_dsn, monkeypatch, body)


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

    run(store_dsn, monkeypatch, body)
