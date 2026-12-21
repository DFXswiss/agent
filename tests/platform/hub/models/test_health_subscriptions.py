"""U-HUB-health (contracts/changes/HEALTH-SUBSCRIPTIONS.md): the subscriptions of one organization that wait for their
owner - `agent_hub.health.subscriptions` and the job `health.subscription_state` - against a real PostgreSQL, on the
scene of the organization's figure (`test_subscription_summary_org`):

- affected: a released record with the stored need "check needed, the renewal failed" (`renewal_failed`,
  `human_check`), a released record with an unreadable reading and an unreadable token file wait;
- healthy: no need, or a need without a blocker, is `ok`;
- recovered: a cleared need leaves the count with the next run, back to `ok`;
- unavailable: no run, a failed run or an old state is unknown (the route answers `503 unavailable`);
- scope: a record released only to another organization (another tenant), a member's private record, a primary record,
  a record that does not verify and, without the grant, the pool and the token files never count; the answer names no
  record, owner, label or organization.
"""

from __future__ import annotations

import dataclasses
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
from tests.platform.hub.models.test_access import T0, _file, _further
from tests.platform.hub.models.test_subscription_summary_org import UNREADABLE, _own, _platform, _scene

NEED = (
    "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
    " SELECT c.id, c.owner_id, %s, %s, %s, %s, %s FROM hub.credential c WHERE c.id = %s"
)
SINCE = T0 - timedelta(hours=5)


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


def _causes(found: list[Waiting]) -> list[tuple[str, str]]:
    return sorted((item.cause, item.blocker) for item in found)


@pytest.fixture
def states(monkeypatch: pytest.MonkeyPatch) -> StateStore:
    store = StateStore()
    monkeypatch.setattr(subscriptions, "STATES", store)
    return store


# --- affected and healthy ---


def test_a_released_record_with_a_human_check_waits(keys: Keys) -> None:
    """The case of the list "Waiting for your login or check": check needed, the renewal failed."""
    found = _scene(keys, own=False)
    _need(keys, found["named"])
    platform = _platform(keys, operators=(keys.bill.scene.admin.id,), granted=False)
    # the released record with the unreadable reading waits for a login as well (`store.need_of`)
    assert _causes(_waiting(keys, platform)) == [("renewal_failed", "human_check"), ("unreadable", "manual")]
    body = _body(keys, platform)
    assert body["status"] == "waiting"
    assert body["waiting"] == 2
    assert body["causes"] == [
        {"cause": "renewal_failed", "blocker": "human_check", "count": 1},
        {"cause": "unreadable", "blocker": "manual", "count": 1},
    ]
    assert body["oldest_since"] == format_time(SINCE)
    assert body["checked_at"] == format_time(T0)


def test_a_need_without_a_blocker_and_no_need_are_ok(keys: Keys) -> None:
    """A need the platform handles itself (no blocker) asks nobody; without a need nothing waits."""
    scene = keys.bill.scene
    healthy = _further(keys, scene.reader.id, 20)
    expiring = _further(keys, scene.reader.id, 20)
    _need(keys, expiring, "token_expiring", None)
    body = _body(keys, None)
    assert body == {"status": "ok", "checked_at": format_time(T0), "waiting": 0, "causes": [], "oldest_since": None}
    assert healthy != expiring


def test_the_granted_token_file_that_cannot_be_read_waits(keys: Keys) -> None:
    _scene(keys, own=False)
    platform = _platform(keys, operators=(keys.bill.scene.admin.id,), granted=True)
    # max-02 cannot be read (the scene); max-01 and max-03 can or were never read
    assert _causes(_waiting(keys, platform)) == [("unreadable", "manual"), ("unreadable", "manual")]


# --- scope ---


def test_foreign_tenants_and_private_subscriptions_never_count(keys: Keys) -> None:
    """Only the organization's own releases: a record released only to another organization, a member's private
    record and primary record, and a record that does not verify never count, whatever they need."""
    found = _scene(keys)
    for name in ("elsewhere", "own", "primary", "forged"):
        _need(keys, found[name])
    keys.execute(UNREADABLE, found["elsewhere"])
    platform = _platform(keys, operators=(keys.bill.scene.admin.id,), granted=False)
    # only the released record with the unreadable reading of the scene
    assert _causes(_waiting(keys, platform)) == [("unreadable", "manual")]
    # a private record of another member with a need: still nothing more
    _need(keys, _own(keys, keys.bill.scene.reader.id))
    assert len(_waiting(keys, platform)) == 1


def test_another_organization_is_not_this_one(keys: Keys) -> None:
    """The same rule for an organization the records are not released to answers nothing: no record of this
    organization leaks into another one's count."""
    found = _scene(keys)
    _need(keys, found["named"])
    with keys.hub.pool.connection() as connection:
        other = subscriptions.scope_waiting(connection, UUID("0193002d-0000-7000-8000-0000000000ff"), T0, None)
    assert other == []


def test_without_the_grant_neither_pool_nor_token_files_count(keys: Keys) -> None:
    found = _scene(keys, own=False)
    _need(keys, found["pooled"])
    granted = _platform(keys, operators=(keys.bill.scene.admin.id,), granted=False)
    # the pool needs the grant: the pooled record's need does not count, nor the unreadable token file
    assert _causes(_waiting(keys, granted)) == [("unreadable", "manual")]
    # without a verified platform state the same
    assert _causes(_waiting(keys, None)) == [("unreadable", "manual")]


def test_with_the_grant_the_pool_counts(keys: Keys) -> None:
    found = _scene(keys, own=False)
    _need(keys, found["pooled"], "token_refused", "login_failed")
    platform = _platform(keys, operators=(keys.bill.scene.admin.id,), granted=True)
    assert ("token_refused", "login_failed") in _causes(_waiting(keys, platform))


def test_the_answer_names_no_tenant_data(keys: Keys) -> None:
    """Counts and the hub's fixed words only: no record ID, owner, label, device or organization."""
    found = _scene(keys)
    _need(keys, found["named"])
    platform = _platform(keys, operators=(keys.bill.scene.admin.id,), granted=True)
    text = json.dumps(_body(keys, platform))
    scene = keys.bill.scene
    for leak in (*found.values(), scene.reader.id, scene.admin.id, scene.writer.id, keys.org, keys.device.id, "max-0"):
        assert leak not in text


# --- recovered and unavailable ---


def _context(keys: Keys, org: str | None, now: Any = T0) -> Any:
    """The job's context with the test hub's real configuration (its feature switches included), only the setting of
    the organization replaced."""
    config = dataclasses.replace(keys.hub.config, health_subscription_org=org)
    return SimpleNamespace(config=config, pool=keys.hub.pool, clock=lambda: now)


def test_the_job_stores_the_state_and_a_recovery_clears_it(keys: Keys, states: StateStore) -> None:
    found = _scene(keys, own=False)
    keys.execute("DELETE FROM hub.subscription_quota WHERE credential_id = %s", found["unreadable"])
    _need(keys, found["named"])
    context = _context(keys, keys.org)
    assert health_jobs.refresh_subscription_state(context) is True
    served = states.served(keys.org, T0)
    assert served.state.status == "waiting"
    assert served.keep_seconds == subscriptions.CACHE_SECONDS
    # the device reads it again: its need is cleared; the next run is ok again by itself
    keys.execute("DELETE FROM hub.subscription_need WHERE credential_id = %s", found["named"])
    assert health_jobs.refresh_subscription_state(context) is True
    assert states.served(keys.org, T0).state.body()["status"] == "ok"


def test_an_unknown_organization_stores_nothing(keys: Keys, states: StateStore) -> None:
    """A mistyped setting (a UUID of no organization) never answers a green it cannot prove: nothing is stored, so
    the route answers `503 unavailable`."""
    unknown = "0193002d-0000-7000-8000-0000000000ff"
    assert health_jobs.refresh_subscription_state(_context(keys, unknown)) is False
    assert states._entries == {}
    with keys.hub.pool.connection() as connection:
        assert subscriptions.compute(connection, UUID(unknown), T0, None) is None


def test_a_named_release_of_an_owner_who_left_does_not_count(keys: Keys) -> None:
    """The one rule counts a release by name only while its owner is an active member of the organization."""
    found = _scene(keys, own=False)
    _need(keys, found["named"])
    # while the owner is a member, both of the owner's released records wait
    assert _causes(_waiting(keys, None)) == [("renewal_failed", "human_check"), ("unreadable", "manual")]
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE principal_id = %s AND org_id = %s",
        keys.bill.scene.reader.id,
        keys.org,
    )
    assert _waiting(keys, None) == []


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


def test_a_file_without_a_read_and_an_odd_since_have_no_time() -> None:
    assert subscriptions.file_waiting([{"readable": False, "fetched_at": None}]) == [
        Waiting("unreadable", "manual", None)
    ]
    assert subscriptions.file_waiting([_file("max-01", 10)]) == []
    assert subscriptions._since("not a time") is None
    assert subscriptions._since(None) is None


def test_record_waiting_without_releases_reads_nothing(keys: Keys) -> None:
    with keys.hub.pool.connection() as connection:
        assert subscriptions.record_waiting(connection, [], T0, None) == []
        assert subscriptions._stored_needs(connection, []) == {}
