"""`GET /v1/health` and `GET /v1/config` against contracts/api/ (03-api.md section 4.1)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.signing import b64url_encode
from agent_hub import __version__
from agent_hub.config import COMMIT, LIMITS, UNKNOWN_COMMIT, HubConfig, load_config, parse_commit
from tests.platform.hub.conftest import (
    TEST_HUB_KEY_ID,
    FixedClock,
    HubDatabase,
    HubHarness,
    hub_environ,
    raw_public,
    root_private_key,
    start_hub,
)

SHA = "6775b921cd4fbdc619f25a6754df6d51f9e299c2"


def test_health(hub: HubHarness) -> None:
    """The test hub's environment names no commit: `unknown`, still `200`."""
    response = hub.anon.get("/v1/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "version": __version__, "commit": UNKNOWN_COMMIT}
    assert "agent-hub-signature" not in response.headers


def _health_with(
    environ_commit: str | None,
    migrated_db: HubDatabase,
    pool: ConnectionPool[psycopg.Connection[Any]],
    clock: FixedClock,
) -> dict[str, Any]:
    overrides = {} if environ_commit is None else {COMMIT: environ_commit}
    config: HubConfig = load_config(hub_environ(migrated_db, **overrides))
    harness = start_hub(config, pool, clock)
    hub = next(harness)
    try:
        response = hub.anon.get("/v1/health")
        assert response.status_code == 200
        body: dict[str, Any] = response.json()
        return body
    finally:
        for _ in harness:  # runs the rest of the generator: the app's lifespan ends
            pass


def test_health_commit_present(
    migrated_db: HubDatabase, hub_pool: ConnectionPool[psycopg.Connection[Any]], clock: FixedClock
) -> None:
    """`AGENT_HUB_COMMIT` of the image is reported unchanged (an upper-case SHA in lower case)."""
    body = _health_with(SHA, migrated_db, hub_pool, clock)
    assert body == {"ok": True, "version": __version__, "commit": SHA}
    assert _health_with(SHA.upper(), migrated_db, hub_pool, clock)["commit"] == SHA


def test_health_commit_missing(
    migrated_db: HubDatabase, hub_pool: ConnectionPool[psycopg.Connection[Any]], clock: FixedClock
) -> None:
    """Unset or empty: the hub starts and reports `unknown` (no crash, no 503)."""
    assert _health_with(None, migrated_db, hub_pool, clock)["commit"] == UNKNOWN_COMMIT
    assert _health_with("", migrated_db, hub_pool, clock)["commit"] == UNKNOWN_COMMIT


@pytest.mark.parametrize(
    "value",
    [
        SHA[:12],  # short SHA
        SHA + "0",  # 41 characters
        SHA[:-1] + "g",  # not hex
        f" {SHA}",  # surrounding space
        f"{SHA}\n",  # trailing line feed
        "main",  # a branch name
        "unknown",  # the marker itself is no commit either, and stays the marker
    ],
)
def test_health_commit_malformed(
    value: str, migrated_db: HubDatabase, hub_pool: ConnectionPool[psycopg.Connection[Any]], clock: FixedClock
) -> None:
    """A malformed value never starts a crash and is never passed on: `unknown`."""
    assert _health_with(value, migrated_db, hub_pool, clock)["commit"] == UNKNOWN_COMMIT


def test_parse_commit() -> None:
    assert parse_commit(SHA) == SHA
    assert parse_commit(SHA.upper()) == SHA
    assert parse_commit(None) == UNKNOWN_COMMIT
    assert parse_commit("") == UNKNOWN_COMMIT
    assert parse_commit(SHA[:39]) == UNKNOWN_COMMIT
    assert parse_commit(SHA + "a") == UNKNOWN_COMMIT
    assert parse_commit("z" * 40) == UNKNOWN_COMMIT
    # the setting is known: it never stops the start, whatever its value
    assert COMMIT == "AGENT_HUB_COMMIT"
    assert load_config(hub_environ(AGENT_HUB_COMMIT="not a commit")).commit == UNKNOWN_COMMIT
    assert load_config(hub_environ(AGENT_HUB_COMMIT=SHA)).commit == SHA
    assert load_config(hub_environ()).commit == UNKNOWN_COMMIT


def test_health_signed_is_signed(hub: HubHarness) -> None:
    response = hub.root.get("/v1/health")
    assert response.status_code == 200
    assert response.extensions["hub_signature"] is True


def test_health_unavailable_without_database(hub: HubHarness) -> None:
    hub.pool.close()
    response = hub.anon.get("/v1/health")
    assert response.status_code == 503
    assert response.json() == {"error": "unavailable"}


def test_config(hub: HubHarness) -> None:
    response = hub.anon.get("/v1/config")
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    signer = hub.config.signer()
    assert body["rp_id"] == "localhost"
    assert body["origin"] == "http://localhost:8788"
    assert body["platform_root_key"] == b64url_encode(raw_public(root_private_key()))
    assert body["hub_key"] == {"id": TEST_HUB_KEY_ID, "public_key": signer.public_key_text}
    assert body["version"] == __version__
    # the fixed limits and the subagent settings with their defaults (ADR-088 section 2; 0 = no limit, except
    # `subagent_max_task_live` and `subagent_max_device_waiting`, which have no 0)
    assert body["limits"] == {
        **LIMITS,
        "subagent_max_depth": 5,
        "subagent_max_running": 0,  # no number running at once (ADR-075 addendum 2)
        "subagent_max_total": 0,
        "subagent_max_runtime_seconds": 0,
        "subagent_max_task_live": 20,  # no 0: the sessions of a task while a first child waits (#2046)
        "subagent_max_device_waiting": 100,  # no 0: the waiting first children of a device (#2046)
    }
    assert body["defaults"] == {"platform": "deepseek/deepseek-v4.1-flash-1017"}
    assert body["models"]["platform"] == [
        "deepseek/deepseek-v4.1-flash-1017",
        "deepseek/deepseek-v4.1-flash-1214",
        "deepseek/deepseek-v4-pro",
    ]
    assert "claude-opus-5-5" in body["models"]["api_key"]
    assert body["models"]["subscription"] == body["models"]["api_key"]


@pytest.mark.parametrize("path", ["/v1/health", "/v1/config"])
def test_unknown_query_parameters_are_refused(hub: HubHarness, path: str) -> None:
    with pytest.raises(Exception, match="Additional properties"):
        hub.anon.get(path, params={"x": "1"})
    response = hub.anon.get(path, params={"x": "1"}, extensions={"contract": False})
    assert response.status_code == 400
    assert response.json() == {"error": "request_invalid"}
