"""U-HUB-alerts, the job and the route against a real PostgreSQL (ADR-4754): `alerts.evaluate` stores one row per rule
and series, tells the platform's admins of every evaluation and of a change only when there is one, keeps the values of
a window and removes them after it, and stores nothing when it fails; `alerts.connections` judges a connection with the
event of its change; `GET /v1/platform/alerts` gives the stored rows to
platform admins alone."""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub import signals
from agent_hub.alerts import evaluate as judge
from agent_hub.alerts import inputs, jobs, rules
from agent_hub.alerts import signals as subscribers
from agent_hub.alerts.evaluate import STALE_SECONDS
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.monitoring.read import STALE_SECONDS as SAMPLE_SECONDS
from agent_hub.ops import ALERTS_JOB, SPACING_SECONDS
from agent_hub.ops import alerts as shown
from agent_hub.storage import textfile
from agent_hub.stream import publish
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_stream import MEMORY
from tests.platform.hub.orgs.support import Actor, new_id

ROUTE = "/v1/platform/alerts"
USED = "agent_hub_data_volume_used_ratio"
VOLUME = "agent-hub-data-volume-critical"
FAILING = "agent-hub-device-start-failing"
DISCONNECTED = rules.DISCONNECTED.id


def context(watch: Watch, directory: Path | None) -> Any:
    config = SimpleNamespace(textfile_dir=directory, device_online_seconds=watch.hub.config.device_online_seconds)
    return SimpleNamespace(pool=watch.hub.pool, clock=watch.hub.clock, config=config)


def figures(watch: Watch, *lines: str, age: float = 0) -> None:
    """The figures the job `storage.textfile` measured last, `age` seconds ago."""
    at = watch.now().timestamp() - age
    textfile.LATEST["text"] = "\n".join((*lines, f"agent_hub_textfile_timestamp_seconds {at}")) + "\n"


@contextmanager
def clocked(watch: Watch) -> Iterator[None]:
    """PostgreSQL's clock shows the time of the watch, as the clocks of the hub do; it is asked all the same."""
    real = inputs.clock

    def clock(connection: Any) -> datetime:
        assert real(connection).tzinfo is not None
        return watch.now()

    with mock.patch.object(inputs, "clock", clock):
        yield


def evaluate(watch: Watch, tmp_path: Path) -> bool:
    with clocked(watch):
        return jobs.run(context(watch, tmp_path))


def read(user: Actor) -> list[dict[str, Any]]:
    response = user.browser.get(ROUTE)
    assert response.status_code == 200, response.text
    return list(response.json()["alerts"])


def of(rows: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [row for row in rows if row["rule"] == name]


def frames(published: publish.MemoryPublisher) -> list[publish.Published]:
    return [item for item in published.items() if item.frame == jobs.FRAME]


def test_only_platform_admins_read_the_alerts(watch: Watch) -> None:
    assert watch.hub.anon.get(ROUTE).status_code == 401
    for user in (watch.admin, watch.member):
        response = user.browser.get(ROUTE)
        assert (response.status_code, response.json()["error"]) == (403, "forbidden")
    operator = admin(watch, "operator")
    inviter = admin(watch, "inviter")
    assert read(operator) == read(inviter) == []
    watch.fleet.platform.post({"type": "role_revoke", "subject": operator.id, "role": "operator"})
    assert operator.browser.get(ROUTE).status_code == 403
    watch.hub.flush_read_log()
    rows = watch.desk.rows("SELECT actor_id::text FROM hub.audit WHERE action = 'read.platform.alerts'")
    assert {actor for (actor,) in rows} >= {operator.id, inviter.id}


def test_the_list_has_every_rule_with_the_most_urgent_first(watch: Watch, tmp_path: Path) -> None:
    reader = admin(watch)
    device = watch.shared
    watch.desk.execute("UPDATE hub.device SET host_name = 'device-a' WHERE id = %s", device.id)
    figures(
        watch,
        f"{USED} 0.95",
        "# TYPE agent_hub_device_start_failures gauge",
        f'agent_hub_device_start_failures{{device="{device.id}"}} 3',
    )
    evaluate(watch, tmp_path)
    rows = read(reader)
    assert {row["rule"] for row in rows} == {rule.id for rule in rules.RULES}
    ranks = [("firing", "pending", "no_data", "ok").index(row["state"]) for row in rows]
    assert ranks == sorted(ranks)
    now = watch.now()
    [failing] = of(rows, FAILING)
    assert rows[0] == failing
    assert failing == {
        "rule": FAILING,
        "title": "Starts keep failing on a device",
        "severity": "warning",
        "component": "agent-platform",
        "operator": "gt",
        "threshold": 2,
        "for_seconds": 0,
        "labels": {"device": device.id},
        "device_name": "device-a",
        "state": "firing",
        "since": format_time(now),
        "value": 3,
        "reason": None,
        "evaluated_at": format_time(now),
        "stale_at": format_time(now + timedelta(seconds=STALE_SECONDS)),
    }
    [volume] = of(rows, VOLUME)
    assert (volume["state"], volume["labels"], volume["device_name"]) == ("pending", {"scope": "platform"}, None)
    for minute in range(1, 6):
        watch.hub.clock.advance(60)
        figures(watch, f"{USED} 0.95")
        evaluate(watch, tmp_path)
        [volume] = of(read(reader), VOLUME)
        assert volume["state"] == ("firing" if minute == 5 else "pending")
    assert read(reader)[0] == volume  # firing critical before all others
    assert [row["reason"] for row in of(read(reader), FAILING)] == [rules.NO_SERIES]
    # the ended series keeps its row, outside the list (E-66)
    kept = watch.desk.rows("SELECT listed FROM hub.alert_state WHERE rule = %s AND labels <> '{}'", FAILING)
    assert kept == [(False,)]


def test_every_period_in_which_a_rule_fired_is_kept(watch: Watch, tmp_path: Path) -> None:
    """Rule E-66: when a rule or a series fired and for how long stands nowhere but in its row, which the next state
    overwrites. A state before it fired is not kept, and no organization's export carries a period."""
    begun = []
    for failures in (3, 4, 0, 0, 5, 0):
        figures(
            watch,
            "# TYPE agent_hub_device_start_failures gauge",
            *([f'agent_hub_device_start_failures{{device="{watch.shared.id}"}} {failures}'] if failures else []),
            f"{USED} {0.95 if failures else 0.4}",  # pending only: its rule waits five minutes
        )
        evaluate(watch, tmp_path)
        if failures in (3, 5):
            begun.append(watch.now())
        watch.hub.clock.advance(60)
    kept = watch.desk.rows(
        "SELECT row_key, old_values ->> 'state', (old_values ->> 'since')::timestamptz, op, sel_kind"
        " FROM hub.row_history WHERE table_name = 'alert_state' ORDER BY 3, row_key -> 'labels'"
    )
    fired = [
        ({"rule": FAILING, "labels": labels}, "firing", since, "update", "none")
        for since in begun
        for labels in ({}, {"device": watch.shared.id})
    ]
    assert kept == fired


def test_nothing_is_evaluated_in_a_request_and_an_old_evaluation_names_its_end(watch: Watch, tmp_path: Path) -> None:
    reader = admin(watch)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    before = read(reader)
    watch.hub.clock.advance(STALE_SECONDS)
    assert read(reader) == before
    assert {row["stale_at"] for row in before} == {format_time(watch.now())}


def test_every_evaluation_reaches_the_admins_and_names_a_change_only_when_there_is_one(
    watch: Watch, tmp_path: Path, published: publish.MemoryPublisher
) -> None:
    operator, inviter = admin(watch, "operator"), admin(watch, "inviter")
    former = admin(watch, "operator")
    watch.fleet.platform.post({"type": "role_revoke", "subject": former.id, "role": "operator"})
    published.clear()
    for used, changed in ((0.4, True), (0.41, False), (0.95, True), (0.96, False), (0.4, True)):
        watch.desk.online(watch.shared)  # the platform device reports within `device_online_seconds` of each pass
        figures(watch, f"{USED} {used}")
        assert evaluate(watch, tmp_path) is changed, used
        sent = frames(published)
        published.clear()
        assert {(item.audience.kind, str(item.audience.id)) for item in sent} >= {
            ("user", operator.id),
            ("user", inviter.id),
        }
        assert former.id not in {str(item.audience.id) for item in sent}
        now = watch.now()
        for item in sent:
            assert dict(item.data) == {
                "evaluated_at": format_time(now),
                "stale_at": format_time(now + timedelta(seconds=STALE_SECONDS)),
                "changed": changed,
            }
        watch.hub.clock.advance(60)
    # a minute without a heartbeat of the device: its connection counts as lost, and that is a change of the list
    figures(watch, f"{USED} 0.4")
    assert evaluate(watch, tmp_path) is True
    sent = frames(published)
    assert sent != []
    assert all(dict(item.data)["changed"] for item in sent)


def test_the_same_inputs_change_no_row_and_a_silent_device_its_own_alone(watch: Watch, tmp_path: Path) -> None:
    """With the same figures and a device that reports, every row keeps its state, `since`, value and reason from pass
    to pass; a device without a heartbeat changes the rows of the rule about the connections and no other."""
    device = watch.shared
    stored = "SELECT rule, labels ->> 'device', state, listed, rank, since, value, reason FROM hub.alert_state"
    lines = (
        f"{USED} 0.95",
        "# TYPE agent_hub_device_start_failures gauge",
        f'agent_hub_device_start_failures{{device="{device.id}"}} 3.3',
    )
    found: list[set[tuple[Any, ...]]] = []
    for heartbeat in (True, True, True, False):
        if heartbeat:
            watch.desk.online(device)
        figures(watch, *lines)
        assert evaluate(watch, tmp_path) is (not found or not heartbeat)
        found.append(set(watch.desk.rows(stored)))
        watch.hub.clock.advance(60)
    assert found[0] == found[1] == found[2]
    assert {row[:4] for row in found[3] - found[2]} == {
        (DISCONNECTED, None, "pending", False),
        (DISCONNECTED, device.id, "pending", True),
    }


def test_figures_that_are_too_old_are_no_figures(watch: Watch, tmp_path: Path) -> None:
    reader = admin(watch)
    figures(watch, f"{USED} 0.4", age=inputs.FRESH_SECONDS)
    evaluate(watch, tmp_path)
    assert of(read(reader), VOLUME)[0]["state"] == "ok"
    figures(watch, f"{USED} 0.4", age=inputs.FRESH_SECONDS + 1)
    evaluate(watch, tmp_path)
    [volume] = of(read(reader), VOLUME)
    assert (volume["state"], volume["reason"]) == ("no_data", rules.FIGURES_OLD)
    textfile.LATEST.clear()
    evaluate(watch, tmp_path)
    assert of(read(reader), VOLUME)[0]["reason"] == rules.FIGURES_OLD


def test_a_pass_that_fails_stores_and_sends_nothing(
    watch: Watch, tmp_path: Path, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    before = watch.desk.rows("SELECT * FROM hub.alert_state ORDER BY rule, labels")
    published.clear()
    watch.hub.clock.advance(60)

    def fail(*_: Any) -> None:
        raise RuntimeError("the devices cannot be read")

    monkeypatch.setattr(inputs, "devices", fail)
    with pytest.raises(RuntimeError):
        evaluate(watch, tmp_path)
    assert watch.desk.rows("SELECT * FROM hub.alert_state ORDER BY rule, labels") == before
    assert frames(published) == []


def test_one_hub_process_evaluates_at_a_time(watch: Watch, tmp_path: Path, published: publish.MemoryPublisher) -> None:
    figures(watch, f"{USED} 0.4")
    published.clear()
    with transaction(watch.hub.pool) as other:
        other.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (jobs.EVALUATE_LOCK,))
        assert evaluate(watch, tmp_path) is False
    assert watch.desk.rows("SELECT count(*) FROM hub.alert_state") == [(0,)]
    assert frames(published) == []


def test_a_window_keeps_its_values_and_no_longer(watch: Watch, tmp_path: Path) -> None:
    reader = admin(watch)
    waits = 'agent_hub_github_quota_waits_total{identity="installation:1",resource="core",lane="write"}'
    name = "agent-hub-github-quota-wait"
    # two waits, then the hub restarts and counts one more: three in all, each an alert
    for value, state in ((0, "no_data"), (2, "firing"), (1, "firing"), (1, "firing")):
        figures(watch, f"{waits} {value}")
        evaluate(watch, tmp_path)
        assert [row["state"] for row in of(read(reader), name)] == [state]
        watch.hub.clock.advance(60)
    [kept] = [kept for kept in rules.KEPT if kept.metric == rules.QUOTA_WAITS]
    assert watch.desk.rows("SELECT count(*) FROM hub.alert_input") == [(4,)]
    watch.hub.clock.advance(kept.seconds + inputs.KEPT_MARGIN)
    figures(watch, f"{waits} 1")
    evaluate(watch, tmp_path)
    assert watch.desk.rows("SELECT count(*) FROM hub.alert_input") == [(1,)]
    # a second look at the same measurement keeps nothing twice
    evaluate(watch, tmp_path)
    assert watch.desk.rows("SELECT count(*) FROM hub.alert_input") == [(1,)]


def test_the_hub_measures_its_figures_itself_where_no_file_is_written(watch: Watch) -> None:
    """Without `AGENT_HUB_TEXTFILE_DIR` the pass measures with the function of the job `storage.textfile`."""
    reader = admin(watch)
    with clocked(watch):
        jobs.run(watch.hub)
    rows = read(reader)
    assert "agent_hub_database_bytes" in textfile.LATEST["text"]
    assert {row["state"] for row in of(rows, "agent-hub-database-per-task")} <= {"ok", "no_data"}
    assert [row["reason"] for row in of(rows, "agent-hub-database-growth")] == [rules.NO_HISTORY]
    assert [row["state"] for row in of(rows, FAILING)] == ["ok"]
    assert [row["state"] for row in of(rows, "agent-hub-restarts-unclean")] != []


def test_the_last_measurement_is_kept_when_the_file_cannot_be_written(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        textfile.write_atomic(tmp_path / "missing", "a 1\n")
    assert textfile.LATEST == {"text": "a 1\n"}


def test_the_devices_count_by_their_connection_and_their_fresh_samples(watch: Watch) -> None:
    hub, desk = watch.hub, watch.desk
    window = timedelta(seconds=hub.config.device_online_seconds)

    def devices() -> rules.Devices:
        with transaction(hub.pool) as connection:
            found = inputs.connections(inputs.presences(connection), watch.now(), window)
            return inputs.devices(connection, watch.now(), found)

    shared = watch.shared
    assert devices() == rules.Devices({shared.id: None}, {}, {})  # a device of an organization is not the platform's
    hub.clock.advance(1)
    never, _ = watch.fleet.platform_device()
    begun = watch.now()
    hub.clock.advance(1)
    reconnect(watch)
    assert devices().connected == {shared.id: None, never.id: begun}
    desk.execute("UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s", watch.now(), shared.id)
    assert devices().connected[shared.id] == watch.now()
    desk.execute("UPDATE hub.device_presence SET disconnected_at = NULL WHERE device_id = %s", shared.id)
    silent = watch.now() + window
    hub.clock.advance(window.total_seconds() + 1)
    assert devices().connected[shared.id] == silent
    desk.execute("UPDATE hub.device SET state = 'decertified' WHERE id = %s", never.id)
    assert set(devices().connected) == {shared.id}

    watch.sample("device", shared.id, shared)
    # `hub.vm` has no state `broken`: a VM set aside after a failed restart names it in its sample alone
    broken, running = watch.vm(shared, None), watch.vm(shared, None)
    watch.sample("vm", broken, shared, state="broken")
    watch.sample("vm", running, shared, memory={**MEMORY, "mem_alarms": ["oom"]})
    work = "wvm-0a1b2c3d"
    _, session = watch.session(shared, watch.mine.default_wg)
    watch.sample("workvm", work, shared, session=session, memory={**MEMORY, "mem_alarms": []})
    found = devices()
    assert found.set_aside == {shared.id: 1}
    assert found.memory == {(shared.id, running, "agent"): True, (shared.id, work, "work"): False}
    hub.clock.advance(SAMPLE_SECONDS)  # a device that no longer reports proves nothing
    found = devices()
    assert (found.set_aside, found.memory) == ({}, {})


def test_a_vm_set_aside_after_a_failed_restart_fires_by_its_sample(watch: Watch, tmp_path: Path) -> None:
    """The runner counts its metric `agent_runner_device_vms_broken` and names the state `broken` in the samples from
    the same VMs, so the hub judges `agent-runner-vm-broken` with an equal input though `hub.vm` has no such state."""
    reader, device = admin(watch), watch.shared
    vm = watch.vm(device, None)
    for state, expected in (("stopped", ("ok", {}, 0)), ("broken", ("firing", {"device": device.id}, 1))):
        watch.sample("device", device.id, device)
        watch.sample("vm", vm, device, state=state)
        evaluate(watch, tmp_path)
        [row] = of(read(reader), "agent-runner-vm-broken")
        assert (row["state"], row["labels"], row["value"]) == expected
        watch.hub.clock.advance(60)


def test_a_stopped_work_vm_fires_after_five_minutes_by_the_devices_capacity(watch: Watch, tmp_path: Path) -> None:
    """ADR-5898 section 2: the count of a device's heartbeat is judged while the device reports samples; a runner that
    reports no count, or a device that went silent, proves nothing and is never shown as in order."""
    reader, device = admin(watch), watch.shared
    name = "agent-runner-workvm-stopped"

    def judged(count: int | None) -> dict[str, Any]:
        capacity = {"vm_memory_budget_mib": 1, "vm_memory_used_mib": 0, "pool_ready": 0}
        if count is not None:
            capacity["work_vms_stopped"] = count
        watch.desk.execute("UPDATE hub.device SET capacity = %s WHERE id = %s", Jsonb(capacity), device.id)
        watch.sample("device", device.id, device)
        evaluate(watch, tmp_path)
        [row] = of(read(reader), name)
        watch.hub.clock.advance(60)
        return row

    assert (judged(None)["state"], judged(None)["reason"]) == ("no_data", rules.NO_SERIES)
    assert [(row["state"], row["value"]) for row in [judged(0)]] == [("ok", 0)]
    rows = [judged(2) for _ in range(6)]
    assert [row["state"] for row in rows] == ["pending"] * 5 + ["firing"]
    assert (rows[-1]["labels"], rows[-1]["value"], rows[-1]["severity"]) == ({"device": device.id}, 2, "warning")
    assert judged(0)["state"] == "ok"
    watch.hub.clock.advance(SAMPLE_SECONDS)
    evaluate(watch, tmp_path)
    [row] = of(read(reader), name)
    assert (row["state"], row["reason"]) == ("no_data", rules.NO_SERIES)


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """After how many seconds the job `alerts.connections` was woken, per wake. The only other job the alerts wake is
    the one of the operations page, at once (`tests/platform/hub/ops/test_ops_jobs.py` says when)."""
    found: list[float] = []

    def wake(name: str, after: float = 0.0) -> bool:
        if name == jobs.CONNECTIONS:
            found.append(after)
        else:
            assert (name, after) == (ALERTS_JOB, 0.0)
        return True

    monkeypatch.setattr(jobs, "wake", wake)
    monkeypatch.setattr(subscribers, "wake", wake)
    return found


def connections(watch: Watch, tmp_path: Path) -> bool:
    with clocked(watch):
        return jobs.run_connections(context(watch, tmp_path))


def test_a_lost_connection_is_judged_with_its_event(
    watch: Watch, tmp_path: Path, published: publish.MemoryPublisher, woken: list[float]
) -> None:
    """KONZEPT E-105: the pass the event begins judges the rule about the connections alone, tells the admins of a
    change only, and comes back at the moment a pending one fires; it never claims that the other rules were
    evaluated."""
    reader, device = admin(watch), watch.shared
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    begun = watch.now()
    assert [row["state"] for row in of(read(reader), DISCONNECTED)] == ["ok"]
    published.clear()

    def told() -> dict[str, Any]:
        [sent] = [dict(item.data) for item in frames(published) if str(item.audience.id) == reader.id]
        published.clear()
        return sent

    watch.hub.clock.advance(10)
    watch.desk.offline(device)
    assert connections(watch, tmp_path) is True
    lost = watch.now()
    [row] = of(read(reader), DISCONNECTED)
    assert (row["state"], row["labels"], row["since"]) == ("pending", {"device": device.id}, format_time(lost))
    assert of(read(reader), VOLUME)[0]["evaluated_at"] == format_time(begun)
    assert told() == {
        "evaluated_at": format_time(begun),
        "stale_at": format_time(begun + timedelta(seconds=STALE_SECONDS)),
        "changed": True,
    }
    assert connections(watch, tmp_path) is False  # the same again
    assert frames(published) == []

    for _ in range(9):
        assert woken == []  # not due before the next whole passes
        watch.hub.clock.advance(60)
        figures(watch, f"{USED} 0.4")
        assert evaluate(watch, tmp_path) is False
    assert woken == [pytest.approx(60, abs=0.1)]
    published.clear()
    watch.hub.clock.advance(60)
    assert connections(watch, tmp_path) is True
    [row] = of(read(reader), DISCONNECTED)
    assert (row["state"], row["since"]) == ("firing", format_time(watch.now()))
    assert told()["evaluated_at"] == format_time(watch.now() - timedelta(seconds=60))

    watch.hub.clock.advance(1)
    watch.desk.online(device)
    assert connections(watch, tmp_path) is True
    [row] = of(read(reader), DISCONNECTED)
    assert (row["state"], row["labels"]) == ("ok", {})


def test_the_events_of_a_connection_wake_its_job(woken: list[float]) -> None:
    names = ("device.presence", "device.certified", "device.retired", "device.decertified")
    for name in names:
        assert subscribers.on_connection in signals.subscribers()[name]
    subscribers.on_connection(names[0], {})
    assert woken == [0.0]
    [job] = [job for job in jobs.JOBS if job.wakeable]
    assert job.name == jobs.CONNECTIONS
    # many devices that reconnect together are few passes and frames (`Job.spacing_seconds`), and a change still reaches
    # the operations page in under a second, also when the whole pass holds the rows
    assert job.spacing_seconds == jobs.CONNECTIONS_SPACING_SECONDS >= 0.2
    assert job.spacing_seconds + max(jobs.BUSY_SECONDS, job.spacing_seconds) + SPACING_SECONDS < 1


def test_an_event_during_a_whole_pass_is_judged_right_after_it(
    watch: Watch, tmp_path: Path, woken: list[float]
) -> None:
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    watch.desk.offline(watch.shared)
    with transaction(watch.hub.pool) as other:
        other.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (jobs.ROWS_LOCK,))
        assert connections(watch, tmp_path) is False
    assert woken == [jobs.BUSY_SECONDS]
    assert connections(watch, tmp_path) is True


def test_the_whole_pass_logs_a_connection_change_no_event_told(
    watch: Watch, tmp_path: Path, woken: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    device = watch.shared
    settles = jobs.SETTLES.total_seconds()

    def missed(after: float) -> list[str]:
        """What a whole pass so many seconds later logs."""
        watch.hub.clock.advance(after)
        figures(watch, f"{USED} 0.4")
        caplog.clear()
        evaluate(watch, tmp_path)
        return [item.getMessage() for item in caplog.records if jobs.MISSED_METRIC in item.getMessage()]

    assert missed(0) == []
    watch.desk.offline(device)
    assert missed(settles - 1) == []  # the event path may still be at it
    watch.desk.online(device)
    [line] = missed(settles)
    assert device.id in line
    assert missed(1) == []
    watch.desk.offline(device)
    assert len(missed(settles)) == 1
    # a device that left while its connection was lost
    left = "UPDATE hub.device SET state = 'decertified', updated_at = %s WHERE id = %s"
    watch.desk.execute(left, watch.now(), device.id)
    [line] = missed(settles)
    assert device.id in line
    # one that never connected has no presence row: neither its certification nor its removal is silent
    never, _ = watch.fleet.platform_device()
    assert watch.desk.rows("SELECT 1 FROM hub.device_presence WHERE device_id = %s", never.id) == []
    [line] = missed(settles)
    assert never.id in line
    gone = (
        "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'broken'"
        " WHERE id = %s"
    )
    watch.desk.execute(gone, watch.now(), watch.admin.id, never.id)
    [line] = missed(settles)
    assert never.id in line
    assert missed(settles) == []


def fired(watch: Watch, tmp_path: Path) -> Any:
    """The shared device is lost and its rule fires, as a whole pass a minute ago stored it; since when."""
    watch.desk.offline(watch.shared)
    watch.hub.clock.advance(rules.DISCONNECTED.for_seconds)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    since = watch.now()
    assert own_rows(watch)[watch.shared.id] == ("firing", True, since)
    watch.hub.clock.advance(60)
    return since


def own_rows(watch: Watch) -> dict[str | None, tuple[Any, ...]]:
    """State, `listed` and since of the rows of the rule about the connections, by the device (None: the rule's)."""
    stored = "SELECT labels ->> 'device', state, listed, since FROM hub.alert_state WHERE rule = %s"
    return {row[0]: tuple(row[1:]) for row in watch.desk.rows(stored, DISCONNECTED)}


def periods(watch: Watch, device: Actor | None = None) -> list[Any]:
    """The begin of each kept period in which the row of the device, by default the shared one, fired."""
    found = kept(watch, device)
    assert {state for state, _, _ in found} <= {"firing"}
    return [since for _, since, _ in found]


def kept(watch: Watch, device: Actor | None = None) -> list[tuple[Any, ...]]:
    """State, begin and end of each row the history keeps of the device, by default the shared one."""
    query = (
        "SELECT old_values ->> 'state', (old_values ->> 'since')::timestamptz, changed_at FROM hub.row_history"
        " WHERE table_name = 'alert_state' AND row_key -> 'labels' ->> 'device' = %s ORDER BY changed_at"
    )
    return [tuple(row) for row in watch.desk.rows(query, (device or watch.shared).id)]


def reconnect(watch: Watch, ago: float = 0, device: Actor | None = None) -> None:
    """A new connection of the device, by default the shared one, stamped `ago` seconds ago."""
    at, device = watch.now() - timedelta(seconds=ago), device or watch.shared
    watch.desk.online(device)
    begins = "UPDATE hub.device_presence SET connected_at = %s, last_heartbeat_at = %s WHERE device_id = %s"
    watch.desk.execute(begins, at, at, device.id)


def test_a_whole_pass_of_the_release_before_never_overwrites_a_recovery(
    watch: Watch, tmp_path: Path, woken: list[float]
) -> None:
    """A hub of the release before takes `EVALUATE_LOCK` alone. While its pass runs the short one stores nothing, so the
    recovery it did not see is stored after it, and the firing period is kept once."""
    since = fired(watch, tmp_path)
    woken.clear()
    with transaction(watch.hub.pool) as old:
        old.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (jobs.EVALUATE_LOCK,))
        before = judge.load(old)
        connections_before = {watch.shared.id: since - timedelta(seconds=rules.DISCONNECTED.for_seconds)}
        found = inputs.read(old, watch.now(), context(watch, tmp_path).config, connections_before)
        reconnect(watch)
        assert connections(watch, tmp_path) is False
        assert woken == [jobs.BUSY_SECONDS]
        judge.store(old, judge.evaluate(rules.RULES, found, before, watch.now()), before)
    assert own_rows(watch)[watch.shared.id] == ("firing", True, since)
    assert connections(watch, tmp_path) is True
    assert own_rows(watch)[watch.shared.id][:2] == ("ok", False)
    assert periods(watch) == [since]


@pytest.mark.parametrize("whole", [False, True])
def test_a_device_that_connects_and_is_lost_before_one_pass_ends_its_period(
    watch: Watch, tmp_path: Path, woken: list[float], whole: bool, caplog: pytest.LogCaptureFixture
) -> None:
    begin = fired(watch, tmp_path)
    judged = evaluate if whole else connections
    reconnect(watch)
    watch.hub.clock.advance(1)
    watch.desk.offline(watch.shared)
    lost = watch.now()
    watch.hub.clock.advance(jobs.SETTLES.total_seconds())
    figures(watch, f"{USED} 0.4")
    assert judged(watch, tmp_path) is True
    assert own_rows(watch) == {None: ("pending", False, watch.now()), watch.shared.id: ("pending", True, lost)}
    assert periods(watch) == [begin]
    assert told_as_missed(caplog) == set()  # it was lost before and is lost now: what was between is not claimed
    assert judged(watch, tmp_path) is False  # the same connection ends nothing twice

    # a pending violation starts anew as well
    watch.hub.clock.advance(60)
    reconnect(watch)
    watch.desk.offline(watch.shared)
    lost = watch.now()
    watch.hub.clock.advance(1)
    assert judged(watch, tmp_path) is True
    assert own_rows(watch)[watch.shared.id] == ("pending", True, lost)
    assert periods(watch) == [begin]


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_a_reconnect_in_the_middle_of_a_pass_begins_no_second_loss(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The transaction sees what is committed between two of its statements: a connection that begins right after the
    pass read the connections belongs to the next pass as a whole."""
    begin = fired(watch, tmp_path)
    real = psycopg.Connection.execute
    connects = [watch]

    def execute(self: Any, query: Any, params: Any = None, **options: Any) -> Any:
        found = real(self, query, params, **options)
        if connects and "hub.device_presence" in str(query):
            reconnect(connects.pop())
        return found

    figures(watch, f"{USED} 0.4")
    monkeypatch.setattr(psycopg.Connection, "execute", execute)
    assert judged(watch, tmp_path) is False
    assert connects == []
    assert own_rows(watch)[watch.shared.id] == ("firing", True, begin)
    assert judged(watch, tmp_path) is True
    assert own_rows(watch)[watch.shared.id] == ("ok", False, watch.now())
    assert own_rows(watch)[None][:2] == ("ok", True)
    assert periods(watch) == [begin]


@pytest.mark.parametrize("pass_of", [jobs.run, jobs.run_connections])
def test_a_loss_between_the_time_of_a_pass_and_its_read_begins_once(
    watch: Watch, tmp_path: Path, woken: list[float], pass_of: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loss stamped after the time of a pass, but committed before its read, belongs to that pass and begins once."""
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    found = context(watch, tmp_path)

    def clock(_: Any) -> Any:
        now = watch.now()
        watch.hub.clock.advance(0.001)
        watch.desk.offline(watch.shared)
        return now

    monkeypatch.setattr(inputs, "clock", clock)
    begin = watch.now() + timedelta(milliseconds=1)
    assert pass_of(found) is True
    monkeypatch.setattr(inputs, "clock", lambda _: watch.now())
    assert own_rows(watch)[watch.shared.id] == ("pending", True, begin)
    watch.hub.clock.advance(1)
    assert pass_of(found) is False
    assert own_rows(watch)[watch.shared.id] == ("pending", True, begin)


Steps = tuple[tuple[str, float], ...]
"""What happens to a device, one after the other, each a millisecond later: its connection begins or ends, it sends a
heartbeat, leaves or is certified again; with how long before its commit the change was stamped."""
BEGIN, END, BEAT, LEAVE, CERTIFY = ("begin", 0.0), ("end", 0.0), ("beat", 0.0), ("leave", 0.0), ("certify", 0.0)
LATE_BEGIN, LATE_END, OLD_BEAT = ("begin", 0.7), ("end", 0.4), ("beat", 45.0)
KNOWN, LOST, SILENT, HEARD = (("pending", name) for name in ("before", "end", "silent", "beat"))
CERTIFIED = ("pending", "certify")
FIRING, FIRES_NOW = ("firing", "before"), ("firing", "pass")
OK = ("ok", "")
# The table of ADR-4754: the state before the pass; what is committed after the time of the pass and before its read;
# what is committed after the read, before the pass stores anything; the row after the pass; the row after the next one;
# the begin of the firing periods that are kept then. A row is named by the state and by what it began with.
ORDERS: dict[str, tuple[str, Steps, Steps, tuple[str, str], tuple[str, str], list[str]]] = {
    "a heartbeat just in time": ("nearly silent", (), (BEAT,), OK, OK, []),
    "a heartbeat too late": ("silent", (), (BEAT,), SILENT, OK, []),
    "a silent connection is ended": ("silent", (), (END,), SILENT, SILENT, []),
    "silent, heard and ended": ("silent", (), (BEAT, END), SILENT, LOST, []),
    "silent, back and lost": ("silent", (), (BEGIN, END), SILENT, LOST, []),
    "silent, an old heartbeat committed late": ("long silent", (), (OLD_BEAT,), SILENT, HEARD, []),
    "silent, heard before the read": ("silent", (BEAT,), (), OK, OK, []),
    "silent, back before the read": ("silent", (BEGIN,), (), OK, OK, []),
    "silent, ended before the read": ("silent", (END,), (), SILENT, SILENT, []),
    "connected, leaves before the read": ("connected", (LEAVE,), (), OK, OK, []),
    "connected, leaves after the read": ("connected", (), (LEAVE,), OK, OK, []),
    "a loss before the read": ("connected", (END,), (), LOST, LOST, []),
    "a loss after the read": ("connected", (), (END,), OK, LOST, []),
    "a loss committed late": ("connected", (), (LATE_END,), OK, LOST, []),
    "lost and back before the read": ("connected", (END, BEGIN), (), OK, OK, []),
    "lost and back around the read": ("connected", (END,), (BEGIN,), LOST, OK, []),
    "lost and back after the read": ("connected", (), (END, BEGIN), OK, OK, []),
    "lost, back and lost around the read": ("connected", (END,), (BEGIN, END), LOST, LOST, []),
    "waiting": ("waiting", (), (), KNOWN, KNOWN, []),
    "waiting, back after the read": ("waiting", (), (BEGIN,), KNOWN, OK, []),
    "waiting, back and lost after the read": ("waiting", (), (BEGIN, END), KNOWN, LOST, []),
    "waiting, back before the read": ("waiting", (BEGIN,), (), OK, OK, []),
    "waiting, back and lost before the read": ("waiting", (BEGIN, END), (), LOST, LOST, []),
    "waiting, leaves": ("waiting", (LEAVE,), (), OK, OK, []),
    "waiting, leaves after the read": ("waiting", (), (LEAVE,), KNOWN, OK, []),
    "firing, back before the read": ("firing", (BEGIN,), (), OK, OK, ["before"]),
    "firing, back after the read": ("firing", (), (BEGIN,), FIRING, OK, ["before"]),
    "firing, back committed late": ("firing", (), (LATE_BEGIN,), FIRING, OK, ["before"]),
    "firing, back and lost before the read": ("firing", (BEGIN, END), (), LOST, LOST, ["before"]),
    "firing, back and lost around the read": ("firing", (BEGIN,), (END,), OK, LOST, ["before"]),
    "firing, back and lost after the read": ("firing", (), (BEGIN, END), FIRING, LOST, ["before"]),
    "firing, back and lost committed late": ("firing", (), (LATE_BEGIN, LATE_END), FIRING, LOST, ["before"]),
    "firing, back, lost and back around the read": ("firing", (BEGIN, END), (BEGIN,), LOST, OK, ["before"]),
    "firing, back and lost long before the read": ("replaced", (), (), FIRES_NOW, FIRES_NOW, ["before"]),
    "firing, leaves before the read": ("firing", (LEAVE,), (), OK, OK, ["before"]),
    "firing, leaves after the read": ("firing", (), (LEAVE,), FIRING, OK, ["before"]),
    "firing, leaves and is certified again": (
        "firing",
        (LEAVE, CERTIFY),
        (),
        CERTIFIED,
        CERTIFIED,
        ["before"],
    ),
    "firing and silent, ended": ("firing and silent", (END,), (), FIRING, FIRING, []),
    "firing and silent, heard before the read": ("firing and silent", (BEAT,), (), OK, OK, ["before"]),
    "firing and silent, heard": ("firing and silent", (), (BEAT,), FIRING, OK, ["before"]),
    "firing and silent, heard and ended": ("firing and silent", (), (BEAT, END), FIRING, LOST, ["before"]),
    "due": ("due", (), (), FIRES_NOW, FIRES_NOW, []),
    "due, back before the read": ("due", (BEGIN,), (), OK, OK, []),
    "due, back after the read": ("due", (), (BEGIN,), FIRES_NOW, OK, ["pass"]),
    "due, back and lost before the read": ("due", (BEGIN, END), (), LOST, LOST, []),
    "due, back and lost around the read": ("due", (BEGIN,), (END,), OK, LOST, []),
    "due, back and lost after the read": ("due", (), (BEGIN, END), FIRES_NOW, LOST, ["pass"]),
    "due, back and lost committed late": ("due", (), (LATE_BEGIN, LATE_END), FIRES_NOW, LOST, ["pass"]),
    "never connected, due": ("due, never connected", (), (), FIRES_NOW, FIRES_NOW, []),
    "never connected, connects": ("due, never connected", (BEGIN,), (), OK, OK, []),
    "never connected, connected and lost late": (
        "due, never connected",
        (),
        (LATE_BEGIN, LATE_END),
        FIRES_NOW,
        LOST,
        ["pass"],
    ),
    "certified again before the read": ("gone", (CERTIFY,), (), CERTIFIED, CERTIFIED, []),
    "certified again after the read": ("gone", (), (CERTIFY,), OK, CERTIFIED, []),
    "no pass for longer than the rule waits": ("unseen", (), (), FIRES_NOW, FIRES_NOW, []),
}


def change(watch: Watch, device: Actor, steps: Steps, named: dict[Any, str]) -> None:
    """Commit these steps one by one; each names the time a loss begins with by it."""
    for what, ago in steps:
        watch.hub.clock.advance(0.001)
        at = watch.now() - timedelta(seconds=ago)
        named[at] = what
        if what == "begin":
            reconnect(watch, ago, device)
        elif what == "leave":
            leave(watch, device.id)
        elif what == "certify":
            certified = "UPDATE hub.device SET state = 'active', enrolled_at = %s, certified_seq = NULL WHERE id = %s"
            watch.desk.execute(certified, at, device.id)
        else:
            named[at + timedelta(seconds=watch.hub.config.device_online_seconds)] = what
            column = "disconnected_at" if what == "end" else "last_heartbeat_at"
            query = f"UPDATE hub.device_presence SET {column} = %s WHERE device_id = %s AND disconnected_at IS NULL"
            watch.desk.execute(query, at, device.id)


def around_the_read(
    watch: Watch,
    patch: pytest.MonkeyPatch,
    device: Actor,
    *,
    before: Steps = (),
    after: Steps = (),
    named: dict[Any, str] | None = None,
) -> None:
    """The next read of the presences has these changes right before and right after it, each committed by itself."""
    steps, real, names = [before, after], inputs.presences, {} if named is None else named

    def presences(connection: Any) -> Any:
        change(watch, device, steps.pop(0) if steps else (), names)
        found = real(connection)
        change(watch, device, steps.pop(0) if steps else (), names)
        return found

    patch.setattr(inputs, "presences", presences)


STARTS: dict[str, tuple[str | float, ...]] = {
    "connected": (1, "pass", 1),
    "nearly silent": (29.9995,),
    "silent": (30,),
    "long silent": (60,),
    "waiting": (1, "end", "pass", 1),
    "firing": (1, "end", 600, "pass", 1),
    "replaced": (1, "end", 600, "pass", 1, "late", 600),
    "firing and silent": (630, "pass", 1),
    "due": (1, "end", 598, "pass", 2),
    "due, never connected": (599, "pass", 1),
    "gone": (1, "end", "leave", "pass", 1),
    "unseen": (1, "end", 661),
}
"""How a connected device comes into the state a row of `ORDERS` begins with: seconds that go by, a pass, and what
happens to it. `late`: it connected and was lost before its firing period began, and both are committed only now."""


def begin_as(watch: Watch, tmp_path: Path, judged: Any, start: str) -> tuple[Actor, dict[Any, str]]:
    """A device in the state `start`, the shared one or one that never connected, and the names of the times it has."""
    assert (watch.hub.config.device_online_seconds, rules.DISCONNECTED.for_seconds) == (30, 600)
    device = watch.shared
    watch.desk.execute("UPDATE hub.device SET state = 'active' WHERE id = %s", device.id)
    if start == "due, never connected":
        device, _ = watch.fleet.platform_device()
    else:
        reconnect(watch)
    figures(watch, f"{USED} 0.4")
    judged(watch, tmp_path)
    names: dict[Any, str] = {watch.now() + timedelta(seconds=30): "silent"}
    ended = "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s"
    for step in STARTS[start]:
        if isinstance(step, int | float):
            watch.hub.clock.advance(step)
        elif step == "pass":
            judged(watch, tmp_path)
        elif step == "end":
            watch.desk.offline(device)
        elif step == "leave":
            leave(watch, device.id)
        else:
            reconnect(watch, ago=1.7)
            watch.desk.execute(ended, watch.now() - timedelta(seconds=1.4), device.id)
    stored = own_rows(watch).get(device.id)
    if stored is not None and stored[1]:
        names[stored[2]] = "before"
    return device, names


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_every_order_of_a_change_and_a_pass(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The table of ADR-4754, row by row: what is committed before the read of a pass belongs to it, what is committed
    later to the next one, whatever its stamp, and the state follows from the begin of the loss alone."""
    # the history dates by the real clock: with that of the test ahead of it, a pass has the later time of the two
    watch.hub.clock.advance((datetime.now(UTC) - watch.now()).total_seconds() + 86400)
    found = {}
    for name, (start, before, after, *_) in ORDERS.items():
        device, named = begin_as(watch, tmp_path, judged, start)
        known = len(periods(watch, device))
        rows = []
        for moment in ("pass", "next"):
            named.setdefault(watch.now(), moment)
            with monkeypatch.context() as patch:
                steps = (before, after) if moment == "pass" else ((), ())
                around_the_read(watch, patch, device, before=steps[0], after=steps[1], named=named)
                judged(watch, tmp_path)
            state, listed, since = own_rows(watch).get(device.id, ("ok", False, None))
            rows.append(OK if not listed else (state, named.get(since, str(since))))
            watch.hub.clock.advance(1)
        found[name] = (*rows, [named.get(since, str(since)) for since in periods(watch, device)[known:]])
    assert found == {name: tuple(order[3:]) for name, order in ORDERS.items()}


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_a_device_certified_again_waits_from_that_certification(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any
) -> None:
    """Its last connection ended long ago, and the platform log certifies it without a new enrollment: the time is that
    of the log entry its certification names."""
    watch.desk.offline(watch.shared)
    watch.fleet.platform.post({"type": "device_decertify", "device": watch.shared.id})
    watch.hub.clock.advance(2 * rules.DISCONNECTED.for_seconds)
    figures(watch, f"{USED} 0.4")
    judged(watch, tmp_path)
    watch.fleet.certify(watch.shared, watch.fleet.platform_invite())
    begin = watch.now()
    watch.hub.clock.advance(1)
    assert judged(watch, tmp_path) is True
    assert own_rows(watch)[watch.shared.id] == ("pending", True, begin)


def test_an_old_heartbeat_moves_the_begin_of_a_loss_nobody_ended(
    watch: Watch, tmp_path: Path, woken: list[float]
) -> None:
    """A heartbeat stored after a pass with an older stamp says that the device was lost a moment later than that pass
    knew. The period goes on when it began ten minutes after the later begin or later. One that began earlier ends,
    also when the loss is ten minutes old by now, and the next one begins at its end."""
    window = timedelta(seconds=watch.hub.config.device_online_seconds)
    reconnect(watch)
    begin = watch.now() + window
    watch.hub.clock.advance(rules.DISCONNECTED.for_seconds + 60)
    assert connections(watch, tmp_path) is True
    fires = watch.now()
    heard = begin - window + timedelta(seconds=20)
    watch.desk.execute("UPDATE hub.device_presence SET last_heartbeat_at = %s", heard)
    watch.hub.clock.advance(1)
    assert connections(watch, tmp_path) is False
    assert own_rows(watch)[watch.shared.id] == ("firing", True, fires)
    assert periods(watch) == []
    watch.desk.execute("UPDATE hub.device_presence SET last_heartbeat_at = %s", heard + timedelta(seconds=41))
    watch.hub.clock.advance(60)
    assert connections(watch, tmp_path) is True
    [(state, since, end)] = kept(watch)
    assert (state, since) == ("firing", fires)
    assert own_rows(watch)[watch.shared.id] == ("firing", True, end)


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_two_periods_that_follow_each_other_have_one_boundary(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any
) -> None:
    """The history keeps the whole old period, and its end is the begin of the new one; the next passes keep that."""
    device, _ = begin_as(watch, tmp_path, judged, "replaced")
    fires = own_rows(watch)[device.id][2]
    assert judged(watch, tmp_path) is True
    [(state, since, end)] = kept(watch)
    assert (state, since) == ("firing", fires)
    assert own_rows(watch)[device.id] == ("firing", True, end)
    watch.hub.clock.advance(60)
    figures(watch, f"{USED} 0.4")
    judged(watch, tmp_path)
    assert own_rows(watch)[device.id] == ("firing", True, end)
    assert len(kept(watch)) == 1


def process(watch: Watch, tmp_path: Path, ahead: float) -> Any:
    """A hub process whose own clock is so many seconds ahead of PostgreSQL's; its passes read the real one."""
    found = context(watch, tmp_path)
    found.clock = lambda: datetime.now(UTC) + timedelta(seconds=ahead)
    return found


def lost_for(watch: Watch, seconds: float) -> None:
    """The newest connection of the shared device ended so many seconds ago, by PostgreSQL's clock."""
    begun = "UPDATE hub.device_presence SET (connected_at, last_heartbeat_at) = (t, t)"
    ago = " FROM (SELECT now() - make_interval(secs => %s) AS t) ended WHERE device_id = %s"
    watch.desk.execute(begun + ago, seconds, watch.shared.id)  # its trigger clears the end of the one before
    ended = "UPDATE hub.device_presence SET disconnected_at = last_heartbeat_at WHERE device_id = %s"
    watch.desk.execute(ended, watch.shared.id)


def reconnected(watch: Watch) -> None:
    """The shared device connects now, by PostgreSQL's clock."""
    back = "UPDATE hub.device_presence SET connected_at = now(), last_heartbeat_at = now(), disconnected_at = NULL"
    watch.desk.execute(back + " WHERE device_id = %s", watch.shared.id)


def database_time(watch: Watch) -> Any:
    return watch.desk.rows("SELECT clock_timestamp()")[0][0]


PASSES = [(jobs.run, jobs.run_connections), (jobs.run_connections, jobs.run)]


@pytest.mark.parametrize("passes", PASSES)
def test_the_clocks_of_two_hub_processes_decide_nothing(
    watch: Watch, tmp_path: Path, woken: list[float], passes: tuple[Any, Any]
) -> None:
    """Both jobs take PostgreSQL's time: a loss that is not due there fires for no process, and one that fires is not
    too short for the next. A begin of the loss that really moved still decides."""
    (first, second), fast, slow = passes, process(watch, tmp_path, 60), process(watch, tmp_path, -60)
    watch.desk.online(watch.shared)
    lost_for(watch, rules.DISCONNECTED.for_seconds - 50)
    first(fast)
    assert own_rows(watch)[watch.shared.id][0] == "pending"
    lost_for(watch, rules.DISCONNECTED.for_seconds)
    begun = database_time(watch)
    first(fast)
    row = own_rows(watch)[watch.shared.id]
    assert row[:2] == ("firing", True)
    assert begun <= row[2] <= database_time(watch)
    second(slow)
    assert (own_rows(watch)[watch.shared.id], kept(watch)) == (row, [])
    lost_for(watch, 1)
    second(slow)
    assert own_rows(watch)[watch.shared.id][:2] == ("pending", True)
    assert periods(watch) == [row[2]]


@pytest.mark.parametrize("passes", PASSES)
def test_the_history_keeps_both_boundaries_of_each_period_once(
    watch: Watch, tmp_path: Path, woken: list[float], passes: tuple[Any, Any]
) -> None:
    """By PostgreSQL's real clock: a period that takes the place of another begins at its end, further passes right
    after it keep nothing more, and after a recovery and the next loss the begin and the end of both are still there."""
    (first, second), fast, slow = passes, process(watch, tmp_path, 60), process(watch, tmp_path, -60)
    device, due = watch.shared.id, rules.DISCONNECTED.for_seconds
    watch.desk.online(watch.shared)
    lost_for(watch, due)
    first(fast)
    begin = own_rows(watch)[device][2]
    lost_for(watch, due)
    second(slow)
    [replaced] = kept(watch)
    assert replaced[:2] == ("firing", begin)
    assert begin < replaced[2]
    for _ in range(3):
        first(fast)
        second(slow)
        assert (own_rows(watch)[device], kept(watch)) == (("firing", True, replaced[2]), [replaced])

    reconnected(watch)
    second(slow)
    assert own_rows(watch)[device][:2] == ("ok", False)
    lost_for(watch, due)
    first(fast)
    again = own_rows(watch)[device]
    assert again[:2] == ("firing", True)
    _, recovered = history = kept(watch)
    assert history == [replaced, ("firing", replaced[2], recovered[2])]
    assert all(one < other for one, other in pairwise([begin, replaced[2], recovered[2], again[2]]))


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_a_loss_that_begins_when_the_period_before_did_keeps_that_begin(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any
) -> None:
    """The hub's clock is a little behind: the next loss is stamped with the very time the period began at, so of the
    stored row only the state changes. The history has both boundaries, also after that row is overwritten."""
    begin = fired(watch, tmp_path)
    reconnect(watch, ago=61)
    ended = "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s"
    watch.desk.execute(ended, begin, watch.shared.id)
    figures(watch, f"{USED} 0.4")
    assert judged(watch, tmp_path) is True
    assert own_rows(watch)[watch.shared.id] == ("pending", True, begin)
    reconnect(watch)
    assert judged(watch, tmp_path) is True
    [(state, since, _)] = kept(watch)
    assert (state, since) == ("firing", begin)


@pytest.mark.parametrize("pass_of", [jobs.run, jobs.run_connections])
def test_an_alert_fired_by_a_clock_ahead_stays_while_its_loss_gets_due(
    watch: Watch, tmp_path: Path, woken: list[float], pass_of: Any
) -> None:
    """The release before fired it, and by PostgreSQL's clock its loss is not due yet. No pass goes back behind the
    times that row has: before and after that moment the alert is the same one, also on the operations page."""
    device = lost_as_the_release_before_has_it(watch, tmp_path, pass_of, due_in=3, begun_in=3.5, seen_in=3.5)
    due, row, seen = database_time(watch) + timedelta(seconds=3), own_rows(watch)[device], evaluated(watch)
    for after in (False, True):
        if after:
            time.sleep(max(0.0, (due - database_time(watch)).total_seconds()))
        pass_of(context(watch, tmp_path))
        assert (own_rows(watch)[device], kept(watch)) == (row, [])
        assert evaluated(watch) >= seen
        with watch.hub.pool.connection() as connection:
            items = shown.items(connection, database_time(watch))
        alert = (rules.DISCONNECTED.title, shown.COLOURS[rules.DISCONNECTED.severity])
        assert [(item.name, item.colour) for item in items if item.ref == DISCONNECTED] == [alert]


@pytest.mark.parametrize("pass_of", [jobs.run, jobs.run_connections])
def test_a_period_begun_by_a_clock_ahead_never_ends_before_it_begins(
    watch: Watch, tmp_path: Path, woken: list[float], pass_of: Any
) -> None:
    """The device is back before PostgreSQL's clock is where the period began: it ends at its begin."""
    device = lost_as_the_release_before_has_it(watch, tmp_path, pass_of, due_in=5, begun_in=6)
    reconnected(watch)
    begin = own_rows(watch)[device][2]
    for _ in range(3):
        pass_of(context(watch, tmp_path))
        assert own_rows(watch)[device] == ("ok", False, begin)
        assert kept(watch) == [("firing", begin, begin)]


@pytest.mark.parametrize("pass_of", [jobs.run, jobs.run_connections])
@pytest.mark.parametrize(
    "times", [{"due_in": -5, "begun_in": -6}, {"due_in": 20, "begun_in": -1, "seen_in": 30}], ids=["due", "clock-ahead"]
)
def test_a_period_of_the_release_before_is_split_once_at_most(
    watch: Watch, tmp_path: Path, woken: list[float], pass_of: Any, times: dict[str, float]
) -> None:
    """The accepted limit: that release can begin a period a little before the loss is due by its stored times. The
    first pass then begins it anew, and the device stays listed as firing; no later pass does so, also while
    PostgreSQL's clock is behind the time that row was evaluated at."""
    device = lost_as_the_release_before_has_it(watch, tmp_path, pass_of, **times)
    begin, seen = own_rows(watch)[device][2], evaluated(watch)
    for _ in range(3):
        pass_of(context(watch, tmp_path))
        [(state, since, end)] = kept(watch)
        assert (state, since) == ("firing", begin)
        assert own_rows(watch)[device] == ("firing", True, max(end, seen))


@pytest.mark.parametrize("judged", [evaluate, connections])
@pytest.mark.parametrize("certified", [0.5, 5.0, 60.0])
def test_a_period_of_the_release_before_waits_until_its_loss_is_due(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any, certified: float
) -> None:
    """The accepted limit: that release fired 600.1 s after the start, and the device was certified later than 0.1 s
    after it. The first pass finds the loss not due yet, so the alert is pending and off the operations page until it
    is; then it fires again and stays, and the history keeps the old period."""
    # the history dates by the real clock: with that of the test ahead of it, a pass has the later time of the two
    watch.hub.clock.advance((datetime.now(UTC) - watch.now()).total_seconds() + 86400)
    device, start = watch.shared.id, watch.now()

    def at(seconds: float) -> datetime:
        return start + timedelta(seconds=seconds)

    def listed(seconds: float) -> bool:
        """Whether the operations page has the alert after a pass at that time."""
        watch.hub.clock.advance((at(seconds) - watch.now()).total_seconds())
        figures(watch, f"{USED} 0.4")
        judged(watch, tmp_path)
        with watch.hub.pool.connection() as connection:
            return any(item.ref == DISCONNECTED for item in shown.items(connection, watch.now()))

    watch.desk.offline(watch.shared)
    newest = "UPDATE hub.device SET state = 'active', enrolled_at = %s, certified_seq = NULL WHERE id = %s"
    watch.desk.execute(newest, at(certified), device)
    assert listed(300) is False
    fired_before = "UPDATE hub.alert_state SET state = 'firing', (since, evaluated_at, stale_at) = (%s, %s, %s)"
    times = at(600.1), at(600.1), at(600.1 + STALE_SECONDS)
    watch.desk.execute(fired_before + " WHERE rule = %s", *times, DISCONNECTED)
    woken.clear()
    due = rules.DISCONNECTED.for_seconds + certified
    for seconds in (600.2, due - 0.01):
        assert listed(seconds) is False
        assert own_rows(watch)[device] == ("pending", True, at(certified))
    assert woken[0] == pytest.approx(due - 600.2 + 0.05)
    for seconds in (due, due + 1, due + 60):
        assert listed(seconds) is True
        assert own_rows(watch)[device] == ("firing", True, at(due))
    assert [(state, since) for state, since, _ in kept(watch)] == [("firing", at(600.1))]


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_a_time_stored_for_one_device_makes_no_other_one_lost(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any
) -> None:
    """The clock was set back half a second after it stamped the end of one connection. The last heartbeat of another
    device is still fresh by the clock and would be too old by that stamp."""
    window, (other, _) = watch.hub.config.device_online_seconds, watch.fleet.platform_device()
    reconnect(watch, device=other)
    watch.hub.clock.advance(window - 0.4)
    reconnect(watch)
    figures(watch, f"{USED} 0.4")
    ended = watch.now() + timedelta(seconds=0.5)
    watch.desk.execute(
        "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s", ended, watch.shared.id
    )
    for seconds in (0.05, 0.22):
        watch.hub.clock.advance(seconds)
        judged(watch, tmp_path)
        rows = own_rows(watch)
        assert rows[watch.shared.id] == ("pending", True, ended)
        assert not rows.get(other.id, ("ok", False))[1]
    watch.hub.clock.advance(0.13)  # now it is too old by the clock as well
    judged(watch, tmp_path)
    assert own_rows(watch)[other.id][:2] == ("pending", True)


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_the_timer_of_a_pending_loss_runs_by_the_clock(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any
) -> None:
    """After the clock was set back the rows have a later time than it; that makes no pass wake the next too early."""
    watch.desk.offline(watch.shared)
    watch.hub.clock.advance(rules.DISCONNECTED.for_seconds - 50)
    figures(watch, f"{USED} 0.4")
    judged(watch, tmp_path)
    later = "UPDATE hub.alert_state SET evaluated_at = evaluated_at + interval '40 seconds' WHERE rule = %s"
    watch.desk.execute(later, DISCONNECTED)
    judged(watch, tmp_path)
    assert own_rows(watch)[watch.shared.id][0] == "pending"
    assert woken == pytest.approx([50.05, 50.05])


def evaluated(watch: Watch) -> Any:
    """The newest time a row of the connections was evaluated at."""
    return watch.desk.rows("SELECT max(evaluated_at) FROM hub.alert_state WHERE rule = %s", DISCONNECTED)[0][0]


def lost_as_the_release_before_has_it(
    watch: Watch, tmp_path: Path, pass_of: Any, *, due_in: float, begun_in: float, seen_in: float = -10
) -> str:
    """The shared device is lost and that release stored it as firing: when the loss is due, when the period began and
    when it was evaluated last, in seconds from now by PostgreSQL's clock."""
    watch.desk.online(watch.shared)
    lost_for(watch, rules.DISCONNECTED.for_seconds - 50)
    pass_of(context(watch, tmp_path))
    lost_for(watch, rules.DISCONNECTED.for_seconds - due_in)
    begun = "UPDATE hub.alert_state SET state = 'firing', since = now() + make_interval(secs => %s),"
    seen = " evaluated_at = now() + make_interval(secs => %s) WHERE rule = %s"
    watch.desk.execute(begun + seen, begun_in, seen_in, DISCONNECTED)
    return watch.shared.id


def test_a_pass_that_waited_takes_the_time_after_the_wait(watch: Watch, tmp_path: Path, woken: list[float]) -> None:
    """By PostgreSQL's real clock: the transaction of a whole pass begins before it waits for the rows, and the pass is
    still dated after the one it waited for."""
    waits = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND objid = %s"
    with ThreadPoolExecutor(1) as pool:
        with transaction(watch.hub.pool) as other:
            other.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (jobs.ROWS_LOCK,))
            whole = pool.submit(jobs.run, context(watch, tmp_path))
            give_up = time.monotonic() + 30
            while watch.desk.rows(waits, jobs.ROWS_LOCK) == [(0,)]:
                assert time.monotonic() < give_up
                time.sleep(0.01)
            waited = database_time(watch)
        assert whole.result(timeout=30) is True
    [(evaluated,)] = watch.desk.rows("SELECT min(evaluated_at) FROM hub.alert_state")
    assert evaluated > waited


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_a_loss_of_a_hub_that_crashed_begins_with_the_window_of_the_last_heartbeat(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any
) -> None:
    """Nobody stamped the end of the connection: it counts as lost 30 s after the last heartbeat, and the late end that
    the hub stamps after its start changes nothing of it."""
    reconnect(watch)
    begin = watch.now() + timedelta(seconds=watch.hub.config.device_online_seconds)
    watch.hub.clock.advance(rules.DISCONNECTED.for_seconds + 5)
    for ends in (False, True):
        if ends:
            watch.desk.offline(watch.shared)
        figures(watch, f"{USED} 0.4")
        judged(watch, tmp_path)
        assert own_rows(watch)[watch.shared.id] == ("pending", True, begin)
    watch.hub.clock.advance(25)
    figures(watch, f"{USED} 0.4")
    judged(watch, tmp_path)
    assert own_rows(watch)[watch.shared.id] == ("firing", True, watch.now())


@pytest.mark.parametrize("judged", [evaluate, connections])
@pytest.mark.parametrize("others", [0, 1])
def test_a_lost_device_that_leaves_is_listed_no_more(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any, others: int
) -> None:
    """With another active device the rule is in order; without one it has nothing to judge, which is no data."""
    fired(watch, tmp_path)
    if others:
        other, _ = watch.fleet.platform_device()
        watch.desk.online(other)
    leave(watch, watch.shared.id)
    figures(watch, f"{USED} 0.4")
    assert judged(watch, tmp_path) is True
    state = "ok" if others else "no_data"
    rows = own_rows(watch)
    assert (rows[None][:2], rows[watch.shared.id][:2]) == ((state, True), (state, False))
    assert len(periods(watch)) == 1


def test_a_short_pass_that_finds_nothing_new_leaves_the_list_as_a_page_shows_it(
    watch: Watch, tmp_path: Path, woken: list[float], published: publish.MemoryPublisher
) -> None:
    """No frame tells a page of such a pass, so the rows it reads anew end when those it shows do. A row that had ended
    is another thing: the page shows it as unknown until it is told."""
    fired(watch, tmp_path)
    reader = admin(watch)
    shown_rows = read(reader)
    published.clear()
    assert connections(watch, tmp_path) is False
    assert (read(reader), frames(published)) == (shown_rows, [])
    watch.hub.clock.advance(STALE_SECONDS)
    assert connections(watch, tmp_path) is True
    [row] = of(read(reader), DISCONNECTED)
    assert (row["state"], row["evaluated_at"]) == ("firing", format_time(watch.now()))
    assert {item.data["changed"] for item in frames(published)} == {True}


def crowd(watch: Watch, lost: int) -> list[str]:
    """The IDs of so many further devices without a connection."""
    return [watch.fleet.platform_device()[0].id for _ in range(lost)]


def full(watch: Watch, tmp_path: Path) -> tuple[list[str], str]:
    """A list without room for one of the lost devices: those it shows, as a whole pass stored them, and that one."""
    many = set(crowd(watch, judge.SERIES_MAX + 1))
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    listed = {device for device, row in own_rows(watch).items() if device and row[1]}
    assert own_rows(watch)[None][1] is True  # the rule says that there are more
    [further] = many - listed
    return sorted(listed), further


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_a_full_list_shows_the_devices_that_are_lost_longest(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any
) -> None:
    """More devices than places, none of them listed before: the order of their IDs is the opposite of that of their
    losses, and the IDs decide nothing."""
    many = sorted(crowd(watch, judge.SERIES_MAX + 2), reverse=True)
    for place, device in enumerate(many):
        at = watch.now() - timedelta(seconds=300 - place)
        watch.desk.execute("UPDATE hub.device SET enrolled_at = %s, certified_seq = NULL WHERE id = %s", at, device)
    figures(watch, f"{USED} 0.4")
    watch.desk.online(watch.shared)
    judged(watch, tmp_path)
    listed = {device for device, row in own_rows(watch).items() if device and row[1]}
    assert listed == set(many[: judge.SERIES_MAX])


def test_a_device_outside_a_full_list_that_is_back_is_not_logged(
    watch: Watch, tmp_path: Path, woken: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    """It has no row, so no pass knows that it was lost: the count is a lower bound there too."""
    listed, further = full(watch, tmp_path)
    caplog.clear()
    for device in (further, listed[0]):
        watch.desk.execute(
            "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
            " VALUES (%s, 'test', %s, %s)",
            device,
            *[watch.now() + timedelta(seconds=1)] * 2,
        )
    watch.hub.clock.advance(1 + jobs.SETTLES.total_seconds())
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    assert told_as_missed(caplog) == {listed[0]}


def leave(watch: Watch, device: str) -> None:
    left = "UPDATE hub.device SET state = 'decertified', updated_at = %s WHERE id = %s"
    watch.desk.execute(left, watch.now(), device)


def test_a_device_that_moves_up_in_a_full_list_is_no_missed_event(
    watch: Watch, tmp_path: Path, woken: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    """Two listed devices leave and two others take their places, one lost all the time and one lost since. Nobody knows
    which is which, so neither is logged. Each waits since it is lost, not since it is listed."""
    listed, further = full(watch, tmp_path)
    begin = watch.now()
    caplog.clear()
    watch.hub.clock.advance(1)
    watch.desk.offline(watch.shared)
    for device in listed[:2]:
        leave(watch, device)
    watch.hub.clock.advance(jobs.SETTLES.total_seconds())
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    found = {device: row for device, row in own_rows(watch).items() if device and row[1]}
    assert set(found) == {*listed[2:], further, watch.shared.id}
    assert found[further] == ("pending", True, begin)
    assert found[watch.shared.id] == ("pending", True, begin + timedelta(seconds=1))
    assert told_as_missed(caplog) == set(listed[:2])


def told_as_missed(caplog: pytest.LogCaptureFixture) -> set[str]:
    """The devices whose change the log names as one no event told, each once."""
    lines = [item.getMessage() for item in caplog.records if jobs.MISSED_METRIC in item.getMessage()]
    found = {line.split("device=")[1].split(":")[0] for line in lines}
    assert len(lines) == len(found)
    return found


def test_a_change_committed_after_a_pass_it_is_older_than_is_a_missed_event(
    watch: Watch, tmp_path: Path, woken: list[float], caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What counts is its age at the pass that finds it, not whether it is older than the pass before."""
    for step, state in ((LATE_END, "pending"), (LATE_BEGIN, "ok")):
        reconnect(watch)
        if step is LATE_BEGIN:
            watch.desk.offline(watch.shared)
        watch.hub.clock.advance(1)
        figures(watch, f"{USED} 0.4")
        with monkeypatch.context() as patch:
            around_the_read(watch, patch, watch.shared, after=(step,))
            evaluate(watch, tmp_path)
        caplog.clear()
        watch.hub.clock.advance(jobs.SETTLES.total_seconds())
        figures(watch, f"{USED} 0.4")
        evaluate(watch, tmp_path)
        assert own_rows(watch)[None][0] == state
        assert told_as_missed(caplog) == {watch.shared.id}


def test_changes_that_cancel_each_other_are_not_logged_and_an_event_that_is_late_is(
    watch: Watch, tmp_path: Path, woken: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    reconnect(watch)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    watch.hub.clock.advance(1)
    watch.desk.offline(watch.shared)
    watch.hub.clock.advance(1)
    reconnect(watch)
    watch.hub.clock.advance(jobs.SETTLES.total_seconds())
    evaluate(watch, tmp_path)
    assert told_as_missed(caplog) == set()  # lost and back between two passes
    watch.desk.offline(watch.shared)
    watch.hub.clock.advance(jobs.SETTLES.total_seconds())
    evaluate(watch, tmp_path)
    assert told_as_missed(caplog) == {watch.shared.id}
    assert connections(watch, tmp_path) is False  # its event comes only now and finds all stored


def test_a_silent_device_is_no_missed_event(
    watch: Watch, tmp_path: Path, woken: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    """The end of its connection is its event, which comes later; heard again before that it told none at all."""
    reconnect(watch)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    watch.hub.clock.advance(3 * watch.hub.config.device_online_seconds)
    evaluate(watch, tmp_path)
    assert own_rows(watch)[watch.shared.id][0] == "pending"
    watch.desk.online(watch.shared)
    watch.hub.clock.advance(jobs.SETTLES.total_seconds())
    evaluate(watch, tmp_path)
    assert own_rows(watch)[watch.shared.id][0] == "ok"
    assert told_as_missed(caplog) == set()


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_the_rows_of_the_release_before_are_judged_like_all_others(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """That release dated a pending row by the pass that found the loss, and a firing one by ten minutes after that."""
    watch.desk.offline(watch.shared)
    lost = watch.now()
    watch.hub.clock.advance(20)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    dated = "UPDATE hub.alert_state SET since = %s WHERE rule = %s"
    watch.desk.execute(dated, watch.now(), DISCONNECTED)
    assert judged(watch, tmp_path) is True
    assert own_rows(watch)[watch.shared.id] == ("pending", True, lost)
    watch.hub.clock.advance(rules.DISCONNECTED.for_seconds)
    judged(watch, tmp_path)
    fires = watch.now() + timedelta(seconds=20)
    watch.desk.execute(dated, fires, DISCONNECTED)
    watch.hub.clock.advance(60)
    assert judged(watch, tmp_path) is False
    assert own_rows(watch)[watch.shared.id] == ("firing", True, fires)
    assert told_as_missed(caplog) == set()


@pytest.mark.parametrize("whole", [True, False])
def test_a_listed_device_lost_anew_keeps_its_place_in_a_full_list(
    watch: Watch, tmp_path: Path, woken: list[float], published: publish.MemoryPublisher, whole: bool
) -> None:
    """Its violation begins anew, and the times of the frame are those of the oldest row shown."""
    listed, further = full(watch, tmp_path)
    watch.hub.clock.advance(60)
    watch.desk.execute(
        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at, disconnected_at)"
        " VALUES (%s, 'test', %s, %s, %s)",
        listed[0],
        *[watch.now()] * 3,
    )
    if not whole:  # the other rules were evaluated just now
        watch.desk.execute("UPDATE hub.alert_state SET evaluated_at = %s WHERE rule <> %s", watch.now(), DISCONNECTED)
    admin(watch)
    published.clear()
    figures(watch, f"{USED} 0.4")
    watch.desk.online(watch.shared)
    assert (evaluate if whole else connections)(watch, tmp_path) is True
    assert own_rows(watch)[listed[0]] == ("pending", True, watch.now())
    assert further not in own_rows(watch)
    assert {item.data["evaluated_at"] for item in frames(published)} == {format_time(watch.now())}


def test_the_first_event_of_an_empty_hub_is_judged_and_the_evaluation_stays_unknown(
    watch: Watch, tmp_path: Path, published: publish.MemoryPublisher, woken: list[float]
) -> None:
    reader = admin(watch)
    published.clear()
    watch.desk.offline(watch.shared)
    assert connections(watch, tmp_path) is True
    now = watch.now()
    rows = read(reader)
    assert {row["rule"] for row in rows} == {rule.id for rule in rules.RULES}
    [row] = of(rows, DISCONNECTED)
    assert (row["state"], row["labels"]) == ("pending", {"device": watch.shared.id})
    assert row["stale_at"] == format_time(now + timedelta(seconds=STALE_SECONDS))
    ended = format_time(now + timedelta(milliseconds=1))
    assert {(row["state"], row["stale_at"]) for row in rows if row["rule"] != DISCONNECTED} == {("no_data", ended)}
    [sent] = [dict(item.data) for item in frames(published) if str(item.audience.id) == reader.id]
    assert sent == {"evaluated_at": format_time(now), "stale_at": ended, "changed": True}

    watch.hub.clock.advance(1)

    def line() -> str:
        with transaction(watch.hub.pool) as connection:
            return next(item.state for item in shown.items(connection, watch.now()) if item.kind == shown.EVALUATION)

    assert line() == shown.UNKNOWN
    watch.desk.online(watch.shared)
    assert connections(watch, tmp_path) is True  # a further event does not make the others look evaluated
    assert line() == shown.UNKNOWN
    figures(watch, f"{USED} 0.4")
    assert evaluate(watch, tmp_path) is True
    assert line() != shown.UNKNOWN


@pytest.mark.parametrize("pass_of", [jobs.run, jobs.run_connections])
def test_a_pass_takes_its_time_in_its_turn(
    watch: Watch, tmp_path: Path, woken: list[float], pass_of: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass that had to wait never dates its rows before those it replaces."""
    figures(watch, f"{USED} 0.4")
    free: list[Any] = []
    tried = "SELECT pg_catalog.pg_try_advisory_xact_lock(k) FROM unnest(%s::bigint[]) k"

    def clock(_: Any) -> Any:
        with transaction(watch.hub.pool) as other:
            free.extend(other.execute(tried, ([jobs.ROWS_LOCK, jobs.EVALUATE_LOCK],)).fetchall())
        return watch.now()

    monkeypatch.setattr(inputs, "clock", clock)
    pass_of(context(watch, tmp_path))
    assert free == [(False,), (False,)]


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_a_stored_label_that_is_no_device_fails_no_pass(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any
) -> None:
    fired(watch, tmp_path)
    watch.desk.execute(
        "INSERT INTO hub.alert_state (rule, labels, state, rank, listed, since, evaluated_at, stale_at)"
        " SELECT rule, l, state, rank, listed, since, evaluated_at, stale_at FROM hub.alert_state,"
        ' unnest(ARRAY[\'{"device": "device-a"}\', \'{"scope": "platform"}\']::jsonb[]) l'
        " WHERE rule = %s AND labels ->> 'device' = %s",
        DISCONNECTED,
        watch.shared.id,
    )
    figures(watch, f"{USED} 0.4")
    assert judged(watch, tmp_path) is True
    stored = "SELECT labels ->> 'device' FROM hub.alert_state WHERE rule = %s AND listed"
    assert watch.desk.rows(stored, DISCONNECTED) == [(watch.shared.id,)]


def test_a_label_that_is_no_device_of_the_hub_has_no_name(watch: Watch, tmp_path: Path) -> None:
    """Neither an ID the hub does not know nor a value that is no ID at all keeps the list from being read."""
    reader = admin(watch)
    gone = new_id()
    figures(
        watch,
        "# TYPE agent_hub_device_start_failures gauge",
        f'agent_hub_device_start_failures{{device="{gone}"}} 3',
        'agent_hub_device_start_failures{device="device-a"} 4',
        'agent_hub_device_start_failures{device=""} 5',
    )
    evaluate(watch, tmp_path)
    found = {row["labels"]["device"]: row["device_name"] for row in of(read(reader), FAILING)}
    assert found == {gone: None, "device-a": None, "": None}


def test_a_rule_that_left_the_catalogue_is_not_in_the_answer(watch: Watch, tmp_path: Path) -> None:
    reader = admin(watch)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    watch.desk.execute("UPDATE hub.alert_state SET rule = 'agent-hub-former' WHERE rule = %s", VOLUME)
    assert {row["rule"] for row in read(reader)} == {rule.id for rule in rules.RULES} - {VOLUME}
    evaluate(watch, tmp_path)
    assert watch.desk.rows("SELECT listed FROM hub.alert_state WHERE rule = 'agent-hub-former'") == [(False,)]
