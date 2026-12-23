"""U-HUB-health (contracts/changes/HEALTH-SUBSCRIPTIONS.md): the subscriptions of one organization that wait for their
owner - `agent_hub.health.subscriptions` and the job `health.subscription_state` - against a real PostgreSQL, on the
scene of the organization's figure (`test_subscription_summary_org`), which holds no record the organization owns:

- scope (owner decision of 2026-12-23): only the organization's own records count, so a member's record released to
  the organization's sessions by name or through the operator's pool and the operator's token files granted to it never
  count, whatever they need, and neither does a member's private or primary record, a record of another tenant or one
  that does not verify; the organization's own waiting record counts (`test_org_owned`, where the organization holds
  its key);
- healthy: nothing of the organization's own waits, the state is `ok`;
- unavailable: no run, a failed run or an old state is unknown (the route answers `503 unavailable`);
- the answer: counts and fixed words only, no record, owner, label or organization.
"""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.health import jobs as health_jobs
from agent_hub.health import subscriptions
from agent_hub.health.subscriptions import Served, StateStore, SubscriptionState, Waiting
from agent_hub.log.platform import PlatformState
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0
from tests.platform.hub.models.test_subscription_summary_org import UNREADABLE, _own, _platform, _scene

NEED = (
    "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
    " SELECT c.id, c.owner_id, %s, %s, %s, %s, %s FROM hub.credential c WHERE c.id = %s"
)
SINCE = T0 - timedelta(hours=5)
OK_BODY = {"status": "ok", "checked_at": format_time(T0), "waiting": 0, "causes": [], "oldest_since": None}


def _need(keys: Keys, record: str, cause: str = "renewal_failed", blocker: str | None = "human_check") -> None:
    """The stored need of the measuring device for `record` (as `need.store` keeps it), since `SINCE`."""
    keys.execute(NEED, cause, blocker, SINCE, SINCE, keys.device.id, record)


def _waiting(keys: Keys, platform: PlatformState | None) -> list[Waiting]:
    with keys.hub.pool.connection() as connection:
        return subscriptions.scope_waiting(connection, UUID(keys.org), T0, platform)


def _body(keys: Keys, platform: PlatformState | None) -> dict[str, Any]:
    with keys.hub.pool.connection() as connection:
        state = subscriptions.compute(connection, UUID(keys.org), T0, platform)
    assert state is not None
    return state.body()


@pytest.fixture
def states(monkeypatch: pytest.MonkeyPatch) -> StateStore:
    store = StateStore()
    monkeypatch.setattr(subscriptions, "STATES", store)
    return store


# --- scope ---


def test_a_members_record_released_to_the_organization_does_not_count(keys: Keys) -> None:
    """A member's records released by name with a check for humans and with an unreadable reading wait for that member,
    whom alone "My subscriptions" shows them: no admin of the organization can clear them, so they never count."""
    found = _scene(keys, own=False)
    _need(keys, found["named"])
    platform = _platform(keys, operators=(keys.bill.scene.admin.id,), granted=False)
    assert _waiting(keys, platform) == []
    assert _body(keys, platform) == OK_BODY


def test_a_granted_token_file_that_cannot_be_read_does_not_count(keys: Keys) -> None:
    """The operator's token files the platform log grants to the organization are shown only to the role `operator`:
    an unreadable one (max-02 of the scene) never counts."""
    _scene(keys, own=False)
    platform = _platform(keys, operators=(keys.bill.scene.admin.id,), granted=True)
    assert _waiting(keys, platform) == []
    assert _body(keys, platform) == OK_BODY


def test_the_operators_pool_does_not_count_even_with_the_grant(keys: Keys) -> None:
    """A member's record in the operator's pool reaches the organization's sessions through the grant, yet it is not
    the organization's: it never counts, with the grant or without a verified platform state."""
    found = _scene(keys, own=False)
    _need(keys, found["pooled"], "token_refused", "login_failed")
    assert _waiting(keys, None) == []
    assert _waiting(keys, _platform(keys, operators=(keys.bill.scene.admin.id,), granted=True)) == []


def test_foreign_tenants_and_private_subscriptions_never_count(keys: Keys) -> None:
    """A record released only to another organization, a member's private record and primary record, and a record
    that does not verify never count, whatever they need."""
    found = _scene(keys)
    for name in ("elsewhere", "own", "primary", "forged"):
        _need(keys, found[name])
    keys.execute(UNREADABLE, found["elsewhere"])
    _need(keys, _own(keys, keys.bill.scene.reader.id))
    assert _waiting(keys, _platform(keys, operators=(keys.bill.scene.admin.id,), granted=True)) == []


def test_another_organization_is_not_this_one(keys: Keys) -> None:
    found = _scene(keys)
    _need(keys, found["named"])
    with keys.hub.pool.connection() as connection:
        other = subscriptions.scope_waiting(connection, UUID("0193002d-0000-7000-8000-0000000000ff"), T0, None)
    assert other == []


def test_a_need_without_a_blocker_and_no_need_are_ok(keys: Keys) -> None:
    """A need the platform handles itself (no blocker) asks nobody; without a need nothing waits."""
    found = _scene(keys, own=False)
    _need(keys, found["unmeasured"], "token_expiring", None)
    assert _body(keys, None) == OK_BODY


# --- the answer ---


def test_the_body_counts_causes_and_the_oldest_since() -> None:
    """Counts per cause and blocker, sorted, and the oldest `since`; a case without a time counts without one."""
    waiting = (
        Waiting("unreadable", "manual", T0 - timedelta(hours=1)),
        Waiting("renewal_failed", "human_check", SINCE),
        Waiting("unreadable", "manual", None),
    )
    assert SubscriptionState("waiting", T0, waiting).body() == {
        "status": "waiting",
        "checked_at": format_time(T0),
        "waiting": 3,
        "causes": [
            {"cause": "renewal_failed", "blocker": "human_check", "count": 1},
            {"cause": "unreadable", "blocker": "manual", "count": 2},
        ],
        "oldest_since": format_time(SINCE),
    }


def test_the_answer_names_no_tenant_data(keys: Keys) -> None:
    """Counts and the hub's fixed words only: no record ID, owner, label, device or organization."""
    found = _scene(keys)
    _need(keys, found["named"])
    platform = _platform(keys, operators=(keys.bill.scene.admin.id,), granted=True)
    text = json.dumps(_body(keys, platform))
    scene = keys.bill.scene
    for leak in (*found.values(), scene.reader.id, scene.admin.id, scene.writer.id, keys.org, keys.device.id, "max-0"):
        assert leak not in text


# --- the job and unavailable ---


def _context(keys: Keys, org: str | None, now: Any = T0) -> Any:
    config = SimpleNamespace(health_subscription_org=org, platform_root_key=keys.hub.config.platform_root_key)
    return SimpleNamespace(config=config, pool=keys.hub.pool, clock=lambda: now)


def test_the_job_stores_ok_while_only_members_records_wait(keys: Keys, states: StateStore) -> None:
    found = _scene(keys, own=False)
    _need(keys, found["named"])
    assert health_jobs.refresh_subscription_state(_context(keys, keys.org)) is True
    served = states.served(keys.org, T0)
    assert served.state.body() == OK_BODY
    assert served.keep_seconds == subscriptions.CACHE_SECONDS


def test_an_unknown_organization_stores_nothing(keys: Keys, states: StateStore) -> None:
    """A mistyped setting (a UUID of no organization) never answers a green it cannot prove: nothing is stored, so
    the route answers `503 unavailable`."""
    unknown = "0193002d-0000-7000-8000-0000000000ff"
    assert health_jobs.refresh_subscription_state(_context(keys, unknown)) is False
    assert states._entries == {}
    with keys.hub.pool.connection() as connection:
        assert subscriptions.compute(connection, UUID(unknown), T0, None) is None


def test_the_job_without_setting_reads_nothing(keys: Keys, states: StateStore) -> None:
    assert health_jobs.refresh_subscription_state(_context(keys, None)) is False
    assert states._entries == {}


def test_the_job_is_registered() -> None:
    job = health_jobs.JOBS[1]
    assert (job.name, job.interval_seconds, job.at_start) == ("health.subscription_state", 60.0, False)
    assert job.run is health_jobs.refresh_subscription_state
    assert subscriptions.REFRESH_SECONDS * 5 == subscriptions.CACHE_SECONDS


def test_no_fresh_state_is_unknown() -> None:
    """No run yet, an old state, a state from the future: unknown, never the old answer."""
    store = StateStore()
    org = "0193002d-0000-7000-8000-000000000001"
    assert store.served(org, T0) == Served(subscriptions.UNKNOWN_STATE, 0)
    store.put(org, SubscriptionState("ok", T0))
    assert store.served(org, T0 + timedelta(seconds=299)).keep_seconds == 1
    assert store.served(org, T0 + timedelta(seconds=300)) == Served(subscriptions.UNKNOWN_STATE, 0)
    assert store.served(org, T0 - timedelta(seconds=1)) == Served(subscriptions.UNKNOWN_STATE, 0)
    assert not subscriptions.UNKNOWN_STATE.known
    assert subscriptions.UNKNOWN_STATE.body()["checked_at"] is None


def test_an_odd_since_has_no_time() -> None:
    assert subscriptions._since("not a time") is None
    assert subscriptions._since(None) is None


def test_record_waiting_without_records_reads_nothing(keys: Keys) -> None:
    with keys.hub.pool.connection() as connection:
        assert subscriptions.record_waiting(connection, [], T0, None) == []
        assert subscriptions._stored_needs(connection, []) == {}
