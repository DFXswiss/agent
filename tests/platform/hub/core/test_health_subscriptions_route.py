"""`GET /v1/health/subscriptions` (03-api.md section 4.1, contracts/changes/HEALTH-SUBSCRIPTIONS.md): the setting and
the route - absent without the setting, `503 unavailable` without a fresh state of the job, `200` with the stored
state and nothing more, no query parameter. The rule and the scope are tested in
`tests/platform/hub/models/test_health_subscriptions.py`."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.config import HEALTH_SUBSCRIPTION_ORG, ConfigError, HubConfig, load_config
from agent_hub.crypto.encoding import format_time
from agent_hub.health import subscriptions
from agent_hub.health.subscriptions import StateStore, SubscriptionState, Waiting
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, HubHarness, hub_environ, start_hub

ORG = "0193002d-0000-7000-8000-00000000d0f0"


def test_setting() -> None:
    assert HEALTH_SUBSCRIPTION_ORG == "AGENT_HUB_HEALTH_SUBSCRIPTION_ORG"
    assert load_config(hub_environ()).health_subscription_org is None
    assert load_config(hub_environ(AGENT_HUB_HEALTH_SUBSCRIPTION_ORG="")).health_subscription_org is None
    assert load_config(hub_environ(AGENT_HUB_HEALTH_SUBSCRIPTION_ORG=ORG)).health_subscription_org == ORG
    for wrong in ("DFX", ORG.upper(), ORG + "0"):
        with pytest.raises(ConfigError, match="AGENT_HUB_HEALTH_SUBSCRIPTION_ORG must be an organization ID"):
            load_config(hub_environ(AGENT_HUB_HEALTH_SUBSCRIPTION_ORG=wrong))


@pytest.fixture
def states(monkeypatch: pytest.MonkeyPatch) -> StateStore:
    store = StateStore()
    monkeypatch.setattr(subscriptions, "STATES", store)
    return store


@pytest.fixture
def org_hub(
    hub_config: HubConfig, hub_pool: ConnectionPool[psycopg.Connection[Any]], clock: FixedClock
) -> Iterator[HubHarness]:
    """The test hub with `AGENT_HUB_HEALTH_SUBSCRIPTION_ORG` set."""
    yield from start_hub(dataclasses.replace(hub_config, health_subscription_org=ORG), hub_pool, clock)


def test_route_absent_without_setting(hub: HubHarness) -> None:
    response = hub.anon.get("/v1/health/subscriptions")
    assert response.status_code == 404
    assert response.json() == {"error": "not_found"}


def test_route_without_a_fresh_state_is_unavailable(org_hub: HubHarness, states: StateStore) -> None:
    response = org_hub.anon.get("/v1/health/subscriptions")
    assert response.status_code == 503
    assert response.json() == {"error": "unavailable"}
    assert response.headers["cache-control"] == "no-store"
    states.put(ORG, SubscriptionState("ok", FIXED_NOW - timedelta(seconds=subscriptions.CACHE_SECONDS)))
    assert org_hub.anon.get("/v1/health/subscriptions").status_code == 503


def test_route_waiting_is_200_with_counts_only(org_hub: HubHarness, states: StateStore) -> None:
    since = FIXED_NOW - timedelta(hours=5)
    waiting = (Waiting("renewal_failed", "human_check", since), Waiting("unreadable", "manual", None))
    states.put(ORG, SubscriptionState("waiting", FIXED_NOW - timedelta(seconds=60), waiting))
    response = org_hub.anon.get("/v1/health/subscriptions")  # the contract hook validates the body
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "waiting"
    assert body["waiting"] == 2
    assert [item["cause"] for item in body["causes"]] == ["renewal_failed", "unreadable"]
    assert body["oldest_since"] == format_time(since)
    assert response.headers["cache-control"] == f"public, max-age={subscriptions.CACHE_SECONDS - 60}"
    assert ORG not in response.text


def test_route_ok_is_200(org_hub: HubHarness, states: StateStore) -> None:
    states.put(ORG, SubscriptionState("ok", FIXED_NOW))
    response = org_hub.anon.get("/v1/health/subscriptions")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["causes"] == []


def test_route_takes_no_parameter(org_hub: HubHarness, states: StateStore) -> None:
    """No caller chooses the organization: a query parameter is refused before the route runs."""
    states.put(ORG, SubscriptionState("ok", FIXED_NOW))
    response = org_hub.anon.get(
        "/v1/health/subscriptions",
        params={"org": "0193002d-0000-7000-8000-000000000001"},
        extensions={"contract": False},  # a request the contract refuses, sent on purpose
    )
    assert response.status_code == 400
    assert response.json()["error"] == "request_invalid"
