"""U-RUN-credentials: the credential cache (05-runner.md section 2.6, 04-crypto.md section 4.4, 03-api.md
section 6.1)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from agent_runner.credentials import cache
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.credentials.hints import HANDLERS as HINTS
from agent_runner.credentials.reconcile import STEPS
from agent_runner.orgs import audit
from agent_runner.reconcile.wire import ResponseInvalid
from agent_runner.sync.http import HubRefusal
from tests.platform.kind_cases import KINDS, body_of, each_kind

from .kit import ALICE, BOB, WALL, Env, github_body, kit_env, make_record, pid, seal_request

Body = Callable[[Env], Awaitable[None]]


def run(dsn: str, body: Body, **kwargs: Any) -> None:
    async def main() -> None:
        async with kit_env(dsn, **kwargs) as env:
            await body(env)

    asyncio.run(main())


def test_fetch_verifies_and_caches_the_record_and_opened_decrypts_it_only_for_the_block(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        record = make_record(github_body())
        env.hub.records[(ALICE, "github")] = record
        await env.add_ck()
        assert await cache.fetch(env.context, ALICE, "github") == record
        rows = await env.cache_rows()
        assert [(owner, kind, version) for owner, kind, version, _r in rows] == [(ALICE, "github", 1)]
        assert rows[0][3] == record  # the record as the hub stores it: encrypted under CK
        async with cache.opened(env.context, ALICE, "github") as opened:
            assert opened["token"] == "double-user-token"
            kept = opened
        assert kept == {}  # wiped after use
        assert "double-user-token" not in env.log()

    run(store_dsn, body)


def test_opened_fetches_a_missing_record_on_demand(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        env.hub.records[(ALICE, "github")] = make_record(github_body())
        await env.add_ck()
        async with cache.opened(env.context, ALICE, "github") as opened:
            assert opened["login"] == "octo-user"
        assert len(await env.cache_rows()) == 1
        targets = [r.target for r in env.hub.requests if "/credentials/" in r.target]
        assert targets == [f"/v1/device/credentials/{ALICE}/github"]

    run(store_dsn, body)


@pytest.mark.parametrize("kind", ["github", *KINDS])
def test_a_deleted_record_is_purged_and_the_listeners_are_told(store_dsn: str, kind: str) -> None:
    told: list[tuple[str, str, str | None]] = []

    async def listener(owner: str, changed: str, record_id: str | None) -> None:
        told.append((owner, changed, record_id))

    async def broken(_owner: str, _kind: str, _record_id: str | None) -> None:
        raise RuntimeError("listener")

    async def body(env: Env) -> None:
        record = env.hub.records[(ALICE, kind)] = make_record(github_body(), kind=kind)
        await cache.fetch(env.context, ALICE, kind)
        cache.subscribe(env.context, broken)
        cache.subscribe(env.context, listener)
        del env.hub.records[(ALICE, kind)]
        assert await cache.fetch(env.context, ALICE, kind) is None
        assert await env.cache_rows() == []
        assert told == [(ALICE, kind, record["header"]["id"])]
        assert f"runner.credentials purged owner={ALICE} kind={kind}" in env.log()
        assert "listener_failed error=RuntimeError" in env.log()
        # nothing cached: a second 404 purges nothing and tells nobody
        assert await cache.purge(env.context, ALICE, kind) is False
        assert told == [(ALICE, kind, record["header"]["id"])]

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("make", "code"),
    [
        (lambda: {**make_record(github_body()), "sig": make_record(github_body())["sig"]}, "signature_invalid"),
        (lambda: make_record(github_body(), owner=BOB, key=b"\x01" * 32), "header_invalid"),
        (lambda: make_record(github_body(), author="bob"), "wrap_unauthorized"),
    ],
)
def test_a_record_that_fails_verification_is_refused_not_cached_and_counted(
    store_dsn: str, make: Callable[[], Any], code: str
) -> None:
    async def body(env: Env) -> None:
        env.hub.records[(ALICE, "github")] = make()
        before = audit.counters(env.context)[audit.VERIFY_FAILURES]
        with pytest.raises(RecordRefused) as refused:
            await cache.fetch(env.context, ALICE, "github")
        assert refused.value.code == code
        assert await env.cache_rows() == []
        assert audit.counters(env.context)[audit.VERIFY_FAILURES] == before + 1
        assert f"record_refused owner={ALICE} kind=github code={code}" in env.log()
        # audited like every refused inbound item (KOR-07; contract source `credential`), metadata only
        assert await env.audits() == [
            {
                "action": "runner.inbound_rejected",
                "result": "rejected",
                "target_kind": "credential",
                "target_id": f"{ALICE}:github",
                "detail": {"source": "credential", "code": code},
            }
        ]

    run(store_dsn, body)


@pytest.mark.parametrize("record", [{"header": {"v": 2}, "ct": "x", "sig": "y"}, None])
def test_a_malformed_record_is_refused(store_dsn: str, record: object) -> None:
    async def body(env: Env) -> None:
        env.hub.scripted.append((200, {"record": record}, {}))  # past the hub's contract check
        with pytest.raises(RecordRefused) as refused:
            await cache.fetch(env.context, ALICE, "github")
        assert refused.value.code == "header_invalid"

    run(store_dsn, body)


def test_a_record_of_an_owner_outside_the_acting_orgs_has_no_known_author_key(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        zed = pid("zed")
        env.hub.records[(zed, "github")] = make_record(github_body(), owner=zed, author="zed")
        with pytest.raises(RecordRefused) as refused:
            await cache.fetch(env.context, zed, "github")
        assert refused.value.code == "key_unknown"

    run(store_dsn, body)


def test_a_record_written_by_this_device_verifies_with_the_device_key(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        env.hub.records[(ALICE, "github")] = make_record(github_body(), author="rdev")
        await env.add_ck()
        async with cache.opened(env.context, ALICE, "github") as opened:
            assert opened["login"] == "octo-user"

    run(store_dsn, body)


def test_an_older_version_than_the_cached_one_is_refused_as_a_rollback(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        newer = env.hub.records[(ALICE, "github")] = make_record(github_body(), version=2)
        await cache.fetch(env.context, ALICE, "github")
        older = make_record(github_body(), version=1, record_id=newer["header"]["id"])
        env.hub.records[(ALICE, "github")] = older
        with pytest.raises(RecordRefused) as refused:
            await cache.fetch(env.context, ALICE, "github")
        assert refused.value.code == "version_conflict"
        assert [row[2] for row in await env.cache_rows()] == [2]

    run(store_dsn, body)


def test_a_new_connection_replaces_the_cached_record_also_at_a_lower_version(store_dsn: str) -> None:
    """The person disconnected GitHub and connected it again while this device missed the `404` in between. Red before:
    `version_conflict` for good, so the device opened nothing of the new connection."""

    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.records[(ALICE, "github")] = make_record(github_body(), version=3)
        await cache.fetch(env.context, ALICE, "github")
        present = env.hub.records[(ALICE, "github")] = make_record(github_body(login="other-user"), version=1)
        async with cache.opened_present(env.context, ALICE, "github") as (record, opened):
            assert (record["sig"], opened["login"]) == (present["sig"], "other-user")
        assert [(row[2], row[3]) for row in await env.cache_rows()] == [(1, present)]

    run(store_dsn, body)


def test_another_record_that_does_not_verify_takes_no_place(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        kept = env.hub.records[(ALICE, "github")] = make_record(github_body(), version=3)
        await cache.fetch(env.context, ALICE, "github")
        env.hub.records[(ALICE, "github")] = make_record(github_body(), version=1, author="bob")
        with pytest.raises(RecordRefused) as refused:
            await cache.fetch(env.context, ALICE, "github")
        assert refused.value.code == "wrap_unauthorized"
        assert [row[3] for row in await env.cache_rows()] == [kept]

    run(store_dsn, body)


def test_a_record_this_device_wrote_takes_the_place_of_another_cached_one(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        env.hub.records[(ALICE, "github")] = make_record(github_body(), version=3)
        await cache.fetch(env.context, ALICE, "github")
        written = make_record(github_body(), version=1, author="rdev")
        await cache._written(env.context, ALICE, "github", 1, written, before=frozenset())
        assert [(row[2], row[3]) for row in await env.cache_rows()] == [(1, written)]

    run(store_dsn, body)


@pytest.mark.parametrize("refused", [1, 4, 5])
def test_a_connection_written_over_a_refused_version_is_the_one_this_device_uses(store_dsn: str, refused: int) -> None:
    """The hub was set back, so this device refuses what it serves. The person connects GitHub again: the hub stores the
    connection right above the refused version, which may be far below the one this device held. Red before: the device
    went on with the former connection."""

    async def body(env: Env) -> None:
        await env.add_ck()
        former = env.hub.records[(ALICE, "github")] = make_record(github_body(), version=6)
        await cache.fetch(env.context, ALICE, "github")
        older = make_record(github_body(), version=refused, record_id=former["header"]["id"])
        env.hub.records[(ALICE, "github")] = older
        with pytest.raises(RecordRefused, match="version_conflict"):
            await cache.fetch(env.context, ALICE, "github")
        request_id = env.hub.add_request(seal_request("github.connect", {}))
        assert await cache.put(env.context, ALICE, "github", github_body(token="t2"), request_id) == refused + 1
        written = env.hub.records[(ALICE, "github")]
        assert [row[2:] for row in await env.cache_rows()] == [(refused + 1, written)]
        assert await cache.fetch(env.context, ALICE, "github") == written

    run(store_dsn, body)


@pytest.mark.parametrize("kind", ["github", *KINDS])
def test_only_a_subscription_signed_later_takes_the_place_of_a_higher_version(store_dsn: str, kind: str) -> None:
    """One removed and stored again under its ID while the device was away begins at version 1 again."""

    async def body(env: Env) -> None:
        former = env.hub.records[(ALICE, kind)] = make_record(github_body(), kind=kind, version=3)
        record_id = former["header"]["id"]
        await cache.fetch(env.context, ALICE, kind)
        for ts in (WALL - 1, WALL, WALL + 1):
            found = make_record(github_body(), kind=kind, record_id=record_id, ts=ts)
            env.hub.records[(ALICE, kind)] = found
            if kind != "github" and ts > WALL:
                assert await cache.fetch(env.context, ALICE, kind) == found
                assert [row[2:] for row in await env.cache_rows()] == [(1, found)]
                continue
            with pytest.raises(RecordRefused, match="version_conflict"):
                await cache.fetch(env.context, ALICE, kind)
            assert [row[2:] for row in await env.cache_rows()] == [(3, former)]

    run(store_dsn, body)


@pytest.mark.parametrize("kind", KINDS)
def test_a_login_written_over_one_stored_again_replaces_the_former_one_here(store_dsn: str, kind: str) -> None:
    async def body(env: Env) -> None:
        await env.add_ck()
        former = env.hub.records[(ALICE, kind)] = make_record(github_body(), kind=kind, version=3, ts=WALL - 2)
        await cache.fetch(env.context, ALICE, kind)
        again = make_record(github_body(), kind=kind, record_id=former["header"]["id"], ts=WALL - 1)
        env.hub.records[(ALICE, kind)] = again
        request_id = env.hub.add_request(seal_request("claude.login", {"mode": "manual"}))
        login = {"token": "t", "email": "team@example.com", "kind": "oauth_login"}
        assert await cache.put(env.context, ALICE, kind, login, request_id) == 2
        assert [row[2:] for row in await env.cache_rows()] == [(2, env.hub.records[(ALICE, kind)])]

    run(store_dsn, body)


def test_refresh_owner_reads_every_kind_and_continues_after_a_failure(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        env.hub.records[(ALICE, "github")] = make_record(github_body())
        env.hub.records[(ALICE, "mailbox")] = make_record({"x": 1}, kind="mailbox", author="bob")
        env.hub.get_refusals.append((403, {"error": "forbidden"}))
        await cache.refresh_owner(env.context, ALICE)
        targets = [r.target.rsplit("/", 1)[1] for r in env.hub.requests if "/credentials/" in r.target]
        kinds = [
            "anthropic_api_key",
            "claude_subscription",
            "cloudflare_pages",
            "dfx_debug",
            "github",
            "kas",
            "mailbox",
            # the second agent program's records under `CK`, read like the first program's (owner decision 2026-12-14)
            "openai_api_key",
            "openai_subscription",
            "personal_rules",
            "telegram_bot",
        ]
        assert targets == kinds
        assert "refresh_failed owner=" + ALICE + " kind=anthropic_api_key error=HubRefusal code=forbidden" in env.log()
        assert "kind=mailbox error=RecordRefused code=wrap_unauthorized" in env.log()
        assert [row[1] for row in await env.cache_rows()] == ["github"]
        env.hub.tamper.append("bad_signature")
        await cache.refresh_owner(env.context, ALICE)
        assert "kind=anthropic_api_key error=HubTransportError" in env.log()

    run(store_dsn, body)


def test_opened_refuses_what_cannot_be_used(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        with pytest.raises(CredentialUnavailable) as missing:
            async with cache.opened(env.context, ALICE, "github"):
                pass
        assert missing.value.reason == "missing"
        env.hub.records[(ALICE, "github")] = make_record(github_body())
        with pytest.raises(CredentialUnavailable) as no_key:
            async with cache.opened(env.context, ALICE, "github"):
                pass
        assert no_key.value.reason == "key_missing"
        await env.add_ck(key=b"\x02" * 32)
        with pytest.raises(CredentialUnavailable) as wrong_key:
            async with cache.opened(env.context, ALICE, "github"):
                pass
        assert wrong_key.value.reason == "invalid"

    run(store_dsn, body)


def test_opened_refuses_a_body_that_is_not_an_object_and_a_cached_record_that_no_longer_verifies(
    store_dsn: str,
) -> None:
    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.records[(ALICE, "mailbox")] = make_record([1, 2], kind="mailbox")  # type: ignore[arg-type]
        with pytest.raises(CredentialUnavailable) as not_object:
            async with cache.opened(env.context, ALICE, "mailbox"):
                pass
        assert not_object.value.reason == "invalid"
        forged = make_record(github_body(), author="bob")
        async with env.pool.connection() as conn:
            await cache._store(conn, ALICE, "github", 1, forged)
        with pytest.raises(CredentialUnavailable) as stale:
            async with cache.opened(env.context, ALICE, "github"):
                pass
        assert stale.value.reason == "invalid"

    run(store_dsn, body)


def test_put_creates_then_updates_the_record_as_this_device(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        request_id = env.hub.add_request(seal_request("github.connect", {}))
        await env.add_ck()
        assert await cache.put(env.context, ALICE, "github", github_body(), request_id) == 1
        first = env.hub.records[(ALICE, "github")]
        assert first["header"]["author"] == pid("rdev")
        assert set(env.hub.writes[-1]) == {"record", "expected_version", "request_id"}  # no address of another kind
        assert await cache.put(env.context, ALICE, "github", github_body(token="t2"), request_id) == 2
        assert env.hub.writes[-1]["expected_sig"] == first["sig"]  # it replaces exactly the record it read
        second = env.hub.records[(ALICE, "github")]
        assert second["header"]["id"] == first["header"]["id"]
        async with cache.opened(env.context, ALICE, "github") as opened:
            assert opened["token"] == "t2"
        assert [row[2] for row in await env.cache_rows()] == [2]
        assert "t2" not in env.log()

    run(store_dsn, body)


def test_put_uses_the_newest_ck_epoch_and_retries_a_version_conflict(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        request_id = env.hub.add_request(seal_request("github.connect", {}))
        await env.add_ck(epoch=1)
        await env.add_ck(epoch=2)
        env.hub.ck_epoch = 2
        env.hub.put_refusals.append((409, {"error": "version_conflict", "detail": {"expected": 0}}))
        assert await cache.put(env.context, ALICE, "github", github_body(), request_id) == 1
        assert env.hub.records[(ALICE, "github")]["header"]["epoch"] == 2
        puts = [r for r in env.hub.requests if r.method == "PUT"]
        assert len(puts) == 2

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("refusals", "reason", "code"),
    [
        ([(409, {"error": "version_conflict"})] * 3, "refused", "version_conflict"),
        ([(400, {"error": "epoch_stale"})], "refused", "epoch_stale"),
        ([(200, {"version": True})], "refused", "response_invalid"),
    ],
)
def test_put_reports_refusals(store_dsn: str, refusals: list[tuple[int, Any]], reason: str, code: str) -> None:
    async def body(env: Env) -> None:
        request_id = env.hub.add_request(seal_request("github.connect", {}))
        await env.add_ck()
        env.hub.put_refusals.extend(refusals)
        with pytest.raises(CredentialUnavailable) as failed:
            await cache.put(env.context, ALICE, "github", github_body(), request_id)
        assert (failed.value.reason, failed.value.code) == (reason, code)

    run(store_dsn, body)


def test_put_needs_a_ck_but_not_a_verifiable_current_record(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        request_id = env.hub.add_request(seal_request("github.connect", {}))
        with pytest.raises(CredentialUnavailable) as no_key:
            await cache.put(env.context, ALICE, "github", github_body(), request_id)
        assert no_key.value.reason == "key_missing"
        await env.add_ck()
        # written by a device that was removed since: its author no longer verifies, a reconnect still replaces it
        stale = make_record(github_body(), author="bob", version=3)
        env.hub.records[(ALICE, "github")] = stale
        assert await cache.put(env.context, ALICE, "github", github_body(token="new"), request_id) == 4
        assert env.hub.records[(ALICE, "github")]["header"]["id"] == stale["header"]["id"]
        env.hub.scripted.append((200, {"record": {"header": {"v": 9}}}, {}))
        with pytest.raises(CredentialUnavailable) as invalid:
            await cache.put(env.context, ALICE, "github", github_body(), request_id)
        assert invalid.value.reason == "invalid"
        env.hub.get_refusals.append((403, {"error": "forbidden"}))
        with pytest.raises(HubRefusal):
            await cache.put(env.context, ALICE, "github", github_body(), request_id)

    run(store_dsn, body)


def test_a_device_that_is_not_enrolled_has_no_credentials(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        env.context.identity = None
        env.context.sync_runtime = None
        with pytest.raises(CredentialUnavailable) as unenrolled:
            await cache.fetch(env.context, ALICE, "github")
        assert unenrolled.value.reason == "unenrolled"

    run(store_dsn, body, verified=False)


def test_the_credentials_hint_refreshes_the_owner_and_drops_a_malformed_one(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        env.hub.records[(ALICE, "github")] = make_record(github_body())
        await HINTS["credentials"](env.context, {"type": "credentials", "owner_id": "not-a-uuid"})
        assert "runner.credentials hint_invalid" in env.log()
        await HINTS["credentials"](env.context, {"type": "credentials", "owner_id": ALICE})
        assert [row[1] for row in await env.cache_rows()] == ["github"]

    run(store_dsn, body)


def test_the_reconcile_step_refreshes_every_changed_owner(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        env.hub.records[(ALICE, "github")] = make_record(github_body())
        await cache.fetch(env.context, ALICE, "github")
        del env.hub.records[(ALICE, "github")]
        env.hub.changed = [ALICE]
        (step,) = STEPS
        assert (step.order, step.name) == (70, "credentials")
        await step.run(await env.desired())
        assert await env.cache_rows() == []
        run_without = await env.desired()
        run_without.desired = None
        await step.run(run_without)
        broken = await env.desired()
        broken.desired = {"credentials_changed": ["x"]}
        with pytest.raises(ResponseInvalid):
            await step.run(broken)

    run(store_dsn, body)


def test_opened_refuses_a_record_fetched_on_demand_that_does_not_verify(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        await env.add_ck()
        env.hub.records[(ALICE, "github")] = make_record(github_body(), author="bob")
        with pytest.raises(CredentialUnavailable) as refused:
            async with cache.opened(env.context, ALICE, "github"):
                pass
        assert refused.value.reason == "invalid"

    run(store_dsn, body)


def test_the_cache_never_goes_back_to_an_older_version(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        newer, older = make_record(github_body(), version=3), make_record(github_body(), version=2)
        async with env.pool.connection() as conn:
            await cache._store(conn, ALICE, "github", 3, newer)
            await cache._store(conn, ALICE, "github", 2, older)  # a concurrent, slower fetch
        assert [row[2] for row in await env.cache_rows()] == [3]

    run(store_dsn, body)


@each_kind()
@pytest.mark.parametrize("older", [False, True])
def test_put_never_replaces_another_record_that_took_the_place_of_the_one_it_read(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, subscription_kind: str, older: bool
) -> None:
    """The login was made for the record read first. The owner deletes it and stores another one before the write: the
    hub refuses at the ID and the device does not ask again. A hub from before that comparison answers with the version
    first; the device reads the slot again, finds another ID and writes nothing."""

    async def body(env: Env) -> None:
        request_id = env.hub.add_request(seal_request("claude.login", {}))
        await env.add_ck()
        slot = (ALICE, subscription_kind)
        fields = {**body_of(subscription_kind), "email": "seat@example.com"}
        env.hub.records[slot] = make_record(fields, kind=subscription_kind)
        another = make_record({**fields, "name": "another"}, kind=subscription_kind)
        read = cache.current_slot

        async def replaced(*args: Any) -> Any:
            found = await read(*args)
            env.hub.records[slot] = another
            return found

        monkeypatch.setattr(cache, "current_slot", replaced)
        if older:
            env.hub.put_refusals.append((409, {"error": "version_conflict", "detail": {"expected": 1}}))
        with pytest.raises(CredentialUnavailable) as refused:
            await cache.put(env.context, ALICE, subscription_kind, fields, request_id)
        assert (refused.value.reason, refused.value.code) == ("refused", cache.ANOTHER_RECORD)
        assert env.hub.records[slot] == another
        assert len([r for r in env.hub.requests if r.method == "PUT"]) == 1

    run(store_dsn, body)
