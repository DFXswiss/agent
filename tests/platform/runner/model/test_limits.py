"""U-RUN-model (KOR-50, ADR-081 sections 2 and 6; KONZEPT E-73, ADR-818 sections 6 and 10): what is left of the
runner's limits is naming - the access keys of this device - and what every read of a usage endpoint shares. The runner
keeps no limit: nothing here marks, releases or ranks an access."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx

from agent_runner.model import access, limits, pauses
from agent_runner.quota import reader
from agent_runner.quota.reader import QuotaOptions

from ..sessions.kit import session_id
from .fallback_kit import ENTRY_A, T0, FKit, on_entry, order
from .kit import ALICE, TOKEN, api_key_body, store_record
from .test_orders import case, started


def test_the_access_keys_of_a_device() -> None:
    assert limits.own_key("o") == "own:o"
    assert limits.operator_key(ENTRY_A) == f"operator:{ENTRY_A}"
    assert limits.dfx_key("d") == "dfxkey:d"
    platform = SimpleNamespace(device_id="d", device_kind="platform")
    org = SimpleNamespace(device_id="d", device_kind="org")
    on_platform = SimpleNamespace(model_access="platform", owner_id="o")
    on_subscription = SimpleNamespace(model_access="subscription", owner_id="o")
    # DFX access: the limited key of an org device, no key on a platform device
    assert limits.access_key(org, on_platform, None) == "dfxkey:d"
    assert limits.access_key(platform, on_platform, None) is None
    # a subscription: the entry the session is bound to, else the owner's own (an owner the row does not name: none)
    assert limits.access_key(platform, on_subscription, ENTRY_A) == f"operator:{ENTRY_A}"
    assert limits.access_key(platform, on_subscription, None) == "own:o"
    assert limits.access_key(platform, SimpleNamespace(model_access="subscription", owner_id=None), None) == "own:"
    # an API key has no access key
    assert limits.access_key(platform, SimpleNamespace(model_access="api_key", owner_id="o"), None) is None


def test_what_every_read_of_a_usage_endpoint_shares() -> None:
    context = SimpleNamespace()
    assert reader.client_of(context) is reader.default_client
    context.quota_options = QuotaOptions()
    assert reader.client_of(context) is reader.default_client

    def client() -> httpx.AsyncClient:
        return httpx.AsyncClient()

    context.quota_options = QuotaOptions(client=client)
    assert reader.client_of(context) is client
    assert reader.headers(TOKEN)["Authorization"] == f"Bearer {TOKEN}"
    assert reader.headers(TOKEN)["anthropic-beta"] == reader.OAUTH_BETA
    # the wait after its own `429`: what the endpoint demands, but never less than the shortest one
    assert reader.backoff(httpx.Response(429, headers={"retry-after": "1200"}), T0) == 1200.0
    assert reader.backoff(httpx.Response(429), T0) == reader.RATE_LIMIT_MIN_S
    assert limits.PROBE_S == 900.0


def test_the_access_a_session_runs_on_is_what_its_start_stored(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        store_record(found.env, "anthropic_api_key", api_key_body())
        bound = await started(found, 1, on_entry("a"))
        own = await started(found, 2, order())
        keyed = await started(found, 3, order(1, "api_key"))
        assert await access.stored_access(env, await found.stored(bound)) == ("operator", f"operator:{ENTRY_A}")
        assert await access.stored_access(env, await found.stored(own)) == ("subscription", limits.own_key(ALICE))
        assert await access.stored_access(env, await found.stored(keyed)) == ("api_key", None)
        # sessions started before the label was stored: the binding still names the entry; a `subscription` without
        # either is unknown; any other kind is its `model_access`
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET model_label = NULL, model_key = NULL")
        assert await access.stored_access(env, await found.stored(bound)) == ("operator", f"operator:{ENTRY_A}")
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
