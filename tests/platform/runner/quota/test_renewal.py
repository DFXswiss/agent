"""U-RUN-quota (renewal, KOR-71, ADR-092 section 2): the device that measures an owner renews the full login of a
further subscription before its access token expires and after a `401` of the usage endpoint, against the token
endpoint of the auth-page double (rotation: the used refresh token dies). The new tokens are stored sealed before
they are written to the hub; a crash or a refused write keeps them for the next tick (the token endpoint is not called
again); a concurrent change of the owner is merged, a newer login wins; `invalid_grant` marks the record "log in
again"; a device that does not measure the owner never renews; no token ever reaches a log or the store in
plaintext."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from agent_doubles.login_cli import codes
from agent_doubles.login_cli.authpage import AuthPageDouble, Scenario
from agent_runner.credentials import subscriptions
from agent_runner.login.full_login import MAX_SCOPES
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import need, renewal
from agent_runner.quota.further import FurtherPoller
from agent_runner.quota.subscription import POLL_S
from agent_runner.sessions.records import time_text

from ..credentials.kit import BOB
from ..credentials.subscription_kit import SubscriptionHub
from ..model.kit import ALICE, TOKEN, Env, model_env
from ..sync.fakehub import SCHEMAS
from .double import USAGE_PATH, UsageDouble
from .test_further import DESIRED, NOW, quota_items

SEED = "renewal"
REFRESH = "refresh-of-the-first-login-0123456789"
LIFETIME = codes.FULL_LIFETIME
DUE = NOW + LIFETIME - renewal.RENEW_BEFORE_S
Body = Callable[[Env, SubscriptionHub, UsageDouble, AuthPageDouble], Awaitable[None]]


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with model_env(dsn) as env:
            hub = SubscriptionHub(env.hub).install()
            auth = AuthPageDouble(scenario=Scenario(seed=SEED)).start()
            try:
                env.context.config.claude_token_url = auth.page_url + codes.TOKEN_PATH
                env.context.config.claude_oauth_client_id = codes.CLIENT_ID
                with UsageDouble(TOKEN) as double:
                    await body(env, hub, double, auth)
            finally:
                auth.stop()
            assert auth.state()["failures"] == []

    asyncio.run(main())


def login(token: str = TOKEN, refresh: str | None = REFRESH, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "token": token,
        "expires_at": time_text(NOW + LIFETIME),
        "scopes": ["user:inference", "user:profile"],
        "email": "team@example.com",
        "kind": "oauth_login",
        "name": "Team",
        **extra,
    }
    if refresh is not None:
        body["refresh_token"] = refresh
    return body


def poller(env: Env, double: UsageDouble) -> FurtherPoller:
    return FurtherPoller(context=env.context, url=double.url + USAGE_PATH)


def renewed(n: int) -> tuple[str, str]:
    """The n-th access and refresh token the auth-page double hands out."""
    return codes.access_token(SEED, n), codes.refresh_token(SEED, n)


def grant(auth: AuthPageDouble, refresh: str = REFRESH) -> None:
    """The refresh token of a login the provider knows."""
    auth.run.refresh[refresh] = "user:inference user:profile"


async def cached(env: Env) -> list[subscriptions.Subscription]:
    async with store_session(env.context.pool) as conn:
        return await subscriptions.cached_of(conn, ALICE)


async def pending_rows(env: Env) -> list[tuple[Any, ...]]:
    return await env.rows(
        "SELECT id::text, base_version, record::text, base_record::text FROM runner.subscription_renewal"
    )


def test_the_measuring_device_renews_before_the_expiry_and_measures_with_the_new_token(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        record = hub.add(login(), owner=ALICE)
        polls = poller(env, double)
        await polls.tick(DESIRED, NOW)
        [item] = await quota_items(env)
        assert (item["subscription_id"], len(item["windows"])) == (record, 3)  # measured with the first token
        assert hub.puts == []
        await polls.tick(DESIRED, DUE - 1)  # not yet due
        assert hub.puts == []
        await polls.tick(DESIRED, DUE)
        access, refresh = renewed(1)
        stored = hub.opened(record)
        assert stored == {
            **login(access, refresh),
            "expires_at": time_text(DUE + LIFETIME),
            "scopes": ["user:inference", "user:profile"],
        }
        assert SCHEMAS.errors("credentials/claude_subscription.json", stored) == []
        assert [(put.get("request_id"), put.get("renewed")) for put in hub.puts] == [(None, True)]
        assert await pending_rows(env) == []
        assert REFRESH not in auth.run.refresh  # the provider rotated it
        # measured again with the new token at the next tick, nothing renewed twice
        double.token = access
        await polls.tick(DESIRED, DUE + 900)
        before = len(await quota_items(env))
        await polls.tick(DESIRED, DUE + 1800)
        items = await quota_items(env)
        assert len(items) == before + 1
        assert "windows" in items[-1]
        assert len(hub.puts) == 1
        log = env.log()
        assert f"runner.renewal renewal_stored id={record} base=1" in log
        assert f"runner.renewal renewed id={record} version=2" in log
        for secret in (TOKEN, REFRESH, access, refresh):
            assert secret not in log

    run(store_dsn, body)


def test_a_refused_usage_read_renews_at_once(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        record = hub.add(login("expired-access-token"), owner=ALICE)
        polls = poller(env, double)
        await polls.tick(DESIRED, NOW)  # the usage double refuses the token: 401
        assert hub.opened(record)["token"] == renewed(1)[0]
        assert await quota_items(env) == []  # not reported as unreadable
        double.token = renewed(1)[0]
        await polls.tick(DESIRED, NOW + 30)
        [item] = await quota_items(env)
        assert "windows" in item

    run(store_dsn, body)


NEEDS = {**DESIRED, "subscriptions": {"api": need.API}}


@pytest.mark.parametrize("status", [401, 403])
def test_repeated_refusals_use_up_one_refresh_token_at_most(store_dsn: str, status: int) -> None:
    """A `401` renews the login once, a `403` never and names no need; the record is read and told in every round."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        record = hub.add(login(), owner=ALICE)
        polls = poller(env, double)
        spent = 1 if status == 401 else 0
        if spent:  # the first refusal renews the login; the renewed token is refused as well
            double.queue(USAGE_PATH, status, {})
            await polls.tick(NEEDS, NOW)
            assert await quota_items(env) == []
            double.token = renewed(1)[0]  # the double takes a scripted answer only for its own token
        first = NOW + 30 * spent
        for turn in range(4):
            double.queue(USAGE_PATH, status, {})
            await polls.tick(NEEDS, first + turn * POLL_S)
            await polls.tick(NEEDS, first + turn * POLL_S + 30)
        items = await quota_items(env)
        wanted = {"cause": "renewal_failed", "blocker": "mailbox_missing"} if spent else None
        assert [(item.get("unavailable"), item.get("need")) for item in items] == 4 * [(True, wanted)]
        assert auth.run.counters.get("refresh", 0) == spent
        assert hub.served[record].record["header"]["version"] == 1 + spent
        assert len(double.requests) == 4 + spent
        assert [entry[:2] for entry in need.unmeasurable(env.context)] == [(record, first)]
        # the refusal passes: the next reading ends it, and a later refusal may renew again
        await polls.tick(NEEDS, first + 4 * POLL_S)
        last = (await quota_items(env))[-1]
        assert ("windows" in last, "need" in last) == (True, False)
        assert need.unmeasurable(env.context) == []
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(NEEDS, first + 5 * POLL_S)
        assert auth.run.counters["refresh"] == spent + 1

    run(store_dsn, body)


def test_a_forced_renewal_that_failed_is_tried_with_the_next_refusal(store_dsn: str) -> None:
    """No refresh token was used up, so the login is not left refused until its end."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        record = hub.add(login("refused-access-token"), owner=ALICE)  # the usage double refuses it: 401
        polls = poller(env, double)
        token_url = env.context.config.claude_token_url
        env.context.config.claude_token_url = "http://127.0.0.1:9" + codes.TOKEN_PATH
        await polls.tick(NEEDS, NOW)
        assert await quota_items(env) == []  # nothing is known of the login yet
        env.context.config.claude_token_url = token_url
        await polls.tick(NEEDS, NOW + POLL_S)
        assert hub.opened(record)["token"] == renewed(1)[0]
        assert auth.run.counters["refresh"] == 1

    run(store_dsn, body)


def test_a_new_login_written_before_the_crash_is_written_after_the_restart(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        record = hub.add(login(), owner=ALICE)
        hub.put_refusals = [(503, {"error": "unavailable"}), (403, {"error": "forbidden"})]
        polls = poller(env, double)
        await polls.tick(DESIRED, DUE)
        [row] = await pending_rows(env)
        access, refresh = renewed(1)
        assert row[:2] == (record, 1)
        for secret in (access, refresh, REFRESH, TOKEN):
            assert secret not in row[2]
            assert secret not in row[3]  # ciphertext only
        assert hub.served[record].record["header"]["version"] == 1
        # the daemon restarts (nothing in memory) and is not the measuring device any more: the row is still written
        polls = poller(env, double)
        await polls.tick({**DESIRED, "quota_poll_owners": []}, DUE + 1)
        assert len(hub.puts) == 2  # refused again (forbidden), kept
        assert len(await pending_rows(env)) == 1
        await polls.tick({**DESIRED, "quota_poll_owners": []}, DUE + 1 + renewal.RETRY_S)
        assert hub.opened(record)["token"] == access
        assert await pending_rows(env) == []
        assert auth.run.counters["refresh"] == 1  # the token endpoint was asked once

    run(store_dsn, body)


def test_an_owner_change_meanwhile_is_merged_and_a_newer_login_wins(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        renamed = hub.add(login(), owner=ALICE)
        hub.put_refusals = [(503, {"error": "unavailable"})]
        polls = poller(env, double)
        await polls.tick(DESIRED, DUE)
        hub.add(login(name="Renamed", use={"pool": True, "orgs": []}), owner=ALICE, version=2, record_id=renamed)
        double.token = renewed(1)[0]  # the merged version is measured at once, with the renewed token
        await polls.tick(DESIRED, DUE + renewal.RETRY_S)
        merged = hub.opened(renamed)
        assert (merged["name"], merged["use"], merged["token"]) == (
            "Renamed",
            {"pool": True, "orgs": []},
            renewed(1)[0],
        )
        assert hub.served[renamed].record["header"]["version"] == 3
        assert auth.run.counters["refresh"] == 1  # measured with the renewed token: not renewed again
        assert "windows" in (await quota_items(env))[-1]
        double.token = TOKEN
        # a newer login replaced the record meanwhile: the renewal is dropped
        del hub.served[renamed]  # removed by its owner: listed no more
        grant(auth, "second-refresh-token-0123456789")
        relogged = hub.add(login(refresh="second-refresh-token-0123456789"), owner=ALICE)
        hub.put_refusals = [(503, {"error": "unavailable"})]
        await polls.tick(DESIRED, DUE + 900)  # listed anew: the new record is due at once
        fresh = login("fresh-login-token", refresh="fresh-login-refresh", expires_at=time_text(DUE + 2 * LIFETIME))
        hub.add(fresh, owner=ALICE, version=2, record_id=relogged)
        double.token = "fresh-login-token"  # the newer login is measured at once, with its own token
        await polls.tick(DESIRED, DUE + 900 + renewal.RETRY_S)
        assert hub.served[relogged].record["header"]["author"] != env.context.identity.device.device_id
        assert await pending_rows(env) == []
        assert f"pending_dropped id={relogged} reason=newer_login" in env.log()

    run(store_dsn, body)


def test_a_refused_refresh_token_marks_the_record_log_in_again(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        record = hub.add(login(refresh="unknown-to-the-provider"), owner=ALICE)  # never granted: invalid_grant
        polls = poller(env, double)
        await polls.tick(DESIRED, DUE)
        marked = hub.opened(record)
        assert "token" not in marked
        assert "refresh_token" not in marked
        assert marked["relogin"] == "renewal_refused"
        assert marked["name"] == "Team"
        assert "renewed" not in hub.puts[-1]  # the mark of a refused renewal ends no claim of another device
        assert SCHEMAS.errors("credentials/claude_subscription.json", marked) == []
        await polls.tick(DESIRED, DUE + 900)  # no token: neither renewed nor measured
        assert auth.run.counters.get("refresh", 0) == 0
        assert f"subscription_logged_out id={record}" in env.log()

    run(store_dsn, body)


def test_a_pending_renewal_wins_over_a_refusal_of_another_device(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        record = hub.add(login(), owner=ALICE)
        hub.put_refusals = [(503, {"error": "unavailable"})]
        polls = poller(env, double)
        await polls.tick(DESIRED, DUE)
        assert len(await pending_rows(env)) == 1
        # meanwhile another device got invalid_grant with the old refresh token and marked the record
        marked = {k: v for k, v in login().items() if k not in ("token", "refresh_token")}
        hub.add({**marked, "relogin": "renewal_refused"}, owner=ALICE, version=2, record_id=record)
        double.token = renewed(1)[0]  # the written version is measured at once, with the renewed token
        await polls.tick(DESIRED, DUE + renewal.RETRY_S)
        found = hub.opened(record)
        assert (found["token"], found["refresh_token"]) == renewed(1)
        assert "relogin" not in found
        assert hub.served[record].record["header"]["version"] == 3

    run(store_dsn, body)


def test_a_refusal_after_a_newer_login_marks_nothing(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        record = hub.add(login(refresh="unknown-to-the-provider"), owner=ALICE)
        hub.put_refusals = [(409, {"error": "version_conflict", "detail": {"expected": 2}})]
        newer = login("new-login-token", refresh="new-login-refresh")

        original = hub.answer
        calls = {"n": 0}

        def answer(record_id: str) -> tuple[int, Any]:
            calls["n"] += 1
            if calls["n"] == 3:  # the read after the conflict sees the newer login
                hub.add(newer, owner=ALICE, version=2, record_id=record)
            return original(record_id)

        hub.answer = answer  # type: ignore[method-assign]
        await poller(env, double).tick(DESIRED, DUE)
        assert [put["expected_version"] for put in hub.puts] == [1]
        assert hub.served[record].record["header"]["version"] == 2  # the newer login stays as it is

    run(store_dsn, body)


def test_a_device_that_does_not_measure_the_owner_never_renews(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        hub.add(login(), owner=ALICE)
        polls = poller(env, double)
        await polls.tick({**DESIRED, "quota_poll_owners": []}, DUE + LIFETIME)
        await polls.tick({"quota_poll_owners": [ALICE]}, DUE + LIFETIME)  # a hub without the api
        assert hub.puts == []
        assert auth.run.counters.get("refresh", 0) == 0

    run(store_dsn, body)


def test_failed_renewals_are_tried_again_later(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        record = hub.add(login(), owner=ALICE)
        polls = poller(env, double)
        token_url = env.context.config.claude_token_url
        env.context.config.claude_token_url = "http://127.0.0.1:9" + codes.TOKEN_PATH
        await polls.tick(DESIRED, DUE)
        assert f"renew_failed id={record} error=ConnectError" in env.log()
        env.context.config.claude_token_url = token_url
        auth.set_scenario(Scenario(seed=SEED, fault="token"))
        grant(auth)
        await polls.tick(DESIRED, DUE + 1)  # within RETRY_S: not asked
        await polls.tick(DESIRED, DUE + renewal.RETRY_S)
        assert f"renew_failed id={record} status=500" in env.log()
        assert hub.puts == []
        auth.set_scenario(Scenario(seed=SEED))
        grant(auth)
        await polls.tick(DESIRED, DUE + 2 * renewal.RETRY_S)
        assert hub.opened(record)["token"] == renewed(1)[0]

    run(store_dsn, body)


def test_records_that_are_no_renewable_login_are_left_alone(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        setup = hub.add({"token": "setup-token", "email": None, "kind": "setup_token"}, owner=ALICE)
        logged_out = hub.add(login(refresh=None), owner=ALICE)
        broken = hub.add({**login(), "expires_at": "not a time"}, owner=ALICE)
        polls = poller(env, double)
        await polls.tick(DESIRED, DUE + LIFETIME)
        assert hub.puts == []
        items = {item["subscription_id"]: item for item in await quota_items(env)}
        assert items[setup]["unavailable"] is True  # a setup token stays "not readable"
        assert "windows" in items[logged_out]  # measured, never renewed
        assert "windows" in items[broken]

    run(store_dsn, body)


CONFLICT = (409, {"error": "version_conflict", "detail": {"expected": 1}})
REFUSED = "error=CredentialUnavailable reason=refused"


def test_pending_renewals_end_when_the_record_is_gone_and_stay_after_conflicts_or_refusals(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        record = hub.add(login(), owner=ALICE)
        polls = poller(env, double)
        hub.put_refusals = [(503, {"error": "unavailable"})]
        await polls.tick(DESIRED, DUE)
        [waiting] = await renewal.pending(env.context)
        renewer = renewal.Renewer(context=env.context)
        # three conflicts in a row (the owner keeps writing the same login): kept for the next tick
        hub.put_refusals = [CONFLICT] * 3
        assert await renewal.flush(env.context, waiting) is False
        assert f"pending_kept id={record} error=version_conflict" in env.log()
        # the hub refuses the read after a conflict: kept
        [waiting] = await renewal.pending(env.context)
        hub.put_refusals = [CONFLICT]
        hub.refusals[record] = (503, {"error": "unavailable"})
        assert await renewer.write(waiting, DUE + 1) is False
        assert await renewer.write(waiting, DUE + 2) is False  # within RETRY_S: not tried
        del hub.refusals[record]
        # the hub no longer knows the record: the row goes
        del hub.served[record]
        hub.put_refusals = [(404, {"error": "not_found"})]
        assert await renewer.write(waiting, DUE + 1 + renewal.RETRY_S) is True
        assert f"pending_dropped id={record} reason=gone" in env.log()
        # a record deleted while a renewal waits: the hub refuses the write (`forbidden`) as for a device that may not
        # renew now; the owner's list tells the two apart
        second = hub.add(login(refresh="second-0123456789"), owner=ALICE)
        grant(auth, "second-0123456789")
        hub.put_refusals = [(503, {"error": "unavailable"})]
        await polls.tick(DESIRED, DUE + 900)
        [waiting] = await renewal.pending(env.context)
        assert waiting.id == second
        kept = hub.served.pop(second)
        hub.list_refusals[ALICE] = (503, {"error": "unavailable"})
        assert await renewal.flush(env.context, waiting) is False  # no list, no proof: kept
        assert f"pending_kept id={second} {REFUSED} code=forbidden record=unproven" in env.log()
        del hub.list_refusals[ALICE]
        assert await renewal.flush(env.context, waiting) is True
        assert await renewal.pending(env.context) == []
        # moved to another owner meanwhile: no record of this owner, the row goes as well
        await renewal._keep(env.context, waiting)
        hub.add(login(refresh="moved-0123456789"), owner=BOB, author="bob", version=2, record_id=second)
        assert await renewal.flush(env.context, waiting) is True
        assert await renewal.pending(env.context) == []
        assert hub.served[second].record["header"]["version"] == 2
        # deleted right after the write's conflict: the read after it finds nothing, the row goes as well
        hub.served[second] = kept
        await renewal._keep(env.context, waiting)
        original = hub.answer

        def deleted(record_id: str) -> tuple[int, Any]:
            hub.served.pop(record_id, None)
            return original(record_id)

        hub.put_refusals = [CONFLICT]
        hub.answer = deleted  # type: ignore[method-assign]
        assert await renewal.flush(env.context, waiting) is True
        assert await renewal.pending(env.context) == []

    run(store_dsn, body)


def test_a_pending_renewal_stays_on_a_device_that_lost_the_owners_key(store_dsn: str) -> None:
    """The hub answers such a device as if it held no record: the write `forbidden`, the read by ID and the list `404`.
    The row, the only copy of the rotated token, stays and is written once the device has the key again."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        record = hub.add(login(), owner=ALICE)
        hub.put_refusals = [(503, {"error": "unavailable"})]
        await poller(env, double).tick(DESIRED, DUE)
        [waiting] = await renewal.pending(env.context)
        hub.keyless.add(ALICE)
        assert await renewal.flush(env.context, waiting) is False
        assert await renewal.pending(env.context) == [waiting]
        assert [item.id for item in await cached(env)] == [record]  # nothing purged, nothing withdrawn
        assert f"pending_kept id={record} {REFUSED} code=forbidden record=unproven" in env.log()
        hub.put_refusals = [CONFLICT]  # the key went between the conflict and the read after it
        assert await renewal.flush(env.context, waiting) is False
        assert await renewal.pending(env.context) == [waiting]
        assert "code=not_found record=unproven" in env.log()
        hub.keyless.clear()
        # a refused write proves nothing while the owner's list names the record
        hub.put_refusals = [(404, {"error": "not_found"})]
        assert await renewal.flush(env.context, waiting) is False
        assert f"pending_kept id={record} {REFUSED} code=not_found record=stored" in env.log()
        assert await renewal.flush(env.context, waiting) is True
        assert hub.opened(record)["token"] == renewed(1)[0]
        assert auth.run.counters["refresh"] == 1

    run(store_dsn, body)


@pytest.mark.parametrize("deleted", [True, False])
def test_the_second_programs_switch_changes_nothing_for_a_pending_renewal(store_dsn: str, deleted: bool) -> None:
    """The hub serves the first program's records also while `multi_agent` is off: an empty list is a proof."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        record = hub.add(login(), owner=ALICE)
        hub.programs, hub.state_api = False, 9
        hub.put_refusals = [(503, {"error": "unavailable"})]
        await poller(env, double).tick(DESIRED, DUE)
        [waiting] = await renewal.pending(env.context)
        if deleted:
            del hub.served[record]
        before = len(env.hub.requests)
        assert await renewal.flush(env.context, waiting) is True
        assert await renewal.pending(env.context) == []
        assert (f"pending_dropped id={record} reason=gone" in env.log()) is deleted
        assert "/v1/device/state" not in [item.target for item in env.hub.requests[before:]]

    run(store_dsn, body)


def test_a_renewal_needs_a_readable_due_record(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        record = hub.add(login(), owner=ALICE)
        polls = poller(env, double)
        await polls.tick(DESIRED, NOW)  # cached
        [item] = [found for found in await cached(env) if found.id == record]
        renewer = renewal.Renewer(context=env.context)
        assert await renewer.renew(item, NOW) is False  # not due
        hub.refusals[record] = (503, {"error": "unavailable"})
        assert await renewer.renew(item, DUE) is False
        assert f"renew_failed id={record} stage=record error=" in env.log()
        del hub.refusals[record]
        del hub.served[record]
        assert await renewer.renew(item, DUE + renewal.RETRY_S) is False  # gone at the hub
        primary = hub.add(login(), owner=ALICE, primary=True, record_id=record)
        assert primary == record
        assert await renewer.renew(item, DUE + renewal.RETRY_S) is False  # never the primary record
        assert auth.run.counters.get("refresh", 0) == 0
        # a record that does not open has no known expiry: measured, never renewed
        del hub.served[record]
        other = hub.add(login(), owner=ALICE)
        await polls.tick(DESIRED, NOW + 900)
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.subscription_cache SET record = jsonb_set(record, '{ct}', '\"AAAA\"') WHERE id = %s",
                (other,),
            )
        polls.expiry.clear()
        await polls.tick(DESIRED, DUE + LIFETIME)
        assert other not in polls.expiry  # read again at the next tick

    run(store_dsn, body)


def test_a_refusal_that_cannot_be_written_is_tried_again(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        record = hub.add(login(refresh="unknown-to-the-provider"), owner=ALICE)
        polls = poller(env, double)
        hub.put_refusals = [(503, {"error": "unavailable"})]
        await polls.tick(DESIRED, DUE)
        assert f"relogin_failed id={record} error=CredentialUnavailable" in env.log()
        # three conflicts with the same record: nothing marked
        hub.put_refusals = [CONFLICT] * 3
        await polls.tick(DESIRED, DUE + renewal.RETRY_S)
        assert "relogin" not in str(hub.served[record].record["header"])
        assert len(hub.puts) == 4
        # the record is gone after the conflict: nothing to mark
        hub.put_refusals = [CONFLICT]
        original = hub.answer
        calls = {"n": 0}

        def answer(record_id: str) -> tuple[int, Any]:
            calls["n"] += 1
            if calls["n"] == 2:
                hub.served.pop(record_id, None)
            return original(record_id)

        hub.answer = answer  # type: ignore[method-assign]
        await polls.tick(DESIRED, DUE + 2 * renewal.RETRY_S)
        assert record not in hub.served

    run(store_dsn, body)


def test_answers_of_the_token_endpoint_out_of_form_are_refused() -> None:
    assert renewal._json(httpx.Response(200, content=b"not json")) == {}
    assert renewal._json(httpx.Response(200, json=[1])) == {}
    good = {"access_token": "a" * 20, "expires_in": 60}
    assert renewal._fields(good, 0.0) == {"token": "a" * 20, "expires_at": time_text(60.0)}
    for bad in ({"expires_in": 60}, {**good, "access_token": "with space"}, {**good, "refresh_token": 7},
                {**good, "refresh_token": "with space"}):  # fmt: skip
        assert renewal._fields(bad, 0.0) is None, bad
    # secondary fields never discard an answer whose refresh token the provider already rotated
    fallback = time_text(float(renewal.DEFAULT_EXPIRES_IN))
    for odd in (True, 0, "60", renewal.MAX_EXPIRES_IN + 1):
        assert renewal._fields({**good, "expires_in": odd}, 0.0) == {"token": "a" * 20, "expires_at": fallback}
    assert renewal._fields({**good, "expires_in": 60.5}, 0.0)["expires_at"] == time_text(60.5)  # type: ignore[index]
    found = renewal._fields(
        {**good, "scope": "user:profile Not-A-Scope user:inference", "refresh_token": "r" * 20}, 0.0
    )
    assert found == {
        "token": "a" * 20,
        "expires_at": time_text(60.0),
        "refresh_token": "r" * 20,
        "scopes": ["user:inference", "user:profile"],
    }
    assert "scopes" not in renewal._fields({**good, "scope": 7}, 0.0)  # type: ignore[operator]
    many = ["scope:" + "a" * n for n in range(1, MAX_SCOPES + 2)]
    assert "scopes" not in renewal._fields({**good, "scope": " ".join(many)}, 0.0)  # type: ignore[operator]
    assert renewal._fields({**good, "scope": " ".join(many[1:])}, 0.0)["scopes"] == many[1:]  # type: ignore[index]
    assert renewal.expires({**login(), "expires_at": "x"}) is None
    assert renewal.expires({"kind": "setup_token"}) is None


DAY_S = 86_400
SECRET = "SECRETMARK"


@pytest.mark.parametrize(
    ("answer", "cause"),
    [
        ({"error": "invalid_grant", "error_description": "Refresh token expired"}, "expired"),
        ({"error": "invalid_grant", "error_description": "Refresh token has been revoked"}, "revoked"),
        ({"error": "invalid_grant", "error_description": "Refresh token was already used"}, "replaced"),
        ({"error": "invalid_grant", "error_description": "Refresh token not found or invalid"}, "not_found"),
        ({"error": "refresh_token_expired"}, "expired"),
        ({"error": {"code": "refresh_token_reused", "message": "expired or revoked"}}, "replaced"),
        ({"error": {"type": "token_invalidated"}}, "revoked"),
        ({"error": {"message": "Your token does not exist"}}, "not_found"),
        ({"error": {"message": 7}, "code": "refresh_token_expired"}, "expired"),
        ({"error": "invalid_grant"}, "unknown"),
        ({"error": "invalid_grant", "error_description": "Refresh token not found or expired"}, "unknown"),
        ({"error": ["expired"], "error_description": None}, "unknown"),
        ({"error": "invalid_grant", "error_description": "Refresh token is not expired"}, "unknown"),
        ({"error": "invalid_grant", "error_description": "The token wasn't revoked"}, "unknown"),
        ({"error": "invalid_grant", "error_description": "The token has never been replaced"}, "unknown"),
        ({"error": "invalid_grant", "error_description": "An unexpired session exists"}, "unknown"),
        ({"error": {"code": "token_not_revoked"}}, "unknown"),
        ({}, "unknown"),
    ],
)
def test_why_a_renewal_was_refused_is_one_word_of_a_closed_set(answer: dict[str, Any], cause: str) -> None:
    assert renewal.refusal_cause(answer) == cause
    for unanswered, said in ((True, "yes"), (False, "no")):
        for status in renewal.REFUSALS:
            words = renewal.refusal_words(status, answer, unanswered=unanswered)
            assert words == f"status={status} cause={cause} unanswered={said}"
        assert renewal.refusal_words(503, answer, unanswered=unanswered) == "status=503"


def test_only_a_request_that_may_have_reached_the_provider_counts_as_unanswered() -> None:
    for sent in (httpx.ReadTimeout(""), httpx.WriteTimeout(""), httpx.ReadError(""), httpx.RemoteProtocolError("")):
        assert renewal.was_sent(sent) is True
    for unsent in (httpx.ConnectError(""), httpx.ConnectTimeout(""), httpx.PoolTimeout("")):
        assert renewal.was_sent(unsent) is False


@pytest.mark.parametrize(
    ("first", "unanswered"), [(httpx.ReadTimeout("lost"), "yes"), (httpx.ConnectTimeout("never sent"), "no")]
)
def test_a_refusal_after_a_lost_answer_says_so_and_never_the_text_of_the_provider(
    store_dsn: str, first: httpx.HTTPError, unanswered: str
) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        ends = time_text(NOW + 20 * DAY_S)
        record = hub.add(login(login_ends_at=ends), owner=ALICE)
        await poller(env, double).tick(DESIRED, NOW)
        [item] = await cached(env)
        said = {"error": "invalid_grant", "error_description": f"Refresh token expired {SECRET}"}
        answers: list[httpx.HTTPError | httpx.Response] = [first, httpx.Response(400, json=said)]
        timeouts: list[Any] = []

        def handler(request: httpx.Request) -> httpx.Response:
            timeouts.append(request.extensions["timeout"])
            answer = answers.pop(0)
            if isinstance(answer, httpx.HTTPError):
                raise answer
            return answer

        found = renewal.Renewer(
            context=env.context, client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
        )
        assert await found.renew(item, DUE, force=True) is False
        assert await found.renew(item, DUE + renewal.RETRY_S, force=True) is True
        log = env.log()
        assert f"renew_failed id={record} error={type(first).__name__}\n" in log
        assert f"renew_refused id={record} status=400 cause=expired unanswered={unanswered}\n" in log
        for secret in (SECRET, TOKEN, REFRESH):
            assert secret not in log
        # the answer has longer than every other step: one that comes too late loses the new refresh token
        once = renewal.TIMEOUT_S
        assert timeouts == 2 * [{"connect": once, "read": 2 * once, "write": once, "pool": once}]
        marked = hub.opened(record)
        assert (marked["relogin"], marked["login_ends_at"]) == (renewal.RELOGIN, ends)

    run(store_dsn, body)


def test_a_renewal_that_worked_ends_the_note_of_a_lost_answer_and_keeps_the_end_it_tells(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        record = hub.add(login(), owner=ALICE)
        await poller(env, double).tick(DESIRED, NOW)
        [item] = await cached(env)
        answer = {"access_token": "a" * 20, "expires_in": 60, "refresh_token_expires_in": 30 * DAY_S}
        transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=answer))
        found = renewal.Renewer(context=env.context, client=lambda: httpx.AsyncClient(transport=transport))
        found.unanswered[record] = item.login
        assert await found.renew(item, DUE, force=True) is True
        assert found.unanswered == {}
        stored = hub.opened(record)
        assert (stored["token"], stored["login_ends_at"]) == ("a" * 20, time_text(DUE + 30 * DAY_S))
        assert SCHEMAS.errors("credentials/claude_subscription.json", stored) == []

    run(store_dsn, body)


def test_the_note_of_a_lost_answer_goes_with_its_login(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        record = hub.add(login(), owner=ALICE)
        await poller(env, double).tick(DESIRED, NOW)
        [item] = await cached(env)
        transport = httpx.MockTransport(lambda _request: httpx.Response(400, json={"error": "invalid_request"}))
        found = renewal.Renewer(context=env.context, client=lambda: httpx.AsyncClient(transport=transport))
        found.unanswered[record] = (record, item.version + 1, None)
        await found.renew(item, DUE, force=True)
        assert found.unanswered == {}
        assert "status=400 cause=unknown unanswered=no" in env.log()

    run(store_dsn, body)


def test_the_end_of_a_login_an_answer_tells_is_read_and_anything_else_changes_nothing() -> None:
    good = {"access_token": "a" * 20, "expires_in": 60}
    for seconds in (30 * DAY_S, 30.5 * DAY_S):
        found = renewal._fields({**good, "refresh_token_expires_in": seconds}, NOW)
        assert found is not None
        assert found["login_ends_at"] == time_text(NOW + seconds)
    odds: tuple[Any, ...] = (None, True, "2592000", 0, -5, float("nan"), float("inf"), 10**400, [], DAY_S)
    for odd in odds:
        found = renewal._fields({**good, "refresh_token_expires_in": odd}, NOW)
        assert found is not None
        assert "login_ends_at" not in found, odd
    # a near end counts once the record has one: then the login is known to have an end of its own
    near = renewal._fields({**good, "refresh_token_expires_in": DAY_S}, NOW, ends=True)
    assert near is not None
    assert near["login_ends_at"] == time_text(NOW + DAY_S)
    kept = renewal._merge({"login_ends_at": "before", "relogin": "x"}, {"token": "t"})
    assert kept == {"login_ends_at": "before", "token": "t"}
    assert renewal._merge(kept, {"login_ends_at": "after"})["login_ends_at"] == "after"


def test_a_renewal_with_a_waiting_row_only_writes_it(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble, auth: AuthPageDouble) -> None:
        grant(auth)
        record = hub.add(login(), owner=ALICE)
        hub.put_refusals = [(503, {"error": "unavailable"})]
        await poller(env, double).tick(DESIRED, DUE)
        [item] = [found for found in await cached(env) if found.id == record]
        assert await renewal.Renewer(context=env.context).renew(item, DUE + 1, force=True) is True
        assert hub.opened(record)["token"] == renewed(1)[0]
        assert auth.run.counters["refresh"] == 1

    run(store_dsn, body)
