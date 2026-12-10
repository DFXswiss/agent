"""U-RUN-model (KOR-50, ADR-081 sections 2 and 6; KONZEPT E-73, ADR-818 sections 6 and 10): what is left of the
runner's limits is naming and measurement - the access keys of this device, the latest quota reading of each token
file for the report, and one read of the usage endpoint against the local double. The runner keeps no limit: nothing
here marks, releases or ranks an access."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx

from agent_runner.model import access, limits, pauses
from agent_runner.quota import reader
from agent_runner.quota.reader import QuotaOptions, Reading

from ..quota.double import USAGE_PATH, UsageDouble
from ..sessions.kit import session_id
from .fallback_kit import T0, FKit, on_file, order, usage_document
from .kit import ALICE, TOKEN, api_key_body, store_record
from .test_orders import case, started


def test_the_access_keys_of_a_device() -> None:
    assert (limits.own_key("o"), limits.operator_key("a"), limits.dfx_key("d")) == ("own:o", "operator:a", "dfxkey:d")
    platform = SimpleNamespace(device_id="d", device_kind="platform")
    org = SimpleNamespace(device_id="d", device_kind="org")
    on_platform = SimpleNamespace(model_access="platform", owner_id="o")
    on_subscription = SimpleNamespace(model_access="subscription", owner_id="o")
    # DFX access: the limited key of an org device, no key on a platform device
    assert limits.access_key(org, on_platform, None) == "dfxkey:d"
    assert limits.access_key(platform, on_platform, None) is None
    # a subscription: the entry the session is bound to, else the owner's own (an owner the row does not name: none)
    assert limits.access_key(platform, on_subscription, "a") == "operator:a"
    assert limits.access_key(platform, on_subscription, None) == "own:o"
    assert limits.access_key(platform, SimpleNamespace(model_access="subscription", owner_id=None), None) == "own:"
    # an API key has no access key
    assert limits.access_key(platform, SimpleNamespace(model_access="api_key", owner_id="o"), None) is None


def test_a_reading_is_kept_for_the_report_and_marks_nothing() -> None:
    context = SimpleNamespace()
    found = limits.limits_for(context)
    assert limits.limits_for(context) is found
    assert found.readings == {}
    reading = Reading(readable=True, windows=(), fetched_at=T0)
    limits.note(context, limits.operator_key("a"), reading)
    assert found.readings == {"operator:a": reading}
    # the memory holds readings and nothing else: no mark, no block, no deferral
    assert vars(found) == {"readings": {"operator:a": reading}}
    assert limits.PROBE_S == 900.0


def test_one_read_of_the_usage_endpoint() -> None:
    async def main() -> None:
        with UsageDouble(TOKEN, offset=5) as double:
            context = SimpleNamespace(config=SimpleNamespace(anthropic_usage_url=double.url + USAGE_PATH))
            assert reader.client_of(context) is reader.default_client
            context.quota_options = QuotaOptions()
            assert reader.client_of(context) is reader.default_client
            found = await reader.read(context, TOKEN, T0)
            assert found is not None
            assert (found.readable, found.fetched_at, [w["window"] for w in found.windows][:2]) == (
                True,
                T0,
                ["five_hour", "seven_day"],
            )
            assert double.requests[-1][1]["anthropic-beta"] == reader.OAUTH_BETA
            # a token the endpoint refuses: not readable; nothing is known after any other answer
            assert await reader.read(context, "wrong-token", T0) == Reading(readable=False, fetched_at=T0)
            double.queue(USAGE_PATH, 500, {})
            assert await reader.read(context, TOKEN, T0) is None
            double.queue(USAGE_PATH, 200, b"not json")
            assert await reader.read(context, TOKEN, T0) is None
            double.queue(USAGE_PATH, 200, {"five_hour": "x"})
            assert await reader.read(context, TOKEN, T0) is None
            double.queue(USAGE_PATH, 200, usage_document(five=100.0))
            full = await reader.read(context, TOKEN, T0)
            assert full is not None
            assert next(w["used_percent"] for w in full.windows) == 100.0
            # its own `429`: nothing is known, and the wait the endpoint demands before the next read
            double.queue(USAGE_PATH, 429, {}, {"retry-after": "1200"})
            assert await reader.ask(context, TOKEN, T0) == (None, 1200.0)
            double.queue(USAGE_PATH, 429, {})
            assert await reader.ask(context, TOKEN, T0) == (None, reader.RATE_LIMIT_MIN_S)
            assert await reader.ask(context, TOKEN, T0) == (found, None)

            def broken() -> httpx.AsyncClient:
                return httpx.AsyncClient(transport=httpx.MockTransport(fail))

            def fail(_request: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("down")

            context.quota_options = QuotaOptions(client=broken)
            assert await reader.read(context, TOKEN, T0) is None

    asyncio.run(main())


def test_the_access_a_session_runs_on_is_what_its_start_stored(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        store_record(found.env, "anthropic_api_key", api_key_body())
        bound = await started(found, 1, on_file("a"))
        own = await started(found, 2, order())
        keyed = await started(found, 3, order(1, "api_key"))
        assert await access.stored_access(env, await found.stored(bound)) == ("operator", "operator:a")
        assert await access.stored_access(env, await found.stored(own)) == ("subscription", limits.own_key(ALICE))
        assert await access.stored_access(env, await found.stored(keyed)) == ("api_key", None)
        # sessions started before the label was stored: the binding still names the entry; a `subscription` without
        # either is unknown; any other kind is its `model_access`
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET model_label = NULL, model_key = NULL")
        assert await access.stored_access(env, await found.stored(bound)) == ("operator", "operator:a")
        assert await access.stored_access(env, await found.stored(own)) is None
        assert await access.stored_access(env, await found.stored(keyed)) == ("api_key", None)

    case(store_dsn, tmp_path, body)


def test_without_a_daemon_context_no_session_holds_its_prompts() -> None:
    assert pauses.holding(None) == set()
    assert pauses.held(None, session_id(1)) is False
    context = SimpleNamespace()
    assert pauses.holding(context) == set()
    pauses.pend(context, session_id(1))
    assert pauses.held(context, session_id(1))
    assert not pauses.held(context, session_id(2))
