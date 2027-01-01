"""`GET /v1/health/subscriptions` (03-api.md section 4.1, contracts/changes/HEALTH-SUBSCRIPTIONS.md): the settings and
the route - only for the internal monitor that holds the dedicated read-only token (`401 unauthorized` for every other
request, before anything of the state is read), absent without the settings, a hub that refuses to start with only one
of them, `503 unavailable` without a fresh state of the job, `200` with the stored state and nothing more, never kept by
a shared cache, no query parameter. The rule and the scope are tested in
`tests/platform/hub/models/test_health_subscriptions.py`."""

from __future__ import annotations

import dataclasses
import hashlib
import secrets
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.config import (
    HEALTH_SUBSCRIPTION_ORG,
    HEALTH_SUBSCRIPTION_TOKEN_SHA256,
    ConfigError,
    HubConfig,
    load_config,
)
from agent_hub.crypto.encoding import format_time
from agent_hub.health import routes as health_routes
from agent_hub.health import subscriptions
from agent_hub.health.subscriptions import StateStore, SubscriptionState, Waiting
from agent_hub.http import timing
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, HubHarness, hub_environ, start_hub

ORG = "0193002d-0000-7000-8000-00000000d0f0"
TOKEN = secrets.token_urlsafe(32)
"""A token made for this test run only: no token is ever written into the repository."""
DIGEST = hashlib.sha256(TOKEN.encode()).hexdigest()
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PATH = "/v1/health/subscriptions"


def test_settings_both_or_neither() -> None:
    assert (HEALTH_SUBSCRIPTION_ORG, HEALTH_SUBSCRIPTION_TOKEN_SHA256) == (
        "AGENT_HUB_HEALTH_SUBSCRIPTION_ORG",
        "AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256",
    )
    neither = load_config(hub_environ())
    assert (neither.health_subscription_org, neither.health_subscription_token_sha256) == (None, None)
    both = load_config(
        hub_environ(AGENT_HUB_HEALTH_SUBSCRIPTION_ORG=ORG, AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256=DIGEST)
    )
    assert both.health_subscription_org == ORG
    assert both.health_subscription_token_sha256 == bytes.fromhex(DIGEST)
    # the digest never shows in the configuration's text
    assert DIGEST not in repr(both)
    together = "must be set together"
    with pytest.raises(ConfigError, match=together):
        load_config(hub_environ(AGENT_HUB_HEALTH_SUBSCRIPTION_ORG=ORG))
    with pytest.raises(ConfigError, match=together):
        load_config(hub_environ(AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256=DIGEST))
    for wrong in ("DFX", ORG.upper(), ORG + "0"):
        with pytest.raises(ConfigError, match="AGENT_HUB_HEALTH_SUBSCRIPTION_ORG must be an organization ID"):
            load_config(
                hub_environ(AGENT_HUB_HEALTH_SUBSCRIPTION_ORG=wrong, AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256=DIGEST)
            )
    for wrong in (TOKEN, DIGEST.upper(), DIGEST[:-1]):
        with pytest.raises(ConfigError, match="must be a SHA-256") as refused:
            load_config(
                hub_environ(AGENT_HUB_HEALTH_SUBSCRIPTION_ORG=ORG, AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256=wrong)
            )
        assert wrong not in str(refused.value)


@pytest.fixture
def states(monkeypatch: pytest.MonkeyPatch) -> StateStore:
    store = StateStore()
    monkeypatch.setattr(subscriptions, "STATES", store)
    return store


@pytest.fixture
def org_hub(
    hub_config: HubConfig, hub_pool: ConnectionPool[psycopg.Connection[Any]], clock: FixedClock
) -> Iterator[HubHarness]:
    """The test hub with both settings."""
    config = dataclasses.replace(
        hub_config, health_subscription_org=ORG, health_subscription_token_sha256=bytes.fromhex(DIGEST)
    )
    yield from start_hub(config, hub_pool, clock)


def _waiting(states: StateStore) -> SubscriptionState:
    since = FIXED_NOW - timedelta(hours=5)
    waiting = (Waiting("renewal_failed", "human_check", since), Waiting("unreadable", "manual", None))
    state = SubscriptionState("waiting", FIXED_NOW - timedelta(seconds=60), waiting)
    states.put(ORG, state)
    return state


def test_route_absent_without_settings(hub: HubHarness) -> None:
    response = hub.anon.get(PATH, headers=AUTH)
    assert response.status_code == 404
    assert response.json() == {"error": "not_found"}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer "},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": f"Bearer {TOKEN}x"},
        {"Authorization": f"Bearer {DIGEST}"},
        {"Authorization": "Bearer " + "a" * (subscriptions.MAX_TOKEN_CHARS + 1)},
    ],
    ids=["none", "empty", "blank", "basic", "wrong", "the-digest", "too-long"],
)
def test_route_refuses_every_request_without_the_token(
    org_hub: HubHarness, states: StateStore, headers: dict[str, str]
) -> None:
    """Nothing of the counts, causes or times, and not even whether a state is fresh, reaches a caller without the
    token."""
    _waiting(states)
    response = org_hub.anon.get(PATH, headers=headers)
    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized"}
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["cache-control"] == "no-store"
    for leak in ("renewal_failed", "waiting", "human_check"):
        assert leak not in response.text
    states._entries.clear()
    assert org_hub.anon.get(PATH, headers=headers).status_code == 401  # also no 503 without the token


def test_route_without_a_fresh_state_is_unavailable(org_hub: HubHarness, states: StateStore) -> None:
    response = org_hub.anon.get(PATH, headers=AUTH)
    assert response.status_code == 503
    assert response.json() == {"error": "unavailable"}
    assert response.headers["cache-control"] == "no-store"
    states.put(ORG, SubscriptionState("ok", FIXED_NOW - timedelta(seconds=subscriptions.CACHE_SECONDS)))
    assert org_hub.anon.get(PATH, headers=AUTH).status_code == 503


def test_route_waiting_is_200_with_counts_only(org_hub: HubHarness, states: StateStore) -> None:
    _waiting(states)
    response = org_hub.anon.get(PATH, headers=AUTH)  # the contract hook validates the body
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "waiting"
    assert body["waiting"] == 2
    assert [item["cause"] for item in body["causes"]] == ["renewal_failed", "unreadable"]
    assert body["oldest_since"] == format_time(FIXED_NOW - timedelta(hours=5))
    assert response.headers["cache-control"] == "no-store"
    for leak in (ORG, TOKEN, DIGEST):
        assert leak not in response.text


def test_route_ok_is_200_and_the_scheme_is_case_insensitive(org_hub: HubHarness, states: StateStore) -> None:
    states.put(ORG, SubscriptionState("ok", FIXED_NOW))
    response = org_hub.anon.get(PATH, headers={"Authorization": f"bearer {TOKEN}"})
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["causes"] == []


def test_route_takes_no_parameter(org_hub: HubHarness, states: StateStore) -> None:
    """No caller chooses the organization: a query parameter is refused before the route runs."""
    states.put(ORG, SubscriptionState("ok", FIXED_NOW))
    response = org_hub.anon.get(
        PATH,
        headers=AUTH,
        params={"org": "0193002d-0000-7000-8000-000000000001"},
        extensions={"contract": False},  # a request the contract refuses, sent on purpose
    )
    assert response.status_code == 400
    assert response.json()["error"] == "request_invalid"


def test_route_answers_without_a_statement(
    org_hub: HubHarness, states: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule E-87 (ADR-1191 section 2), M46 of hub-call-inventory.md: every request, answered or refused, as the hub
    records it itself, owns no database statement - it reads only the job's stored state, here one of 1000 waiting
    subscriptions (12 of each within the anonymous rate limit). The hub's own figure of the slowest request is printed
    and judged by no test: the rule of the maximum response times is the measurement's (ADR-3753)."""
    since = FIXED_NOW - timedelta(hours=1)
    states.put(ORG, SubscriptionState("waiting", FIXED_NOW, (Waiting("unreadable", "manual", since),) * 1000))
    fresh = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", fresh)
    for headers in (AUTH, {}) * 12:
        assert org_hub.anon.get(PATH, headers=headers).status_code in (200, 401)
    snapshot = fresh.snapshot()
    (route,) = [found for found in snapshot.routes if found.route == PATH]
    assert route.count == 24
    print(f"{PATH}: the slowest of {route.count} requests {route.largest * 1000:.2f} ms, {route.over} over the bound")
    assert not [found for found in snapshot.statements if PATH in found.owner]


def test_the_token_check_alone() -> None:
    digest = bytes.fromhex(DIGEST)
    assert health_routes._token_admitted(f"Bearer {TOKEN}", digest)
    assert health_routes._token_admitted(f"BEARER  {TOKEN} ", digest)
    assert not health_routes._token_admitted(None, digest)
    assert not health_routes._token_admitted("Bearer \udcff", digest)
