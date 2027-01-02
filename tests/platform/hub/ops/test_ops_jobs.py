"""U-HUB-ops (jobs): the passes that fill the operations page (`agent_hub.ops.jobs`, ADR-4753) and everything that
wakes the collection, so a change the hub learns of reaches an open page at once (KONZEPT E-105): a device that came
or went, has another capacity or changed whether it is reachable, an enrolment, an operator's change, a new state of
the backup or of the waiting subscriptions, whose count is woken itself, and the end of a stored measurement; and the
items of the registered operations sources and of the firing alerts with what wakes their own jobs. A pass that waited
and a process with an older figure store nothing old, and a change no event told is logged as a defect. That a release
closes or opens a device wakes the collection as well is tested with the release
(`tests/platform/hub/monitoring/test_release_rollout.py`) and the bus."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple
from uuid import UUID

import httpx
import pytest

from agent_hub import signals
from agent_hub.alerts import inputs, rules
from agent_hub.alerts import jobs as alert_jobs
from agent_hub.alerts.evaluate import STALE_SECONDS
from agent_hub.alerts.inputs import labels_key
from agent_hub.config import LokiLogin
from agent_hub.crypto.encoding import format_time
from agent_hub.health import backup, subscriptions
from agent_hub.health import jobs as health_jobs
from agent_hub.health import signals as health_signals
from agent_hub.health.backup import BackupState
from agent_hub.health.subscriptions import SubscriptionState, Waiting
from agent_hub.jobs import wake
from agent_hub.jobs import wakes as wakes_of
from agent_hub.loki import client
from agent_hub.models import candidate_rows, pending
from agent_hub.ops import ALERTS_JOB, COLLECT_JOB, SOURCES_JOB, SPACING_SECONDS, collect, jobs, sources, store
from agent_hub.ops import alerts as alert_lines
from agent_hub.ops import signals as ops_signals
from agent_hub.ops.alerts import COLOURS
from agent_hub.ops.store import GREEN, GREY, RED, YELLOW
from agent_hub.ops.watch import LOST
from agent_hub.opssources import jobs as registered_jobs
from agent_hub.opssources import store as registered
from agent_hub.outbox.handlers_metrics import REACHABLE
from agent_hub.registry import JOBS, SIGNAL_SUBSCRIBERS, discover
from agent_hub.storage import textfile
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.usage.outbox import REPORTED
from tests.platform.hub.alerts.test_alerts import FAILING, USED, VOLUME, connections, evaluate, figures
from tests.platform.hub.alerts.test_alerts import context as alert_context
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.core.test_health_backup import gauges, status_text
from tests.platform.hub.device.support import new_device
from tests.platform.hub.loki.support import PASSWORD, URL, USER, LogStore, streams_body
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_device_pause import close
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.ops.support import colours, item, person, read, told, write, writers_held
from tests.platform.hub.opssources.test_ops_sources import PATH as SOURCES_PATH
from tests.platform.hub.opssources.test_ops_sources import (
    Network,
    add,
    backup_body,
    healthy,
    host,
    live,
    log_access,
    send,
)
from tests.platform.hub.opssources.test_ops_sources import job as probe_pass
from tests.platform.hub.orgs.support import Actor


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """Every wake of the collection and of the count of the waiting subscriptions, with its delay."""
    found: list[tuple[str, float]] = []

    def record(name: str, after: float = 0.0) -> bool:
        found.append((name, after))
        return True

    places = ("device.routes", "health.jobs", "health.signals", "ops.jobs", "ops.signals", "platform.routes")
    for place in (*places, "opssources.store", "alerts.jobs"):
        monkeypatch.setattr(f"agent_hub.{place}.wake", record)
    return found


NOW = [(COLLECT_JOB, 0.0)]
SOURCES = [(SOURCES_JOB, 0.0)]
ROUTE = "/v1/platform/operations"


def context_of(hub: HubHarness, **settings: Any) -> Any:
    """The hub's own context with these settings."""
    found = hub.app.state.hub
    return replace(found, config=replace(found.config, **settings))


def test_the_jobs_and_the_subscriber_are_discovered() -> None:
    found = {job.name: job for job in dict(discover(JOBS))["ops"]}
    assert set(found) == {"ops.collect", "ops.sources", "ops.alerts", "ops.log_access"}
    for name in ("ops.sources", "ops.alerts"):
        assert (found[name].interval_seconds, found[name].wakeable) == (60.0, True)
        assert found[name].spacing_seconds == SPACING_SECONDS
    assert (found["ops.collect"].interval_seconds, found["ops.collect"].wakeable) == (15.0, True)
    assert found["ops.log_access"].interval_seconds == 300.0
    assert dict(discover(SIGNAL_SUBSCRIBERS))["ops"] == {
        "device.presence": [ops_signals.on_connection],
        "device.renewed": [ops_signals.on_connection],
        "device.capacity": [ops_signals.on_device],
        REACHABLE: [ops_signals.on_device],
    }
    # many wakes are few passes, and a change that takes the count and the collection still stays under a second
    assert found["ops.collect"].spacing_seconds == SPACING_SECONDS
    assert 2 * SPACING_SECONDS < 1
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


# --- what waited stores nothing old -----------------------------------------------------------------------------------


def test_a_pass_that_waited_stores_what_is_true_when_its_turn_comes(watch: Watch) -> None:
    """The pass begins while the device is online, waits for another writer, and the device goes meanwhile: the page
    says offline, never green from what the pass would have read before."""
    context, key = context_of(watch.hub), f"device:{watch.own.id}"
    jobs.collect_items(context)
    assert colours(watch.hub)[key] != RED
    with ThreadPoolExecutor(max_workers=1) as worker:
        with writers_held(watch.hub) as until:
            waited = worker.submit(jobs.collect_items, context)
            until(1)
            watch.desk.offline(watch.own)
        waited.result(timeout=20)
    assert colours(watch.hub)[key] == RED


def test_two_delayed_passes_of_the_alerts_bring_no_old_state_back(
    watch: Watch, published: MemoryPublisher, caplog: pytest.LogCaptureFixture
) -> None:
    """Two hub processes begin a pass while an alert fires and wait for another writer; the alert recovers meanwhile and
    its wake is spent on them. Whichever stores last, the page says that nothing fires, and the second has nothing to
    store."""
    context, operator = context_of(watch.hub), UUID(admin(watch).id)
    judged(watch)
    state(watch, VOLUME, {}, "firing", 0)
    jobs.store_alerts(context)
    assert alerts(watch) == [("alert", VOLUME, "firing", RED)]
    told(published)
    with ThreadPoolExecutor(max_workers=2) as workers:
        with writers_held(watch.hub) as until:
            passes = [workers.submit(jobs.store_alerts, context) for _ in range(2)]
            until(2)
            watch.desk.execute(JUDGED_SQL, VOLUME)
        assert [found.result(timeout=20) for found in passes] == [1, 1]
    assert alerts(watch) == [("alerts", None, "ok", GREEN)]
    assert told(published) == [operator]


def test_a_process_with_an_old_figure_never_replaces_the_newer_one_of_another(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Each hub process reads the status file of the backup by itself. The one that read it before it failed collects
    last: the page stays red. Once the newer figure has ended there is only the older one, which ended before it."""
    context = context_of(hub, backup_status_dir=tmp_path)
    last = hub.clock() - timedelta(hours=1)
    older, newer = backup.StateStore(), backup.StateStore()
    older.put(tmp_path, (hub.clock(), BackupState("ok", (), last, None, None)))
    newer.put(tmp_path, (hub.clock.advance(5), BackupState("failed", (), last, None, None)))

    def collected(states: backup.StateStore) -> str:
        monkeypatch.setattr(backup, "STATES", states)
        jobs.collect_items(context)
        return colours(hub)["backup"]

    assert [collected(states) for states in (older, newer, older, older)] == [GREEN, RED, RED, RED]
    hub.clock.advance(backup.CACHE_SECONDS)
    assert collected(older) == GREY


@pytest.mark.parametrize("paused", ["open", "clock", "read"], ids=["before-the-open", "before-the-time", "after-both"])
def test_of_two_reads_of_the_backup_the_one_that_opened_the_file_later_counts(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paused: str
) -> None:
    """Two processes read the status file while a failed run replaces it, and one of them is held up. Held up before it
    opens the file it sees the failure, which the other one's earlier read does not hide; held up before it takes the
    time it reads the new file; held up afterwards it still has the good state, which never turns the page green."""
    context = context_of(hub, backup_status_dir=tmp_path)
    at = int(hub.clock().timestamp()) - 3600
    slow, quick = backup.StateStore(), backup.StateStore()

    def publish(success: int) -> None:
        part = tmp_path / "part"
        values = gauges(run_success=success, run_at=at, success_at=at, dump_at=at)
        part.write_text(status_text(values), encoding="utf-8")
        part.replace(tmp_path / backup.STATUS_FILE)

    def quick_read() -> None:
        hub.clock.advance(1)
        quick.put(tmp_path, backup.compute(tmp_path, hub.clock))
        hub.clock.advance(1)

    def meanwhile() -> None:
        monkeypatch.setattr(backup, "os", os)
        if paused == "open":
            quick_read()
            publish(0)
        else:
            publish(0)
            quick_read()

    def pause(*args: Any) -> Any:
        meanwhile()
        return getattr(os, paused)(*args)

    asked = count()

    def clock() -> datetime:
        if next(asked) == 1 and paused == "clock":  # the second time is the one right after the open
            meanwhile()
        return hub.clock()

    publish(1)
    monkeypatch.setattr(backup, "os", SimpleNamespace(**{**vars(os), paused: pause}))
    slow.put(tmp_path, backup.compute(tmp_path, clock))
    read_by = [states.served(tmp_path, hub.clock()).state.status for states in (quick, slow)]
    assert read_by == {"open": ["ok", "failed"], "clock": ["failed", "failed"], "read": ["failed", "ok"]}[paused]
    for states in (quick, slow):
        monkeypatch.setattr(backup, "STATES", states)
        jobs.collect_items(context)
    assert colours(hub)["backup"] == RED


@pytest.mark.parametrize("seconds", [20, 61])
def test_a_slow_read_of_the_backup_holds_as_long_as_the_health_route_serves_it(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, seconds: int
) -> None:
    """The read is as old as its beginning, but it counts from its end, on both: also one that took longer than the
    time it holds."""
    states = backup.StateStore()
    monkeypatch.setattr(backup, "STATES", states)
    began, ended = hub.clock(), hub.clock.advance(seconds)
    last = began - timedelta(hours=1)
    states.put(tmp_path, (ended, BackupState("ok", (), last, None, None, read_from=began)))
    jobs.collect_items(context_of(hub, backup_status_dir=tmp_path))
    (line,) = [found for found in read(hub)["items"] if found["kind"] == "backup"]
    end = ended + timedelta(seconds=backup.CACHE_SECONDS)
    assert (line["measured_at"], line["stale_at"]) == (format_time(began), format_time(end))
    for after, status, colour in ((0, "ok", GREEN), (backup.CACHE_SECONDS - 1, "ok", GREEN), (1, "unknown", GREY)):
        now = hub.clock.advance(after)
        assert (states.served(tmp_path, now).state.status, colours(hub)["backup"]) == (status, colour), after


def test_a_slow_query_of_the_log_store_stores_and_audits_nothing_old(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two processes ask the log store; the answer of the one that began first arrives last."""
    context = context_of(hub, loki=LokiLogin(URL, USER, PASSWORD))
    began = hub.clock()
    found = {name: collect.log_access_item(None, began) for name in ("slow", "fast")}
    for name, state_, colour, at in (("slow", "ok", GREEN, began), ("fast", "failed", RED, hub.clock.advance(5))):
        end = at + timedelta(seconds=collect.LOG_ACCESS_FRESH_SECONDS)
        found[name] = replace(found[name], state=state_, colour=colour, measured_at=at, stale_at=end, outside=True)
    for name, shown in (("fast", "failed"), ("slow", "ok")):
        monkeypatch.setattr(collect, "log_access_item", lambda *_args, answer=found[name]: answer)
        assert jobs.check_log_access(context) == shown
        assert colours(hub) == {"log_access": RED}
    with hub.pool.connection() as connection:
        rows = connection.execute("SELECT detail FROM hub.audit WHERE action = 'ops.log_access'").fetchall()
    assert rows == [({"state": "failed", "from_state": None},)]


# --- what only the timed pass found -----------------------------------------------------------------------------------


def lost(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The items whose change no event told, as logged since the last call."""
    found = [str(record.args[1]) for record in caplog.records if record.msg == LOST and isinstance(record.args, tuple)]
    caplog.clear()
    return found


def test_a_change_no_event_told_is_logged_as_a_defect(watch: Watch, caplog: pytest.LogCaptureFixture) -> None:
    """The safety net finds it and the page is right, but the lost event does not stay silent; one that came is none."""
    context, key = context_of(watch.hub), f"device:{watch.own.id}"
    jobs.collect_items(context)
    jobs.collect_items(context)
    jobs.collect_items(context)
    assert lost(caplog) == []  # nothing changed
    watch.desk.offline(watch.own)
    jobs.collect_items(context)
    assert colours(watch.hub)[key] == RED
    assert lost(caplog) == []  # its event could still be on the way
    jobs.collect_items(context)
    assert lost(caplog) == [key]
    jobs.collect_items(context)
    assert lost(caplog) == []  # once
    watch.desk.execute("UPDATE hub.device SET name_hint = 'device-new' WHERE id = %s", watch.own.id)
    wake(COLLECT_JOB)
    jobs.collect_items(context)
    jobs.collect_items(context)
    assert lost(caplog) == []
    watch.desk.execute("UPDATE hub.device SET name_hint = 'device-newer' WHERE id = %s", watch.own.id)
    jobs.collect_items(context)
    wake(COLLECT_JOB)  # the event of the change the pass was quicker than
    jobs.collect_items(context)
    jobs.collect_items(context)
    assert lost(caplog) == []


def test_a_state_that_comes_back_after_nothing_was_known_is_no_silent_one(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A good backup ends, a pass shows that nothing is known, and the same good state is read again without its event:
    the timed pass turns the page green and logs the lost one."""
    states, last = backup.StateStore(), hub.clock() - timedelta(hours=1)
    monkeypatch.setattr(backup, "STATES", states)
    context = context_of(hub, backup_status_dir=tmp_path)
    for seconds, good, colour in ((0, True, GREEN), (0, False, GREEN), (backup.CACHE_SECONDS, False, GREY)):
        hub.clock.advance(seconds)
        if good:
            states.put(tmp_path, (hub.clock(), BackupState("ok", (), last, None, None)))
        jobs.collect_items(context)
        assert colours(hub)["backup"] == colour
    assert lost(caplog) == []
    states.put(tmp_path, (hub.clock.advance(1), BackupState("ok", (), last, None, None)))
    jobs.collect_items(context)
    assert colours(hub)["backup"] == GREEN
    jobs.collect_items(context)
    assert lost(caplog) == ["backup"]


def test_a_backup_read_so_slowly_that_the_one_before_ended_comes_back_at_once(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A pass shows meanwhile that nothing is known. The read finds the state of before, wakes the collection, and the
    page is green again without a lost event in the log."""
    monkeypatch.setattr(backup, "STATES", backup.StateStore())
    context, good = context_of(hub, backup_status_dir=tmp_path), BackupState("ok", (), hub.clock(), None, None)
    wakes: list[int] = []

    def collected() -> str:
        jobs.collect_items(context)
        wakes.append(wakes_of(COLLECT_JOB))
        return colours(hub)["backup"]

    def slow(_directory: Path, clock: Callable[[], datetime]) -> tuple[datetime, BackupState]:
        began = clock()
        hub.clock.advance(backup.CACHE_SECONDS)
        assert collected() == GREY
        return clock(), replace(good, read_from=began)

    backup.STATES.put(tmp_path, (hub.clock(), good))
    assert collected() == GREEN
    hub.clock.advance(1)
    monkeypatch.setattr(backup, "compute", slow)
    assert health_jobs.refresh_backup_state(context) is True
    assert wakes_of(COLLECT_JOB) == wakes[-1] + 1
    assert [collected(), collected()] == [GREEN, GREEN]
    assert lost(caplog) == []


@pytest.mark.parametrize("ahead", [-0.5, 0.5])
def test_a_database_clock_half_a_second_off_hides_and_loses_nothing(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, ahead: float
) -> None:
    """The hub's clock dates what the process holds of the backup and the subscriptions, and the same clock says how old
    it is: a failed backup and another number of waiting subscriptions show in the pass their events woke."""
    monkeypatch.setattr(store, "clock", lambda _connection: watch.now() + timedelta(seconds=ahead))
    monkeypatch.setattr(backup, "STATES", backup.StateStore())
    monkeypatch.setattr(subscriptions, "STATES", subscriptions.StateStore())
    context = context_of(watch.hub, backup_status_dir=tmp_path, health_subscription_org=watch.mine.id)
    last, one = watch.now() - timedelta(hours=1), Waiting("unreadable", "manual", None)
    for status, waiting, expected in (("ok", (), (GREEN, GREEN)), ("failed", (one,), (RED, YELLOW))):
        watch.hub.clock.advance(1)
        read_now = BackupState(status, (), last, None, None)
        counted = SubscriptionState("waiting" if waiting else "ok", watch.now(), waiting)
        monkeypatch.setattr(backup, "compute", lambda _directory, clock, found=read_now: (clock(), found))
        monkeypatch.setattr(subscriptions, "compute", lambda *_args, found=counted, **_options: found)
        health_jobs.refresh_backup_state(context)
        health_jobs.refresh_subscription_state(context)
        jobs.collect_items(context)
        shown = colours(watch.hub)
        assert (shown["backup"], shown["subscriptions"]) == expected
    for _ in range(2):
        watch.hub.clock.advance(1)
        jobs.collect_items(context)
    assert lost(caplog) == []


@pytest.mark.parametrize("ahead", [-0.5, 0.5])
def test_a_database_clock_half_a_second_off_ends_nothing_too_early(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, ahead: float
) -> None:
    """The hub's clock dates the heartbeats and the results of the sources, so it says when they are too old: a device
    last heard 29.7 s ago is online, and a result counts until its end and no longer."""
    monkeypatch.setattr(store, "clock", lambda _connection: watch.now() + timedelta(seconds=ahead))
    context, key = context_of(watch.hub), f"device:{watch.own.id}"
    assert context.config.device_online_seconds == 30
    watch.desk.execute("UPDATE hub.device_presence SET last_heartbeat_at = %s", watch.now())
    jobs.collect_items(context)
    online = colours(watch.hub)[key]
    assert online != RED
    watch.hub.clock.advance(29.7)
    for _ in range(2):
        jobs.collect_items(context)
        assert colours(watch.hub)[key] == online
    tests = add(admin(watch), "live-a", "live_tests")
    assert send(watch, tests["token"], live(watch)).status_code == 200
    for seconds, state_ in ((0, "passed"), (26 * 3600 - 0.3, "passed"), (0.6, "outdated"), (1, "outdated")):
        watch.hub.clock.advance(seconds)
        jobs.store_sources(context)
        assert [line["state"] for line in read(watch.hub)["items"] if line["kind"] == "live_tests"] == [state_]
    assert lost(caplog) == []


def test_time_and_samples_are_no_lost_event(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Renewed measurements, rows that ended and came back, a sampled volume, the end of a result and of an evaluation,
    and the pass a job asked for itself: none has an event."""
    used = [100]
    monkeypatch.setattr(textfile, "volume", lambda directory: textfile.Volume(size=1000, free=1000 - used[0]))
    context = context_of(watch.hub, data_volume_dir=tmp_path)
    tests = add(admin(watch), "live-a", "live_tests")
    assert send(watch, tests["token"], live(watch)).status_code == 200
    judged(watch)
    every = (jobs.collect_items, jobs.store_sources, jobs.store_alerts)
    for seconds, percent in ((0, 100), (0, 100), (15, 950), (90, 950), (15, 400), (30 * 3600, 400), (1, 400), (1, 400)):
        watch.hub.clock.advance(seconds)
        watch.desk.execute("UPDATE hub.device_presence SET last_heartbeat_at = %s", watch.now())
        used[0] = percent
        for run in every:
            run(context)
    assert [line["state"] for line in read(watch.hub)["items"] if line["kind"] in ("live_tests", "alerts")] == [
        "unknown",
        "outdated",
    ]
    assert lost(caplog) == []


class Line(NamedTuple):
    """One line of the page: how what it reads becomes good or bad without an event, and the pass that stores it."""

    says: Callable[[bool], object]
    job: str
    run: Callable[[Any], object]
    seconds: float
    """How long what was said holds."""
    states: list[dict[str, str]]
    """What the page shows when it is good, when it is bad and when that has ended: the keys of its lines with their
    states."""
    unknown: Callable[[], object] | None = None
    """How it says that nothing is known; None where that comes with the end of what was said."""


def environment(watch: Watch, network: Network) -> Line:
    """The line of an environment the hub probes; its state is that of its backup."""
    source = add(admin(watch))

    def answered(status: int, word: str) -> None:
        said = backup_body(word)
        body = {"error": "backup_unhealthy", "detail": said} if status == 503 else said

        def answer(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/backup"):
                return httpx.Response(status, json=body)
            return healthy(request)

        network(answer)
        assert probe_pass(watch)
        for body in (host(watch), log_access(watch)):
            assert send(watch, source["token"], body).status_code == 200

    states = [{f"hub_env:{source['id']}": word} for word in ("ok", "failed", "outdated")]
    return Line(
        lambda good: answered(200, "ok") if good else answered(503, "failed"),
        SOURCES_JOB,
        jobs.store_sources,
        180,
        states,
        unknown=lambda: answered(502, "ok"),
    )


def line_of(writer: str, watch: Watch, monkeypatch: pytest.MonkeyPatch, network: Network) -> Line:
    """The line of `writer`, the one place that knows how its state comes about."""
    last = watch.now() - timedelta(hours=1)
    if writer == "device":

        def device(good: bool) -> None:
            if not good:
                watch.desk.offline(watch.own)

        states = [{f"device:{watch.own.id}": word} for word in ("restricted", "offline", "unknown")]
        return Line(device, COLLECT_JOB, jobs.collect_items, store.FRESH_SECONDS, states)
    if writer == "backup":
        monkeypatch.setattr(backup, "STATES", backup.StateStore())

        def backed_up(good: bool) -> None:
            read_now = BackupState("ok" if good else "failed", (), last, None, None)
            backup.STATES.put(Path("backup"), (watch.now(), read_now))

        states = [{"backup": word} for word in ("ok", "failed", "unknown")]
        return Line(backed_up, COLLECT_JOB, jobs.collect_items, backup.CACHE_SECONDS, states)
    if writer == "subscriptions":
        monkeypatch.setattr(subscriptions, "STATES", subscriptions.StateStore())

        def counted(good: bool) -> None:
            waiting = () if good else (Waiting("unreadable", "manual", None),)
            found = SubscriptionState("ok" if good else "waiting", watch.now(), waiting)
            subscriptions.STATES.put(watch.mine.id, found)

        states = [{"subscriptions": word} for word in ("ok", "waiting", "unknown")]
        return Line(counted, COLLECT_JOB, jobs.collect_items, subscriptions.CACHE_SECONDS, states)
    monkeypatch.setattr("agent_hub.opssources.store.wake", lambda _name: False)
    if writer == "probed sources":
        return environment(watch, network)
    if writer == "live tests":
        source = add(admin(watch), "live-a", "live_tests")

        def reported(good: bool) -> None:
            assert send(watch, source["token"], live(watch, 0 if good else 1)).status_code == 200

        states = [{f"live_tests:{source['id']}": word} for word in ("passed", "failed", "outdated")]
        return Line(reported, SOURCES_JOB, jobs.store_sources, 26 * 3600, states)

    def evaluated(good: bool) -> None:
        judged(watch)
        if not good:
            state(watch, VOLUME, {}, "firing", 0)

    digest = sha256(labels_key(()).encode()).hexdigest()[:16]
    states = [{"alerts": "ok"}, {f"alert:{VOLUME}:{digest}": "firing"}, {"alerts": "unknown"}]
    return Line(evaluated, ALERTS_JOB, jobs.store_alerts, STALE_SECONDS, states)


WRITERS: dict[str, tuple[str, ...]] = {
    "device": ("device",),
    "backup": ("backup",),
    "subscriptions": ("subscriptions",),
    "probed sources": ("hub_env",),
    "live tests": ("live_tests",),
    "alerts": ("alert", "alerts"),
}
"""The writers of the page with an event, each with the kinds of its lines; the two kinds of a source apart."""
FOUND = {
    "another-state": ("good pass bad pass pass", "bad", True),
    "another-state-and-an-event": ("good pass bad pass event pass", "bad", False),
    "known-again-after-unknown": ("good pass unknown event pass good pass pass", "good", True),
    "as-it-was-after-its-end": ("good pass end good pass pass", "good", False),
    "measured-again": ("good pass later good pass pass", "good", False),
    "time-alone": ("good pass end pass pass", "ended", False),
}
"""The rows of 08-monitoring.md section 8.5 that are about every writer: what happens, what the page shows then, and
whether the change is logged."""
NEVER = {
    ("known-again-after-unknown", "device"): "a device nobody hears is offline, never unknown",
    ("time-alone", "device"): "a device nobody hears is offline, never unknown",
    ("known-again-after-unknown", "live tests"): "a run passed, failed or is outdated; none of its reports is unknown",
}
"""The cells that cannot be, and why; the rows about one writer alone have their own tests below."""
CELLS = [(found, writer) for found in FOUND for writer in WRITERS if (found, writer) not in NEVER]


def test_every_cell_of_the_table_is_tested_or_cannot_be() -> None:
    assert NEVER.keys() <= {(found, writer) for found in FOUND for writer in WRITERS}
    owned = collect.KINDS | sources.KINDS | alert_lines.KINDS
    without_an_event = {"hub", "database", "volume"}
    assert owned - without_an_event == {kind for kinds in WRITERS.values() for kind in kinds}


@pytest.mark.parametrize("cell", CELLS, ids="-".join)
def test_what_a_timed_pass_finds_is_logged_by_the_table(
    watch: Watch,
    network: Network,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    cell: tuple[str, str],
) -> None:
    found, writer = cell
    line = line_of(writer, watch, monkeypatch, network)
    good, bad, ended = line.states
    settings: dict[str, dict[str, Any]] = {
        "backup": {"backup_status_dir": Path("backup")},
        "subscriptions": {"health_subscription_org": watch.mine.id},
    }
    context = context_of(watch.hub, **settings.get(writer, {}))

    def a_pass() -> None:
        watch.desk.execute("UPDATE hub.device_presence SET last_heartbeat_at = %s", watch.now())
        line.run(context)

    def end() -> None:
        watch.hub.clock.advance(line.seconds)

    steps: dict[str, Callable[[], object]] = {
        "good": lambda: line.says(True),
        "bad": lambda: line.says(False),
        "end": end,
        "unknown": line.unknown or end,
        "later": lambda: watch.hub.clock.advance(15),
        "event": lambda: wake(line.job),
        "pass": a_pass,
    }
    story, shown, is_logged = FOUND[found]
    for step in story.split():
        assert lost(caplog) == []
        steps[step]()
    states = {"good": good, "bad": bad, "ended": ended}
    others = {f"device:{row[0]}" for row in watch.desk.rows("SELECT id FROM hub.device")} - good.keys()
    listed = [row for row in read(watch.hub)["items"] if row["kind"] in WRITERS[writer] and row["key"] not in others]
    lines_now = {row["key"]: row["state"] for row in listed}
    assert lines_now == states[shown]
    before = ended if "unknown" in story else good
    changed = {key for key in before | good | states[shown] if before.get(key) != states[shown].get(key)}
    assert sorted(lost(caplog)) == (sorted(changed) if is_logged else [])


def test_a_device_offline_by_the_clock_alone_is_logged(watch: Watch, caplog: pytest.LogCaptureFixture) -> None:
    """Its connection has not ended, so nothing was announced: the table names it, though no event was lost."""
    context, key = context_of(watch.hub), f"device:{watch.own.id}"
    heard = "UPDATE hub.device_presence SET last_heartbeat_at = %s"
    watch.desk.execute(heard, watch.now())
    jobs.collect_items(context)
    watch.hub.clock.advance(context.config.device_online_seconds + 1)
    watch.desk.execute(f"{heard} WHERE device_id <> %s", watch.now(), watch.own.id)
    jobs.collect_items(context)
    assert lost(caplog) == []
    assert colours(watch.hub)[key] == RED
    watch.desk.execute(heard, watch.now())
    jobs.collect_items(context)
    assert lost(caplog) == [key]
    assert colours(watch.hub)[key] == YELLOW
    jobs.collect_items(context)
    assert lost(caplog) == [key]


def test_a_result_that_does_not_decide_the_line_of_its_source_is_judged_too(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The full host decides the line before and after: the lost event of the log access shows in the log alone. When
    the host has ended the log access decides, and no result says anything new."""
    monkeypatch.setattr("agent_hub.opssources.store.wake", lambda _name: False)
    context, env = context_of(watch.hub), add(admin(watch))
    key = f"hub_env:{env['id']}"

    def line() -> tuple[str, str]:
        jobs.store_sources(context)
        (found,) = read(watch.hub)["items"]
        return found["state"], found["value"]["result"]

    for body in (host(watch, disk_used_bytes=100), log_access(watch)):
        assert send(watch, env["token"], body).status_code == 200
    before = line()
    assert before[1] == "host"
    watch.hub.clock.advance(1)
    assert send(watch, env["token"], log_access(watch, ok=False)).status_code == 200
    assert line() == before
    assert lost(caplog) == []
    assert line() == before
    assert lost(caplog) == [key]
    watch.hub.clock.advance(180)
    for _ in range(3):
        assert line() == ("failed", "log_access")
    assert lost(caplog) == []


def test_an_unknown_a_probe_reports_without_an_event_is_logged(
    watch: Watch, network: Network, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Time brings `unknown` to every other line; of a source it is a result, and its lost event is a defect."""
    line = line_of("probed sources", watch, monkeypatch, network)
    context, (key,) = context_of(watch.hub), line.states[0]
    assert line.unknown is not None
    steps: list[tuple[Callable[[], object], str, list[str]]] = [
        (lambda: line.says(True), "ok", []),
        (line.unknown, "unknown", []),  # its event could still be on the way
        (lambda: None, "unknown", [key]),
        (lambda: None, "unknown", []),
    ]
    for says, shown, logged in steps:
        says()
        jobs.store_sources(context)
        assert {found["key"]: found["state"] for found in read(watch.hub)["items"]} == {key: shown}
        assert lost(caplog) == logged


def test_the_same_result_of_a_source_after_its_end_is_no_other_one(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A pass stored the end in between. What was last reported is remembered, so another result is still seen."""
    monkeypatch.setattr("agent_hub.opssources.store.wake", lambda _name: False)
    context, tests = context_of(watch.hub), add(admin(watch), "live-a", "live_tests")
    key = f"live_tests:{tests['id']}"
    for exit_code, word, logged in ((0, "passed", []), (0, "passed", []), (1, "failed", [key]), (1, "failed", [])):
        assert send(watch, tests["token"], live(watch, exit_code)).status_code == 200
        for seconds, shown in ((0, word), (1, word), (26 * 3600, "outdated"), (1, "outdated")):
            watch.hub.clock.advance(seconds)
            jobs.store_sources(context)
            assert [line["state"] for line in read(watch.hub)["items"]] == [shown]
        assert lost(caplog) == logged


def test_a_source_that_came_or_left_or_has_another_name_without_an_event_is_logged(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("agent_hub.opssources.store.wake", lambda _name: False)
    context, operator = context_of(watch.hub), admin(watch)
    jobs.store_sources(context)
    tests = add(operator, "live-a", "live_tests")
    key = f"live_tests:{tests['id']}"
    jobs.store_sources(context)
    jobs.store_sources(context)
    assert lost(caplog) == [key]
    watch.desk.execute("UPDATE hub.ops_source SET name = 'live-b' WHERE id = %s", tests["id"])
    jobs.store_sources(context)
    jobs.store_sources(context)
    assert lost(caplog) == [key]
    assert operator.browser.post(f"{SOURCES_PATH}/{tests['id']}/retire", json={}).status_code == 200
    jobs.store_sources(context)
    jobs.store_sources(context)
    assert lost(caplog) == [key]
    jobs.store_sources(context)
    assert lost(caplog) == []


def test_every_result_of_a_source_wakes_the_job_also_without_a_reader(
    watch: Watch, woken: list[tuple[str, float]]
) -> None:
    """Without the wake the timed pass would find the new state and call it a lost event."""
    source = add(admin(watch), "live-a", "live_tests")
    watch.desk.execute("UPDATE hub.platform_role SET revoked_seq = 99")
    woken.clear()
    assert send(watch, source["token"], live(watch)).status_code == 200
    assert woken == SOURCES


# --- the registered operations sources --------------------------------------------------------------------------------


def lines(user: Actor) -> dict[str, dict[str, Any]]:
    """The items of the page by their names, as the route answers this person."""
    response = user.browser.get(ROUTE)
    assert response.status_code == 200, response.text
    return {found["name"]: found for found in response.json()["items"]}


def test_every_live_source_has_one_line_from_its_stored_results(watch: Watch, network: Network) -> None:
    context, operator = context_of(watch.hub), admin(watch)
    assert jobs.store_sources(context) == 0
    assert lines(operator) == {}  # an empty database stays empty
    env, tests = add(operator), add(operator, "live-a", "live_tests")
    assert jobs.store_sources(context) == 2
    begun = lines(operator)
    assert {(found["state"], found["colour"], found["measured_at"]) for found in begun.values()} == {
        ("not_reported", GREY, None)
    }
    assert {name: found["kind"] for name, found in begun.items()} == {"hub-env-a": "hub_env", "live-a": "live_tests"}
    network(healthy)
    assert probe_pass(watch)
    for token, body in ((env["token"], host(watch)), (env["token"], log_access(watch)), (tests["token"], live(watch))):
        assert send(watch, token, body).json() == {"status": "stored"}
    jobs.store_sources(context)
    good = lines(operator)
    assert {name: (found["state"], found["colour"], found["value"]) for name, found in good.items()} == {
        "hub-env-a": ("ok", GREEN, {}),
        "live-a": ("passed", GREEN, {}),
    }
    assert good["hub-env-a"]["measured_at"] == format_time(watch.now())
    assert good["hub-env-a"]["stale_at"] == format_time(watch.now() + timedelta(minutes=3))
    watch.hub.clock.advance(60)
    assert send(watch, env["token"], log_access(watch, ok=False)).status_code == 200
    jobs.store_sources(context)
    failed = lines(operator)["hub-env-a"]
    assert (failed["state"], failed["colour"], failed["value"]) == ("failed", RED, {"result": "log_access"})
    refused = watch.admin.browser.get(ROUTE)  # no platform role: nothing of a source is said
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    assert operator.browser.post(f"{SOURCES_PATH}/{env['id']}/retire", json={}).status_code == 200
    assert jobs.store_sources(context) == 1
    assert set(lines(operator)) == {"live-a"}


def test_an_old_report_is_grey_and_said_once(
    watch: Watch, published: MemoryPublisher, woken: list[tuple[str, float]]
) -> None:
    context, operator = context_of(watch.hub), admin(watch)
    tests = add(operator, "live-a", "live_tests")
    assert send(watch, tests["token"], live(watch)).status_code == 200
    jobs.store_sources(context)
    key = f"live_tests:{tests['id']}"
    assert colours(watch.hub) == {key: GREEN}
    woken.clear()
    watch.hub.clock.advance(26 * 3600 - 30)
    jobs.store_sources(context)
    ((name, after),) = woken  # the next pass is due when the result ends
    assert name == SOURCES_JOB
    assert after == pytest.approx(30 + jobs.EXPIRY_MARGIN_SECONDS)
    watch.hub.clock.advance(30)
    assert colours(watch.hub) == {key: GREY}  # also before any pass
    told(published)
    woken.clear()
    jobs.store_sources(context)
    (old,) = read(watch.hub)["items"]
    assert (old["state"], old["colour"]) == ("outdated", GREY)
    assert old["measured_at"] is not None
    assert told(published) == [UUID(operator.id)]
    watch.hub.clock.advance(1)
    jobs.store_sources(context)
    assert told(published) == []  # it stays as it is: nothing to say
    assert woken == []


def test_a_delayed_report_is_grey_once_the_clock_is_set_back_to_before_its_arrival(
    watch: Watch, published: MemoryPublisher
) -> None:
    """A run ended at t and its report arrived twenty seconds later; the clock falls back to ten seconds after t. Its
    measurement lies in the past and its arrival does not: no page says good, neither before the job ran nor after, nor
    once the clock has passed the arrival again. Both pages keep the same end until a new report comes."""
    context, operator = context_of(watch.hub), admin(watch)
    tests = add(operator, "live-a", "live_tests")
    report, measured = live(watch), format_time(watch.now())
    watch.hub.clock.advance(20)
    assert send(watch, tests["token"], report).json() == {"status": "stored"}
    jobs.store_sources(context)

    def line() -> tuple[str, str]:
        (found,) = read(watch.hub)["items"]
        assert found["measured_at"] == measured
        return found["colour"], found["changed_at"]

    def result() -> dict[str, Any]:
        (source,) = operator.browser.get(SOURCES_PATH).json()["sources"]
        (found,) = source["items"]
        assert "received_at" not in found
        return dict(found)

    assert (line()[0], result()["colour"]) == (GREEN, GREEN)
    now = format_time(watch.hub.clock.advance(-10))

    def ended_at(end: str) -> None:
        found = result()
        assert (found["state"], found["colour"], found["measured_at"]) == ("outdated", GREY, measured)
        assert (found["stale_at"], found["changed_at"]) == (end, end)

    assert line() == (GREY, now)
    ended_at(now)
    published.clear()
    jobs.store_sources(context)
    assert {(sent.frame, sent.audience.id) for sent in published.items()} == {
        (frame, UUID(operator.id)) for frame in (store.FRAME, registered.FRAME)
    }
    # the arrival counts as present from the ninth second on; from the tenth on a pass renews the numbers of the page
    for seconds, renews in ((0, False), (1, False), (8, False), (1, True), (1, True), (60, True)):
        watch.hub.clock.advance(seconds)
        published.clear()
        jobs.store_sources(context)
        assert registered.FRAME not in {sent.frame for sent in published.items()}
        assert renews or told(published) == []
        assert line() == (GREY, now)
        ended_at(now)
    measured = format_time(watch.now())
    assert send(watch, tests["token"], live(watch)).json() == {"status": "stored"}
    jobs.store_sources(context)
    assert line() == (GREEN, measured)
    assert (result()["colour"], result()["changed_at"]) == (GREEN, measured)


@pytest.mark.parametrize("job", ["ops.sources", "ops.probe", "ops.collect"])
def test_whichever_pass_ends_a_result_from_the_future_it_stays_ended(watch: Watch, network: Network, job: str) -> None:
    """One pass runs while the clock is behind, the job of the sources only after it has caught up: neither page says
    good again without a new report. Beside it a full host decides the line, which hides the log access there."""
    network(healthy)
    context, operator = context_of(watch.hub), admin(watch)
    tests, env = add(operator, "live-a", "live_tests"), add(operator)
    assert send(watch, env["token"], host(watch, disk_used_bytes=100)).status_code == 200
    watch.hub.clock.advance(20)
    assert send(watch, tests["token"], live(watch)).status_code == 200
    assert send(watch, env["token"], log_access(watch)).status_code == 200
    jobs.store_sources(context)
    watch.hub.clock.advance(-10)
    passes: dict[str, Callable[[], object]] = {
        "ops.sources": lambda: jobs.store_sources(context),
        "ops.probe": lambda: registered_jobs.run(context),
        "ops.collect": lambda: jobs.collect_items(context),
    }
    passes[job]()
    watch.hub.clock.advance(15)
    jobs.store_sources(context)
    shown = lines(operator)
    assert (shown["live-a"]["state"], shown["live-a"]["colour"]) == ("outdated", GREY)
    assert (shown["hub-env-a"]["state"], shown["hub-env-a"]["value"]) == ("full", {"result": "host"})
    found = {
        result["kind"]: (result["state"], result["colour"])
        for source in operator.browser.get(SOURCES_PATH).json()["sources"]
        for result in source["items"]
    }
    assert found["live_tests"] == found["log_access"] == ("outdated", GREY)
    assert found["host"] == ("full", RED)


def test_a_source_retired_while_the_pass_reads_ends_no_pass(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its line is stored as it was read and goes with the next pass; the other sources have theirs."""
    context, operator = context_of(watch.hub), admin(watch)
    gone, stays = add(operator, "live-a", "live_tests"), add(operator, "live-b", "live_tests")
    for source in (gone, stays):
        assert send(watch, source["token"], live(watch)).status_code == 200
    read_list = registered.listed

    def retired_meanwhile(*args: Any, **options: Any) -> dict[str, Any]:
        found = read_list(*args, **options)
        watch.desk.execute("UPDATE hub.ops_source SET retired_at = %s WHERE id = %s", watch.now(), gone["id"])
        return found

    with monkeypatch.context() as patched:
        patched.setattr(registered, "listed", retired_meanwhile)
        assert jobs.store_sources(context) == 2
    assert {name: found["colour"] for name, found in lines(operator).items()} == {"live-a": GREEN, "live-b": GREEN}
    assert jobs.store_sources(context) == 1
    assert set(lines(operator)) == {"live-b"}


def test_a_green_source_counts_by_the_newest_arrival_of_its_results(watch: Watch, network: Network) -> None:
    """One result is half a minute newer than the others: after the clock fell back to between them the line is grey,
    before the job of the sources ran as well as after."""
    context, env = context_of(watch.hub), add(admin(watch))
    network(healthy)
    assert probe_pass(watch)
    assert send(watch, env["token"], log_access(watch)).status_code == 200
    watch.hub.clock.advance(30)
    assert send(watch, env["token"], host(watch)).status_code == 200
    jobs.store_sources(context)
    assert [line["colour"] for line in read(watch.hub)["items"]] == [GREEN]
    watch.hub.clock.advance(-20)
    for _ in range(2):
        assert [line["colour"] for line in read(watch.hub)["items"]] == [GREY]
        jobs.store_sources(context)
    assert read(watch.hub)["items"][0]["value"] == {"result": "host"}


def test_every_stored_result_and_every_change_of_the_sources_wakes_their_job(
    watch: Watch, network: Network, woken: list[tuple[str, float]]
) -> None:
    network(healthy)
    operator = admin(watch)
    woken.clear()
    assert not probe_pass(watch)
    assert woken == []  # nothing stored, nothing woken
    env = add(operator)
    assert woken == SOURCES
    woken.clear()
    first = host(watch)
    watch.hub.clock.advance(1)
    for body, wakes in ((host(watch), SOURCES), (first, [])):  # the second is superseded
        assert send(watch, env["token"], body).status_code == 200
        assert woken == wakes
        woken.clear()
    assert probe_pass(watch)
    assert woken == SOURCES  # once for all results of the pass
    woken.clear()
    assert operator.browser.post(f"{SOURCES_PATH}/{env['id']}/retire", json={}).status_code == 200
    assert woken == SOURCES


# --- the firing alerts ------------------------------------------------------------------------------------------------

STATE = (
    "INSERT INTO hub.alert_state (rule, labels, state, rank, listed, since, value, reason, evaluated_at, stale_at)"
    " VALUES (%s, %s::jsonb, %s, %s, %s, %s, 1, %s, %s, %s)"
    " ON CONFLICT (rule, labels) DO UPDATE SET state = excluded.state, rank = excluded.rank, listed = excluded.listed,"
    " since = excluded.since, reason = excluded.reason, evaluated_at = excluded.evaluated_at,"
    " stale_at = excluded.stale_at"
)
ALERTS = {"alert", "alerts"}


def state(watch: Watch, rule: str, labels: dict[str, str], word: str, rank: int, *, reason: str | None = None) -> None:
    """One listed row of the evaluation of now, in its state for an hour."""
    now = watch.now()
    end = now + timedelta(seconds=STALE_SECONDS)
    values = (rule, json.dumps(labels), word, rank, True, now - timedelta(hours=1), reason, now, end)
    watch.desk.execute(STATE, *values)


def judged(watch: Watch, without: str | None = None) -> None:
    """The evaluation of now judged every rule the hub measures and found it in order; of the rule `without` it stored
    nothing."""
    for name in MEASURED:
        if name != without:
            state(watch, name, {}, "ok", 4)


def alerts(watch: Watch) -> list[tuple[str, str | None, str, str]]:
    """The kind, rule, state and colour of each line of the alerts, in the order of the page."""
    found = [line for line in read(watch.hub)["items"] if line["kind"] in ALERTS]
    return [(line["kind"], line["ref"], line["state"], line["colour"]) for line in found]


def test_every_firing_series_is_one_line_for_platform_admins(watch: Watch) -> None:
    context, operator, device = context_of(watch.hub), admin(watch), watch.shared
    watch.desk.execute("UPDATE hub.device SET host_name = 'device-a' WHERE id = %s", device.id)
    judged(watch)
    state(watch, FAILING, {"device": device.id}, "firing", 1)
    state(watch, VOLUME, {"scope": "platform"}, "firing", 0)
    state(watch, "agent-hub-database-growth", {"scope": "platform"}, "pending", 2)
    state(watch, "agent-hub-former", {"scope": "platform"}, "firing", 0)  # no rule of the catalogue any more
    assert jobs.store_alerts(context) == 2
    found = lines(operator)
    since = format_time(watch.now() - timedelta(hours=1))
    assert set(found) == {"Starts keep failing on a device", "Agent hub data volume above 90 percent"}
    failing = found["Starts keep failing on a device"]
    assert [failing[name] for name in ("kind", "ref", "state", "colour")] == ["alert", FAILING, "firing", YELLOW]
    assert failing["value"] == {"since": since, "labels": {"device": device.id}, "device_name": "device-a"}
    assert failing["measured_at"] == format_time(watch.now())
    assert failing["stale_at"] == format_time(watch.now() + timedelta(seconds=STALE_SECONDS))
    assert alerts(watch)[0] == ("alert", VOLUME, "firing", RED)  # the critical one first
    refused = watch.admin.browser.get(ROUTE)  # no platform role: nothing of an alert is said
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    watch.desk.execute("UPDATE hub.alert_state SET state = 'ok', rank = 4, listed = false WHERE rule = %s", VOLUME)
    assert jobs.store_alerts(context) == 1
    assert alerts(watch) == [("alert", FAILING, "firing", YELLOW)]  # an alert that is over loses its line


def test_an_evaluation_during_the_read_leaves_neither_the_alert_nor_the_line_out(watch: Watch) -> None:
    """An alert begins to fire right after each statement of the pass: the pass says one or the other, never nothing."""
    judged(watch)

    class Between:
        def __init__(self, connection: Any) -> None:
            self.connection = connection

        def execute(self, *statement: Any) -> Any:
            found = self.connection.execute(*statement)
            state(watch, VOLUME, {}, "firing", 0)
            return found

    with watch.hub.pool.connection() as connection:
        found: Any = Between(connection)
        assert [(line.kind, line.state) for line in alert_lines.items(found, watch.now())] == [("alerts", "ok")]
    jobs.store_alerts(context_of(watch.hub))
    assert alerts(watch) == [("alert", VOLUME, "firing", RED)]


def test_more_series_than_the_hub_lists_are_a_note_and_no_further_alert(watch: Watch) -> None:
    judged(watch)
    for route in ("/v1/example/a", "/v1/example/b"):
        state(watch, FAILING, {"route": route}, "firing", 1)
    state(watch, FAILING, {}, "firing", 1, reason=rules.MORE_SERIES)
    assert jobs.store_alerts(context_of(watch.hub)) == 2
    assert alerts(watch) == [("alert", FAILING, "firing", YELLOW)] * 2
    assert [line["value"].get("more") for line in read(watch.hub)["items"]] == [True, None]


def test_that_nothing_fires_is_said_only_while_the_hub_evaluates(
    watch: Watch, published: MemoryPublisher, woken: list[tuple[str, float]]
) -> None:
    context = context_of(watch.hub)
    unknown = [("alerts", None, "unknown", GREY)]
    jobs.store_alerts(context)
    assert alerts(watch) == unknown  # never evaluated
    assert read(watch.hub)["items"][0]["measured_at"] is None
    judged(watch)
    woken.clear()
    jobs.store_alerts(context)
    assert alerts(watch) == [("alerts", None, "ok", GREEN)]
    assert woken == []  # the evaluation outlives the interval
    evaluated = format_time(watch.now())
    watch.hub.clock.advance(STALE_SECONDS - 20)
    jobs.store_alerts(context)
    ((name, seconds),) = woken
    assert name == ALERTS_JOB
    assert seconds == pytest.approx(20 + jobs.EXPIRY_MARGIN_SECONDS)
    watch.hub.clock.advance(20)
    assert alerts(watch) == [("alerts", None, "ok", GREY)]  # also before any pass
    operator = UUID(admin(watch).id)
    told(published)
    jobs.store_alerts(context)
    assert alerts(watch) == unknown  # the evaluation stopped
    assert read(watch.hub)["items"][0]["measured_at"] == evaluated
    assert told(published) == [operator]


MEASURED = [rule.id for rule in rules.RULES if rule.measure is not None]
"""The rules of the catalogue the hub measures itself."""
ELSEWHERE = [rule for rule in rules.RULES if rule.measure is None]
"""The rules only a device or the monitoring of the CI measures: without data in the hub for good."""
NOTE = {"elsewhere": len(ELSEWHERE)}
GROWTH = "agent-hub-database-growth"
OTHER = next(name for name in MEASURED if name not in {VOLUME, FAILING, GROWTH})
JUDGED_SQL = "UPDATE hub.alert_state SET state = 'ok', rank = 4, reason = NULL WHERE rule = %s"
"""What the next evaluation stores for a rule it could judge and found in order."""


@pytest.mark.parametrize("reason", [rules.FIGURES_OLD, rules.NO_SERIES, rules.NO_HISTORY])
def test_a_rule_that_was_not_judged_is_no_all_clear(watch: Watch, reason: str) -> None:
    """Whatever kept the hub from judging a rule it measures: nobody knows that it does not fire."""
    not_judged = ("alerts", None, "not_judged", GREY)
    elsewhere = ELSEWHERE[0]
    assert {VOLUME, GROWTH} <= set(MEASURED)
    judged(watch)
    state(watch, VOLUME, {}, "no_data", 3, reason=reason)
    state(watch, "agent-hub-former", {}, "no_data", 3, reason=reason)  # no rule of the catalogue any more
    state(watch, elsewhere.id, {}, "no_data", 3, reason=elsewhere.missing)  # measured elsewhere: it decides nothing
    jobs.store_alerts(context_of(watch.hub))
    assert alerts(watch) == [not_judged]
    (line,) = read(watch.hub)["items"]
    assert line["value"] == {"not_judged": 1, "rules": len(MEASURED), **NOTE}
    assert line["stale_at"] == format_time(watch.now() + timedelta(seconds=STALE_SECONDS))
    state(watch, OTHER, {}, "no_data", 3, reason=rules.NO_HISTORY)
    state(watch, OTHER, {"device": watch.shared.id}, "no_data", 3, reason=rules.NO_HISTORY)  # its series: unlisted
    watch.desk.execute("UPDATE hub.alert_state SET listed = false WHERE labels <> '{}'::jsonb")
    jobs.store_alerts(context_of(watch.hub))
    assert read(watch.hub)["items"][0]["value"]["not_judged"] == 2  # rules, not rows
    watch.desk.execute(JUDGED_SQL, OTHER)
    state(watch, FAILING, {"device": watch.shared.id}, "firing", 1)
    jobs.store_alerts(context_of(watch.hub))
    assert alerts(watch) == [("alert", FAILING, "firing", YELLOW), not_judged]  # beside an alert as well
    watch.desk.execute(JUDGED_SQL, VOLUME)
    jobs.store_alerts(context_of(watch.hub))
    assert alerts(watch) == [("alert", FAILING, "firing", YELLOW)]  # every measured rule judged: the alerts speak


@pytest.mark.parametrize(
    ("missing", "shown"),
    [
        ("evaluated_at = evaluated_at - interval '1 hour', stale_at = stale_at - interval '1 hour'", "unknown"),
        (None, "not_judged"),
    ],
    ids=["ended", "no-row"],
)
def test_one_measured_rule_without_a_current_row_is_no_all_clear(watch: Watch, missing: str | None, shown: str) -> None:
    """Every other rule was just judged and is in order: the one nobody looked at still keeps the line from green, and
    the line names the last time it was looked at."""
    judged(watch, without=GROWTH if missing is None else None)
    if missing is not None:
        watch.desk.execute(f"UPDATE hub.alert_state SET {missing} WHERE rule = %s", GROWTH)
    jobs.store_alerts(context_of(watch.hub))
    assert alerts(watch) == [("alerts", None, shown, GREY)]
    (line,) = read(watch.hub)["items"]
    if missing is None:
        assert line["value"] == {"not_judged": 1, "rules": len(MEASURED), **NOTE}
    else:
        [(evaluated,)] = watch.desk.rows("SELECT evaluated_at FROM hub.alert_state WHERE rule = %s", GROWTH)
        assert line["measured_at"] == format_time(evaluated)
    judged(watch)
    jobs.store_alerts(context_of(watch.hub))
    assert alerts(watch) == [("alerts", None, "ok", GREEN)]


def test_an_unlisted_row_of_a_series_says_nothing_about_the_evaluation(watch: Watch) -> None:
    """A series that is in order again keeps its row (E-66): neither its old time nor a new one counts."""
    judged(watch)
    state(watch, FAILING, {"device": watch.shared.id}, "ok", 4)
    for hours in (-1, 1):
        watch.desk.execute(
            "UPDATE hub.alert_state SET listed = false, evaluated_at = %s, stale_at = %s WHERE labels <> '{}'::jsonb",
            watch.now() + timedelta(hours=hours),
            watch.now() + timedelta(hours=hours + 1),
        )
        jobs.store_alerts(context_of(watch.hub))
        assert alerts(watch) == [("alerts", None, "ok", GREEN)]


@pytest.mark.parametrize("reason", [rules.DEVICE_ONLY, rules.CI_CONTROLLER])
def test_the_rules_the_hub_does_not_measure_are_a_note_and_no_state(watch: Watch, reason: str) -> None:
    """The real catalogue: its rules without a measure in the hub never have data, and the line is green anyway."""
    assert MEASURED
    assert reason in {rule.missing for rule in ELSEWHERE}
    for name in MEASURED:
        state(watch, name, {}, "ok", 4)
    for rule in ELSEWHERE:
        state(watch, rule.id, {}, "no_data", 3, reason=rule.missing)
    jobs.store_alerts(context_of(watch.hub))
    assert alerts(watch) == [("alerts", None, "ok", GREEN)]
    (line,) = read(watch.hub)["items"]
    assert line["value"] == NOTE  # their number stands at the green line too
    one = next(rule.id for rule in ELSEWHERE if rule.missing == reason)
    watch.desk.execute("UPDATE hub.alert_state SET reason = %s WHERE rule = %s", rules.NO_SERIES, one)
    jobs.store_alerts(context_of(watch.hub))
    assert alerts(watch) == [("alerts", None, "ok", GREEN)]  # the rule decides, not the words of the reason
    no_data = "UPDATE hub.alert_state SET state = 'no_data', rank = 3, reason = %s WHERE rule = %s"
    watch.desk.execute(no_data, reason, VOLUME)
    jobs.store_alerts(context_of(watch.hub))
    assert alerts(watch) == [("alerts", None, "not_judged", GREY)]
    (line,) = read(watch.hub)["items"]
    assert line["value"] == {"not_judged": 1, "rules": len(MEASURED), **NOTE}


def test_an_alert_of_an_ended_evaluation_is_only_the_last_known(watch: Watch) -> None:
    context = context_of(watch.hub)
    judged(watch)
    state(watch, VOLUME, {"scope": "platform"}, "firing", 0)
    jobs.store_alerts(context)
    assert alerts(watch) == [("alert", VOLUME, "firing", RED)]
    watch.hub.clock.advance(STALE_SECONDS)
    assert alerts(watch) == [("alert", VOLUME, "firing", GREY)]
    jobs.store_alerts(context)
    assert alerts(watch) == [("alert", VOLUME, "firing", GREY), ("alerts", None, "unknown", GREY)]


@pytest.mark.parametrize("pass_of", [alert_jobs.run, alert_jobs.run_connections])
@pytest.mark.parametrize("ahead", [0.5, -0.5])
def test_an_alert_is_shown_at_once_when_postgresql_has_another_time(
    watch: Watch,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    woken: list[tuple[str, float]],
    *,
    ahead: float,
    pass_of: Any,
) -> None:
    """An evaluation has PostgreSQL's time, half a second ahead of the hub's or behind it, and its commit wakes the job:
    the alert has its colour from this pass on, and the evaluation is not unknown."""
    monkeypatch.setitem(textfile.LATEST, "text", "")  # the figures belong to the process
    monkeypatch.setattr(inputs, "clock", lambda connection: watch.now() + timedelta(seconds=ahead))
    lost = rules.DISCONNECTED
    watch.desk.online(watch.shared)
    figures(watch, f"{USED} 0.4")
    alert_jobs.run(alert_context(watch, tmp_path))
    watch.desk.offline(watch.shared)
    watch.hub.clock.advance(lost.for_seconds + 1)
    figures(watch, f"{USED} 0.4")
    woken.clear()
    assert pass_of(alert_context(watch, tmp_path)) is True
    assert woken == [(ALERTS_JOB, 0.0)]
    jobs.store_alerts(context_of(watch.hub))
    found = {line[1]: line[2:] for line in alerts(watch)}
    assert found[lost.id] == ("firing", COLOURS[lost.severity])
    if pass_of is alert_jobs.run:  # the other one renews no evaluation of the other rules
        assert found.get(None, ("none",))[0] != "unknown"


LATER = (
    "UPDATE hub.alert_state SET evaluated_at = evaluated_at + d, stale_at = stale_at + d"
    " FROM make_interval(secs => %s) AS d WHERE rule = %s"
)


def test_an_evaluation_dated_in_the_future_is_no_all_clear(watch: Watch) -> None:
    """The clock was set back after one rule was evaluated: nobody knows how old that evaluation is, and the others do
    not speak for it. The line keeps its time, and the next evaluation is good again."""
    context = context_of(watch.hub)
    judged(watch)
    watch.desk.execute(LATER, 3600, GROWTH)
    jobs.store_alerts(context)
    assert alerts(watch) == [("alerts", None, "unknown", GREY)]
    judged(watch)
    jobs.store_alerts(context)
    assert alerts(watch) == [("alerts", None, "ok", GREEN)]
    watch.desk.execute(LATER, 0.5, GROWTH)  # no more than two clocks differ
    jobs.store_alerts(context)
    assert alerts(watch) == [("alerts", None, "ok", GREEN)]
    assert read(watch.hub)["items"][0]["measured_at"] == format_time(watch.now())


@pytest.mark.parametrize("without", [None, VOLUME], ids=["all-clear", "not-judged"])
def test_a_rule_evaluated_later_than_the_others_counts_after_the_clock_was_set_back(
    watch: Watch, without: str | None
) -> None:
    """One rule was evaluated half a minute after the others, as by `alerts.connections`, and the clock falls back to
    between the two: the line holds no more, for a reader as for the job, and both say the same time."""
    context = context_of(watch.hub)
    judged(watch, without)
    watch.hub.clock.advance(30)
    state(watch, GROWTH, {}, "ok", 4)
    jobs.store_alerts(context)
    before = ("not_judged", GREY) if without else ("ok", GREEN)
    assert alerts(watch) == [("alerts", None, *before)]
    now = format_time(watch.hub.clock.advance(-20))
    assert alerts(watch) == [("alerts", None, before[0], GREY)]
    assert read(watch.hub)["items"][0]["changed_at"] == now
    jobs.store_alerts(context)
    assert alerts(watch) == [("alerts", None, "unknown", GREY)]
    watch.hub.clock.advance(5)
    jobs.store_alerts(context)
    assert read(watch.hub)["items"][0]["changed_at"] == now


def test_an_evaluation_that_was_not_complete_is_unknown_since_its_end(watch: Watch) -> None:
    """The line was grey before its end and is grey after it: what it says changed at the end, also before the job
    stored that nothing is known."""
    judged(watch, without=VOLUME)
    jobs.store_alerts(context_of(watch.hub))
    ended = format_time(watch.now() + timedelta(seconds=STALE_SECONDS))
    watch.hub.clock.advance(STALE_SECONDS + 30)
    assert read(watch.hub)["items"][0]["changed_at"] == ended
    jobs.store_alerts(context_of(watch.hub))
    assert alerts(watch) == [("alerts", None, "unknown", GREY)]
    assert read(watch.hub)["items"][0]["changed_at"] == ended


def test_after_the_clock_was_set_back_alerts_are_the_last_known_until_the_next_evaluation(watch: Watch) -> None:
    context = context_of(watch.hub)
    judged(watch)
    state(watch, VOLUME, {"scope": "platform"}, "firing", 0)
    jobs.store_alerts(context)
    evaluated = format_time(watch.now())
    watch.hub.clock.advance(-3600)
    grey = ("alert", VOLUME, "firing", GREY)
    assert alerts(watch) == [grey]  # before any pass
    jobs.store_alerts(context)
    assert alerts(watch) == [grey, ("alerts", None, "unknown", GREY)]
    assert {line["measured_at"] for line in read(watch.hub)["items"]} == {evaluated}
    judged(watch)
    state(watch, VOLUME, {"scope": "platform"}, "firing", 0)
    jobs.store_alerts(context)
    assert alerts(watch) == [("alert", VOLUME, "firing", RED)]


def test_every_evaluation_wakes_their_job(
    watch: Watch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, woken: list[tuple[str, float]]
) -> None:
    monkeypatch.setitem(textfile.LATEST, "text", "")  # the figures belong to the process
    woken.clear()
    for minute, used in enumerate((0.4, *[0.95] * 6)):
        figures(watch, f"{USED} {used}")
        evaluate(watch, tmp_path)
        assert woken == [(ALERTS_JOB, 0.0)] * (minute + 1)
        watch.hub.clock.advance(60)
    jobs.store_alerts(context_of(watch.hub))
    assert ("alert", VOLUME, "firing", RED) in alerts(watch)


def test_a_pass_over_the_connections_wakes_their_job_on_a_change_and_prolongs_no_evaluation(
    watch: Watch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, woken: list[tuple[str, float]]
) -> None:
    """`alerts.connections` judges one rule alone: what it changed reaches the page at once, and the line of the
    evaluation still ends with the last pass over every rule."""
    monkeypatch.setitem(textfile.LATEST, "text", "")  # the figures belong to the process
    context = context_of(watch.hub)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    begun = watch.now()
    watch.hub.clock.advance(STALE_SECONDS - 10)
    watch.desk.offline(watch.shared)
    woken.clear()
    assert connections(watch, tmp_path) is True
    assert woken == [(ALERTS_JOB, 0.0)]
    assert connections(watch, tmp_path) is False
    assert woken == [(ALERTS_JOB, 0.0)]  # nothing new to show
    jobs.store_alerts(context)
    (line,) = [found for found in read(watch.hub)["items"] if found["kind"] == "alerts"]
    assert line["measured_at"] == format_time(begun)
    assert line["stale_at"] == format_time(begun + timedelta(seconds=STALE_SECONDS))
    watch.hub.clock.advance(10)
    jobs.store_alerts(context)
    assert alerts(watch) == [("alerts", None, "unknown", GREY)]  # though the rule about the connections is current


def test_a_label_that_is_no_device_keeps_no_alert_from_the_page(watch: Watch) -> None:
    judged(watch)
    state(watch, FAILING, {"device": "device-a"}, "firing", 1)
    state(watch, VOLUME, {"scope": "platform"}, "firing", 0)
    assert jobs.store_alerts(context_of(watch.hub)) == 2
    assert alerts(watch) == [("alert", VOLUME, "firing", RED), ("alert", FAILING, "firing", YELLOW)]
    assert [line["value"]["device_name"] for line in read(watch.hub)["items"]] == [None, None]


# --- what wakes the collection ---------------------------------------------------------------------------------------


def test_a_device_that_came_or_went_or_has_another_capacity_wakes_it(
    hub: HubHarness, woken: list[tuple[str, float]]
) -> None:
    """A connection can bring another name of the device, which the line of an alert shows: both jobs."""
    signals.configure({name: list(found) for name, found in ops_signals.SUBSCRIBERS.items()})
    both = [*NOW, (ALERTS_JOB, 0.0)]
    for name, ids, wakes in (
        ("device.presence", {"online": 0}, both),
        ("device.renewed", {}, both),
        ("device.capacity", {}, NOW),
        (REACHABLE, {}, NOW),
    ):
        woken.clear()
        signals.emit(name, device_id=UUID(int=1), **ids)
        assert woken == wakes, name


def test_a_replaced_socket_shows_the_new_name_of_the_device(watch: Watch, published: MemoryPublisher) -> None:
    """The device never was offline, so nothing but `device.renewed` says that its connection names another host: the
    woken passes show it and tell the open pages."""
    operator, context = UUID(admin(watch).id), context_of(watch.hub)
    watch.desk.execute("UPDATE hub.device SET host_name = 'device-old' WHERE id = %s", watch.shared.id)
    judged(watch)
    state(watch, FAILING, {"device": watch.shared.id}, "firing", 1)

    def names() -> set[str]:
        found = read(watch.hub)["items"]
        devices = {line["name"] for line in found if line["ref"] == watch.shared.id}
        return devices | {line["value"]["device_name"] for line in found if line["kind"] == "alert"}

    def passes(*jobs_woken: str) -> None:
        known = {COLLECT_JOB: jobs.collect_items, ALERTS_JOB: jobs.store_alerts}
        for name in jobs_woken:
            known[name](context)

    passes(COLLECT_JOB, ALERTS_JOB)
    assert names() == {"device-old"}
    watch.desk.execute("UPDATE hub.device SET host_name = 'device-new' WHERE id = %s", watch.shared.id)
    told(published)
    signals.configure({name: list(found) for name, found in ops_signals.SUBSCRIBERS.items()})
    before = {name: wakes_of(name) for name in (COLLECT_JOB, ALERTS_JOB)}
    signals.emit("device.renewed", device_id=UUID(watch.shared.id))
    passes(*(name for name, count in before.items() if wakes_of(name) > count))
    assert names() == {"device-new"}
    assert told(published) == [operator, operator]  # one frame of each job


def test_what_the_number_of_waiting_subscriptions_depends_on_wakes_its_count(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, woken: list[tuple[str, float]]
) -> None:
    """A report about another owner's subscription counts nothing again once the job has said whose it counts."""
    monkeypatch.setattr(subscriptions, "STATES", subscriptions.StateStore())
    signals.configure({name: list(found) for name, found in health_signals.SUBSCRIBERS.items()})
    counted, other = UUID(int=1), UUID(int=2)
    count = [(subscriptions.JOB, 0.0)]
    signals.emit(REPORTED, owner_id=other)
    assert woken == count  # the job has not run yet
    subscriptions.STATES.begin(str(counted))
    cases: list[tuple[str, dict[str, UUID], list[tuple[str, float]]]] = [
        (REPORTED, {"owner_id": other}, []),
        (REPORTED, {"owner_id": counted}, count),
        (candidate_rows.SIGNAL, {"record": other}, count),
        (pending.SIGNAL, {}, count),
    ]
    for name, ids, wakes in cases:
        woken.clear()
        assert signals.emit(name, **ids) == 0
        assert woken == wakes


def test_an_enrolment_and_an_operators_change_wake_it(watch: Watch, woken: list[tuple[str, float]]) -> None:
    device = new_device()
    invite = watch.fleet.platform_invite()
    operator = admin(watch)
    woken.clear()
    assert watch.fleet.enroll_platform(device, invite).status_code == 200
    assert woken == NOW
    woken.clear()
    watch.fleet.certify(device, invite)  # an entry of the platform log, on which the verdict of a subscription depends
    assert woken == [(subscriptions.JOB, 0.0), *NOW]
    woken.clear()
    assert close(operator, watch.own.id)["changed"]
    assert woken == NOW
    woken.clear()
    assert not close(operator, watch.own.id)["changed"]
    assert woken == []


def test_a_new_state_of_the_backup_wakes_it(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, woken: list[tuple[str, float]]
) -> None:
    """Also the first read of a file that cannot be read: the page said until then that nobody had read it."""
    monkeypatch.setattr(backup, "STATES", backup.StateStore())
    context = context_of(hub, backup_status_dir=tmp_path)
    last = hub.clock() - timedelta(hours=1)
    for status, success, wakes in (
        ("unknown", None, NOW),
        ("unknown", None, []),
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


def test_the_same_state_of_the_backup_wakes_it_when_the_read_before_ended_meanwhile(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, woken: list[tuple[str, float]]
) -> None:
    """A slow read: the page shows by then that nothing is known, and the state it knew before is news."""
    monkeypatch.setattr(backup, "STATES", backup.StateStore())
    context, good = context_of(hub, backup_status_dir=tmp_path), BackupState("ok", (), hub.clock(), None, None)
    for seconds, wakes in ((0, NOW), (backup.CACHE_SECONDS - 1, []), (backup.CACHE_SECONDS, NOW)):
        woken.clear()
        monkeypatch.setattr(backup, "compute", lambda _path, _clock, slow=seconds: (hub.clock.advance(slow), good))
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
