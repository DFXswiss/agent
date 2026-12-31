"""U-HUB-ops (jobs): the passes that fill the operations page (`agent_hub.ops.jobs`, ADR-4753) and everything that
wakes the collection, so a change the hub learns of reaches an open page at once (KONZEPT E-105): a device that came
or went or has another capacity, an enrolment, an operator's change, a new state of the backup or of the waiting
subscriptions, and the end of a stored measurement. That a release closes or opens a device wakes it as well is tested
with the release (`tests/platform/hub/monitoring/test_release_rollout.py`) and the bus."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub import signals
from agent_hub.config import LokiLogin
from agent_hub.health import backup, subscriptions
from agent_hub.health import jobs as health_jobs
from agent_hub.health.backup import BackupState
from agent_hub.health.subscriptions import SubscriptionState, Waiting
from agent_hub.loki import client
from agent_hub.ops import COLLECT_JOB, collect, jobs, store
from agent_hub.ops import signals as ops_signals
from agent_hub.ops.store import GREEN, GREY, RED
from agent_hub.registry import JOBS, SIGNAL_SUBSCRIBERS, discover
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.device.support import new_device
from tests.platform.hub.loki.support import PASSWORD, URL, USER, LogStore, streams_body
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_device_pause import close
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.ops.support import colours, item, person, read, told, write


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """Every wake of the collection, with its delay, wherever it comes from."""
    found: list[tuple[str, float]] = []

    def record(name: str, after: float = 0.0) -> bool:
        found.append((name, after))
        return True

    for place in ("device.routes", "health.jobs", "ops.jobs", "ops.signals", "platform.routes"):
        monkeypatch.setattr(f"agent_hub.{place}.wake", record)
    return found


NOW = [(COLLECT_JOB, 0.0)]


def context_of(hub: HubHarness, **settings: Any) -> Any:
    """The hub's own context with these settings."""
    found = hub.app.state.hub
    return replace(found, config=replace(found.config, **settings))


def test_the_jobs_and_the_subscriber_are_discovered() -> None:
    found = {job.name: job for job in dict(discover(JOBS))["ops"]}
    assert set(found) == {"ops.collect", "ops.log_access"}
    assert (found["ops.collect"].interval_seconds, found["ops.collect"].wakeable) == (15.0, True)
    assert found["ops.log_access"].interval_seconds == 300.0
    subscribers = {"device.presence": [ops_signals.on_device], "device.capacity": [ops_signals.on_device]}
    assert dict(discover(SIGNAL_SUBSCRIBERS))["ops"] == subscribers
    # a measurement outlives a late pass of its job, and every regular pass renews it
    assert store.FRESH_SECONDS >= 4 * jobs.COLLECT_SECONDS
    assert store.RENEW_SECONDS < jobs.COLLECT_SECONDS
    assert collect.LOG_ACCESS_FRESH_SECONDS >= 2 * collect.LOG_ACCESS_SECONDS + client.TIMEOUT_SECONDS


def test_a_pass_fills_the_page_and_a_device_that_went_is_told(
    watch: Watch, published: MemoryPublisher, woken: list[tuple[str, float]]
) -> None:
    operator = UUID(admin(watch).id)
    published.clear()
    woken.clear()
    context = context_of(watch.hub)
    count = jobs.collect_items(context)
    found = colours(watch.hub)
    assert len(found) == count == read(watch.hub)["summary"]["total"]
    assert found[f"device:{watch.own.id}"] != RED
    assert told(published) == [operator]
    watch.hub.clock.advance(15)
    watch.desk.execute("UPDATE hub.device_presence SET last_heartbeat_at = %s", watch.now())
    jobs.collect_items(context)
    assert told(published) == [operator]  # measured again: the new ends reach an open page by the event
    jobs.collect_items(context)
    assert told(published) == []  # woken again at once: nothing to say
    watch.desk.offline(watch.own)
    jobs.collect_items(context)
    assert colours(watch.hub)[f"device:{watch.own.id}"] == RED
    assert told(published) == [operator]
    assert woken == []  # no row ends before the next pass


def test_the_next_pass_comes_at_the_end_of_a_measurement(
    hub: HubHarness, published: MemoryPublisher, woken: list[tuple[str, float]]
) -> None:
    """A row of a writer that stopped turns grey in time, not up to one interval later."""
    write(hub, [item("a", GREEN, hub.clock(), seconds=5)])
    context = context_of(hub)
    jobs.collect_items(context)
    ((name, after),) = woken
    assert name == COLLECT_JOB
    assert after == pytest.approx(5 + jobs.EXPIRY_MARGIN_SECONDS)
    operator = person(hub)
    told(published)
    hub.clock.advance(after)
    jobs.collect_items(context)
    assert colours(hub)["a"] == GREY
    assert told(published) == [operator]
    assert len(woken) == 1


def test_a_pass_without_a_coloured_item_wakes_nothing(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, woken: list[tuple[str, float]]
) -> None:
    """A grey row has no end, so no pass is due before the interval."""
    monkeypatch.setattr(collect, "items", lambda *_args: [collect.not_measured("backup")])
    assert jobs.collect_items(context_of(hub)) == 1
    assert colours(hub) == {"backup": GREY}
    assert woken == []


def test_the_log_access_is_stored_by_its_own_job(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, published: MemoryPublisher
) -> None:
    operator = person(hub)
    logs = LogStore(body=streams_body([], "matrix"))
    monkeypatch.setattr(client, "transport", logs.transport())
    assert jobs.check_log_access(context_of(hub, loki=None)) == "not_measured"
    assert colours(hub) == {"log_access": GREY}
    configured = context_of(hub, loki=LokiLogin(URL, USER, PASSWORD))
    assert jobs.check_log_access(configured) == "ok"
    assert colours(hub) == {"log_access": GREEN}
    assert told(published) == [operator, operator]
    logs.status = 503
    failed_at = hub.clock.advance(300)
    assert jobs.check_log_access(configured) == "failed"
    jobs.collect_items(configured)  # the other job leaves this item alone
    assert colours(hub)["log_access"] == RED
    hub.clock.advance(300)
    assert jobs.check_log_access(configured) == "failed"
    logs.status = 200
    assert jobs.check_log_access(configured) == "ok"
    # the row holds the newest state alone; when it changed stays in the audit, a repeated state adds nothing
    with hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT at, actor_kind, detail FROM hub.audit WHERE action = 'ops.log_access' ORDER BY seq"
        ).fetchall()
    states = [None, "not_measured", "ok", "failed", "ok"]
    changes = zip(states[1:], states[:-1], strict=True)
    assert [row[1:] for row in rows] == [("hub", {"state": new, "from_state": old}) for new, old in changes]
    assert rows[2][0] == failed_at


# --- what wakes the collection ---------------------------------------------------------------------------------------


def test_a_device_that_came_or_went_or_has_another_capacity_wakes_it(
    hub: HubHarness, woken: list[tuple[str, float]]
) -> None:
    signals.configure({name: list(found) for name, found in ops_signals.SUBSCRIBERS.items()})
    signals.emit("device.presence", device_id=UUID(int=1), online=0)
    signals.emit("device.capacity", device_id=UUID(int=1))
    assert woken == NOW + NOW


def test_an_enrolment_and_an_operators_change_wake_it(watch: Watch, woken: list[tuple[str, float]]) -> None:
    device = new_device()
    invite = watch.fleet.platform_invite()
    operator = admin(watch)
    woken.clear()
    assert watch.fleet.enroll_platform(device, invite).status_code == 200
    assert woken == NOW
    woken.clear()
    watch.fleet.certify(device, invite)
    assert woken == NOW
    woken.clear()
    assert close(operator, watch.own.id)["changed"]
    assert woken == NOW
    woken.clear()
    assert not close(operator, watch.own.id)["changed"]
    assert woken == []


def test_a_new_state_of_the_backup_wakes_it(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, woken: list[tuple[str, float]]
) -> None:
    monkeypatch.setattr(backup, "STATES", backup.StateStore())
    context = context_of(hub, backup_status_dir=tmp_path)
    last = hub.clock() - timedelta(hours=1)
    for status, success, wakes in (
        ("ok", last, NOW),
        ("ok", last, []),
        ("ok", hub.clock(), NOW),  # a newer good backup
        ("failed", hub.clock(), NOW),
    ):
        woken.clear()
        state = BackupState(status, (), success, None, None)
        monkeypatch.setattr(backup, "compute", lambda _directory, clock, found=state: (clock(), found))
        assert health_jobs.refresh_backup_state(context) is True
        assert woken == wakes


def test_a_new_number_of_waiting_subscriptions_wakes_it(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, woken: list[tuple[str, float]]
) -> None:
    monkeypatch.setattr(subscriptions, "STATES", subscriptions.StateStore())
    context = context_of(watch.hub, health_subscription_org=watch.mine.id)
    one = Waiting("unreadable", "manual", None)
    for waiting, wakes in (((), NOW), ((), []), ((one,), NOW), ((one, one), NOW), ((one, one), []), ((), NOW)):
        woken.clear()
        state = SubscriptionState("waiting" if waiting else "ok", watch.now(), waiting)
        monkeypatch.setattr(subscriptions, "compute", lambda *_args, found=state, **_options: found)
        assert health_jobs.refresh_subscription_state(context) is True
        assert woken == wakes
