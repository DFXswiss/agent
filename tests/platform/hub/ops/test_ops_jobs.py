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
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from threading import Thread, current_thread
from typing import Any
from uuid import UUID

import pytest

from agent_hub import signals
from agent_hub.alerts import rules
from agent_hub.alerts.evaluate import STALE_SECONDS
from agent_hub.config import LokiLogin
from agent_hub.crypto.encoding import format_time
from agent_hub.health import backup, subscriptions
from agent_hub.health import jobs as health_jobs
from agent_hub.health import signals as health_signals
from agent_hub.health.backup import BackupState
from agent_hub.health.subscriptions import SubscriptionState, Waiting
from agent_hub.jobs import wakes as wakes_of
from agent_hub.loki import client
from agent_hub.models import candidate_rows, pending
from agent_hub.ops import ALERTS_JOB, COLLECT_JOB, SOURCES_JOB, SPACING_SECONDS, collect, jobs, sources, store
from agent_hub.ops import alerts as alert_lines
from agent_hub.ops import signals as ops_signals
from agent_hub.ops.store import GREEN, GREY, RED, YELLOW
from agent_hub.ops.told import tell
from agent_hub.ops.watch import FOUND, LOST, SETTLES
from agent_hub.outbox.handlers_metrics import REACHABLE
from agent_hub.registry import JOBS, SIGNAL_SUBSCRIBERS, discover
from agent_hub.storage import textfile
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.usage.outbox import REPORTED
from tests.platform.hub.alerts.test_alerts import FAILING, USED, VOLUME, connections, evaluate, figures
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.device.support import new_device
from tests.platform.hub.loki.support import PASSWORD, URL, USER, LogStore, streams_body
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_device_pause import close
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.ops.support import colours, item, person, read, told, write, writers_held
from tests.platform.hub.opssources.test_ops_sources import PATH as SOURCES_PATH
from tests.platform.hub.opssources.test_ops_sources import Network, add, healthy, host, live, log_access, send
from tests.platform.hub.opssources.test_ops_sources import job as probe_pass
from tests.platform.hub.orgs.support import Actor


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """Every wake of the collection and of the count of the waiting subscriptions, with its delay."""
    found: list[tuple[str, float]] = []

    def record(name: str, after: float = 0.0) -> bool:
        found.append((name, after))
        return True

    for place in ("ops.told", "ops.jobs", "health.signals", "alerts.jobs"):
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


def test_a_read_that_began_earlier_and_ended_later_is_the_older_one(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One process reads the status file before the backup fails and is held up; another one reads the failure and is
    done first. The late result never turns the page green."""
    context = context_of(hub, backup_status_dir=tmp_path)
    last, began = hub.clock() - timedelta(hours=1), hub.clock()
    slow, quick = backup.StateStore(), backup.StateStore()
    failed = BackupState("failed", (), last, None, None, read_from=hub.clock.advance(5))
    quick.put(tmp_path, (hub.clock.advance(1), failed))
    slow.put(tmp_path, (hub.clock.advance(10), BackupState("ok", (), last, None, None, read_from=began)))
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


def test_what_is_stored_during_a_pass_is_none_of_the_future(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """A report and an evaluation are committed after the pass got its turn and before it reads them: both are good."""
    context = context_of(watch.hub)
    tests = add(admin(watch), "live-a", "live_tests")

    def during(module: Any, store_now: Callable[[], object]) -> None:
        reads = module.items

        def items(*args: Any) -> Any:
            watch.hub.clock.advance(1)
            store_now()
            return reads(*args)

        monkeypatch.setattr(module, "items", items)

    during(sources, lambda: send(watch, tests["token"], live(watch)))
    during(alert_lines, lambda: judged(watch))
    jobs.store_sources(context)
    jobs.store_alerts(context)
    assert colours(watch.hub) == {f"live_tests:{tests['id']}": GREEN, "alerts": GREEN}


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


def lost(caplog: pytest.LogCaptureFixture, line: str = LOST) -> list[str]:
    """The items whose change no event told, as logged since the last call."""
    found = [str(record.args[1]) for record in caplog.records if record.msg == line and isinstance(record.args, tuple)]
    caplog.clear()
    return found


def after_a_while(watch: Watch, run: Callable[[Any], int], context: Any) -> None:
    """One pass once the event of everything found before it would have come."""
    watch.hub.clock.advance(SETTLES)
    run(context)


def lost_after(watch: Watch, caplog: pytest.LogCaptureFixture, passes: int) -> list[str]:
    """What is logged as lost after so many passes of the collection, each after a while."""
    for _ in range(passes):
        after_a_while(watch, jobs.collect_items, context_of(watch.hub))
    return lost(caplog)


def rename(watch: Watch, name: str) -> None:
    watch.desk.execute("UPDATE hub.device SET name_hint = %s WHERE id = %s", name, watch.own.id)


def test_a_change_no_event_told_is_logged_as_a_defect(watch: Watch, caplog: pytest.LogCaptureFixture) -> None:
    """The safety net finds it and the page is right, but the lost event does not stay silent; one that came is none."""
    context, key = context_of(watch.hub), f"device:{watch.own.id}"
    jobs.collect_items(context)
    jobs.collect_items(context)
    after_a_while(watch, jobs.collect_items, context)
    assert lost(caplog) == []  # nothing changed
    watch.desk.offline(watch.own)
    jobs.collect_items(context)
    assert colours(watch.hub)[key] == RED
    jobs.collect_items(context)
    assert lost(caplog) == []  # its event could still be on the way
    after_a_while(watch, jobs.collect_items, context)
    assert lost(caplog) == [key]
    after_a_while(watch, jobs.collect_items, context)
    assert lost(caplog) == []  # once
    rename(watch, "device-new")
    tell(COLLECT_JOB)
    jobs.collect_items(context)
    after_a_while(watch, jobs.collect_items, context)
    assert lost(caplog) == []
    for name, names in (("device-newer", [watch.own.id]), ("device-newest", [])):
        rename(watch, name)
        jobs.collect_items(context)
        tell(COLLECT_JOB, *names)  # the event of the change the pass was quicker than, or one that names nothing
        jobs.collect_items(context)
        after_a_while(watch, jobs.collect_items, context)
        assert lost(caplog) == [], name


@pytest.mark.parametrize(
    ("events", "is_lost"),
    [((SETTLES - 0.001,), False), ((SETTLES + 0.001,), True), ((SETTLES - 2, SETTLES + 3), False)],
    ids=["in-time", "too-late", "both"],
)
def test_the_time_of_an_event_decides_and_not_that_of_the_next_pass(
    watch: Watch, caplog: pytest.LogCaptureFixture, events: tuple[float, ...], is_lost: bool
) -> None:
    """The next pass is held up for long: an event that came in time still counts, a late one does not."""
    context, key = context_of(watch.hub), f"device:{watch.own.id}"
    assert lost_after(watch, caplog, 2) == []
    rename(watch, "device-new")
    jobs.collect_items(context)
    found = watch.now()
    for seconds in events:
        watch.hub.clock.advance(seconds - (watch.now() - found).total_seconds())
        tell(COLLECT_JOB, watch.own.id)
    watch.hub.clock.advance(4 * SETTLES)
    jobs.collect_items(context)
    assert lost(caplog) == ([key] if is_lost else [])


def test_a_pass_between_an_event_and_its_wake_knows_the_whole_event(
    watch: Watch, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass begins once the event is noted and before its wake: it is an event of the named device alone, and nothing
    of it is left for the passes after it."""
    caplog.set_level(logging.INFO, logger="agent_hub.ops")
    context, key = context_of(watch.hub), f"device:{watch.own.id}"
    assert lost_after(watch, caplog, 2) == []
    rename(watch, "device-new")
    jobs.collect_items(context)
    assert lost(caplog, FOUND) == [key]
    monkeypatch.setattr("agent_hub.ops.told.wake", lambda _job: jobs.collect_items(context))
    tell(COLLECT_JOB, watch.shared.id)
    rename(watch, "device-newer")
    jobs.collect_items(context)
    assert lost(caplog, FOUND) == [key]
    assert lost_after(watch, caplog, 1) == [key]


def test_the_event_of_another_item_hides_no_lost_one(watch: Watch, caplog: pytest.LogCaptureFixture) -> None:
    """The timed pass repairs one device; then another one reports. The first change is logged when it is found, so a
    restart loses no trace of it, and as a defect though the job was woken meanwhile."""
    caplog.set_level(logging.INFO, logger="agent_hub.ops")
    context, key = context_of(watch.hub), f"device:{watch.own.id}"
    signals.configure({name: list(found) for name, found in ops_signals.SUBSCRIBERS.items()})
    jobs.collect_items(context)
    after_a_while(watch, jobs.collect_items, context)
    caplog.clear()
    rename(watch, "device-new")
    jobs.collect_items(context)
    assert lost(caplog, FOUND) == [key]
    signals.emit("device.capacity", device_id=UUID(watch.shared.id))
    jobs.collect_items(context)
    assert lost(caplog) == []
    watch.hub.clock.advance(SETTLES)
    signals.emit("device.capacity", device_id=UUID(watch.shared.id))
    jobs.collect_items(context)
    assert lost(caplog) == [key]


def test_a_pass_an_event_of_another_item_woke_judges_the_rest(watch: Watch, caplog: pytest.LogCaptureFixture) -> None:
    """Only the item the event named is told; what the same pass finds of another one is as lost as in a timed pass. The
    events of a pass that failed count for the next one."""
    context, key = context_of(watch.hub), f"device:{watch.own.id}"
    assert lost_after(watch, caplog, 2) == []
    for name, named, found in (("device-b", watch.shared.id, [key]), ("device-c", watch.own.id, [])):
        rename(watch, name)
        tell(COLLECT_JOB, named)
        jobs.WATCHES[COLLECT_JOB].begin()  # a pass that fails after it began
        jobs.collect_items(context)
        assert lost_after(watch, caplog, 1) == found, name


def test_an_event_right_at_the_bound_is_never_taken_for_a_lost_one(
    watch: Watch, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The event comes just in time while a pass takes the events: the pass either has it or takes its time before it,
    so it never judges a moment whose events it does not know."""
    context = context_of(watch.hub)
    assert lost_after(watch, caplog, 2) == []
    rename(watch, "device-new")
    jobs.collect_items(context)
    found = watch.now().timestamp()
    monkeypatch.setattr("agent_hub.ops.told.wake", lambda _job: None)
    telling = Thread(target=tell, args=(COLLECT_JOB, watch.own.id))

    def clock() -> float:
        if current_thread() is telling:
            return found + SETTLES - 0.005
        telling.start()  # the pass has the events and asks for the time: where these are two steps, one more comes now
        telling.join(0.2)
        return found + SETTLES + (-0.01 if telling.is_alive() else 0.01)

    monkeypatch.setattr("agent_hub.ops.told.clock", clock)
    jobs.WATCHES[COLLECT_JOB].begin()
    telling.join(20)
    monkeypatch.setattr("agent_hub.ops.told.clock", lambda: found + SETTLES + 1)
    jobs.WATCHES[COLLECT_JOB].begin()
    assert lost(caplog) == []


def test_a_retired_source_no_event_told_is_lost_also_when_it_was_outdated(
    watch: Watch, caplog: pytest.LogCaptureFixture
) -> None:
    """That its result ended is the clock's doing; that it left is not."""
    context = context_of(watch.hub)
    source = add(admin(watch), "live-a", "live_tests")
    assert send(watch, source["token"], live(watch)).status_code == 200
    jobs.store_sources(context)
    watch.hub.clock.advance(30 * 3600)
    jobs.store_sources(context)
    after_a_while(watch, jobs.store_sources, context)
    assert [line["state"] for line in read(watch.hub)["items"]] == ["outdated"]
    assert lost(caplog) == []
    watch.desk.execute("UPDATE hub.ops_source SET retired_at = %s", watch.now())
    jobs.store_sources(context)
    after_a_while(watch, jobs.store_sources, context)
    assert read(watch.hub)["items"] == []
    assert lost(caplog) == [f"live_tests:{source['id']}"]


def test_the_next_result_that_decides_a_source_is_no_lost_event(watch: Watch, caplog: pytest.LogCaptureFixture) -> None:
    """A red result ends and the yellow one beside it decides the line: the clock did that, not a report."""
    context = context_of(watch.hub)
    env = add(admin(watch))
    for body in (host(watch, cpu=0.99), log_access(watch, ok=False)):
        assert send(watch, env["token"], body).status_code == 200
    watch.desk.execute("UPDATE hub.ops_report SET colour = 'yellow', state = 'high' WHERE kind = 'log_access'")
    assert lines_of(watch, context, caplog) == ({"hub-env-a": RED}, [])
    watch.hub.clock.advance(3 * 60)
    assert lines_of(watch, context, caplog) == ({"hub-env-a": YELLOW}, [])


@pytest.mark.parametrize(
    ("ends", "report", "colour", "is_lost"),
    [(True, False, YELLOW, False), (False, True, RED, True), (True, True, RED, True)],
    ids=["the-end-alone", "the-report-alone", "both"],
)
def test_an_end_hides_no_lost_report(
    watch: Watch, caplog: pytest.LogCaptureFixture, *, ends: bool, report: bool, colour: str, is_lost: bool
) -> None:
    """A red result decides a source beside a yellow one. It ends, which the clock alone did; the yellow one becomes red
    and its event is lost; or both between two passes, when the line looks like the next result alone."""
    context = context_of(watch.hub)
    env = add(admin(watch))
    for body in (host(watch, cpu=0.99), log_access(watch, ok=False)):
        assert send(watch, env["token"], body).status_code == 200
    watch.desk.execute("UPDATE hub.ops_report SET colour = 'yellow', state = 'high' WHERE kind = 'log_access'")
    assert lines_of(watch, context, caplog) == ({"hub-env-a": RED}, [])
    watch.hub.clock.advance(3 * 60 if ends else 1)
    if report:
        watch.desk.execute("UPDATE hub.ops_report SET colour = 'red', state = 'failed' WHERE kind = 'log_access'")
        if not ends:
            watch.desk.execute("UPDATE hub.ops_report SET colour = 'green', state = 'ok' WHERE kind = 'host'")
    assert lines_of(watch, context, caplog) == ({"hub-env-a": colour}, [f"hub_env:{env['id']}"] if is_lost else [])


def test_the_end_of_a_result_is_an_event_of_its_source_alone(watch: Watch, caplog: pytest.LogCaptureFixture) -> None:
    context, operator = context_of(watch.hub), admin(watch)
    ending, other = (add(operator, name, "live_tests") for name in ("live-a", "live-b"))
    assert send(watch, ending["token"], live(watch)).status_code == 200
    assert lines_of(watch, context, caplog) == ({"live-a": GREEN, "live-b": GREY}, [])
    watch.hub.clock.advance(26 * 3600)
    watch.desk.execute("UPDATE hub.ops_source SET name = 'live-c' WHERE id = %s", other["id"])
    jobs.store_sources(context)
    assert probe_pass(watch)  # it ends the result of the first one
    assert lines_of(watch, context, caplog) == ({"live-a": GREY, "live-c": GREY}, [f"live_tests:{other['id']}"])


def lines_of(watch: Watch, context: Any, caplog: pytest.LogCaptureFixture) -> tuple[dict[str, str], list[str]]:
    """The colour of each line after two passes of the sources a while apart, and what they logged as lost."""
    jobs.store_sources(context)
    after_a_while(watch, jobs.store_sources, context)
    return {found["name"]: found["colour"] for found in read(watch.hub)["items"]}, lost(caplog)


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
    for seconds, percent in ((0, 100), (0, 100), (15, 950), (90, 950), (15, 400), (30 * 3600, 400), (9, 400), (9, 400)):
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


def test_late_heartbeats_within_one_connection_are_no_lost_event(
    watch: Watch, caplog: pytest.LogCaptureFixture
) -> None:
    """The clock calls the device offline before its connection ends, and a late heartbeat takes that back: neither has
    an event. The end of a connection and a new one have, so each of them that no event told is still logged."""
    key = f"device:{watch.own.id}"
    assert lost_after(watch, caplog, 2) == []
    watch.hub.clock.advance(watch.hub.config.device_online_seconds + 1)
    assert lost_after(watch, caplog, 1) == []
    assert colours(watch.hub)[key] == RED
    watch.desk.execute("UPDATE hub.device_presence SET last_heartbeat_at = %s", watch.now())
    assert lost_after(watch, caplog, 1) == []
    assert colours(watch.hub)[key] != RED
    assert lost_after(watch, caplog, 1) == []
    watch.desk.offline(watch.own)
    assert lost_after(watch, caplog, 2) == [key]
    watch.desk.execute(
        "UPDATE hub.device_presence SET disconnected_at = NULL, connected_at = %s, last_heartbeat_at = %s"
        " WHERE device_id = %s",
        *[watch.hub.clock.advance(1)] * 2,
        watch.own.id,
    )
    assert lost_after(watch, caplog, 2) == [key]


def test_a_lost_rename_shows_also_when_the_heartbeats_are_late(watch: Watch, caplog: pytest.LogCaptureFixture) -> None:
    """The clock calls the device offline, and back, in the pass that finds its new name: the clock renamed nothing."""
    key = f"device:{watch.own.id}"
    assert lost_after(watch, caplog, 2) == []
    watch.hub.clock.advance(watch.hub.config.device_online_seconds + 1)
    rename(watch, "device-silent")
    assert lost_after(watch, caplog, 2) == [key]
    assert colours(watch.hub)[key] == RED
    watch.desk.execute("UPDATE hub.device_presence SET last_heartbeat_at = %s", watch.now())
    rename(watch, "device-back")
    assert lost_after(watch, caplog, 2) == [key]
    assert colours(watch.hub)[key] != RED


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


def test_one_result_of_the_future_keeps_a_source_from_green(watch: Watch, network: Network) -> None:
    """The hub's clock was set back after one of the results: the others are good and older, but this one says nothing
    about now, on the page of the sources as well."""
    context, operator = context_of(watch.hub), admin(watch)
    env = add(operator)
    network(healthy)
    assert probe_pass(watch)
    for body in (host(watch), log_access(watch)):
        assert send(watch, env["token"], body).status_code == 200
    jobs.store_sources(context)
    assert lines(operator)["hub-env-a"]["colour"] == GREEN
    watch.desk.execute(
        "UPDATE hub.ops_report SET measured_at = measured_at + interval '30 s', stale_at = stale_at + interval '30 s'"
        " WHERE kind = 'host'"
    )
    jobs.store_sources(context)
    found = lines(operator)["hub-env-a"]
    assert (found["colour"], found["value"]) == (GREY, {"result": "host"})
    [source] = operator.browser.get(SOURCES_PATH).json()["sources"]
    assert {line["kind"] for line in source["items"] if line["colour"] != GREEN} == {"host"}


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
        assert [(line.kind, line.state) for line in alert_lines.items(found, watch.now)] == [("alerts", "ok")]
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
        ("evaluated_at = evaluated_at + interval '1 hour', stale_at = stale_at + interval '1 hour'", "unknown"),
        (None, "not_judged"),
    ],
    ids=["ended", "of-the-future", "no-row"],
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
