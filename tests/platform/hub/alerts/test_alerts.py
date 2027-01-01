"""U-HUB-alerts, the job and the route against a real PostgreSQL (ADR-4754): `alerts.evaluate` stores one row per rule
and series, tells the platform's admins of every evaluation and of a change only when there is one, keeps the values of
a window and removes them after it, and stores nothing when it fails; `alerts.connections` judges a connection with the
event of its change; `GET /v1/platform/alerts` gives the stored rows to
platform admins alone."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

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


def evaluate(watch: Watch, tmp_path: Path) -> bool:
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
    online = hub.config.device_online_seconds

    def devices() -> rules.Devices:
        with transaction(hub.pool) as connection:
            connections = inputs.connected(inputs.presences(connection), watch.now(), online)
            return inputs.devices(connection, watch.now(), connections)

    shared = watch.shared
    assert devices() == rules.Devices({shared.id: True}, {}, {})  # a device of an organization is not the platform's
    never, _ = watch.fleet.platform_device()
    assert devices().connected == {shared.id: True, never.id: False}
    desk.execute("UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s", watch.now(), shared.id)
    assert devices().connected[shared.id] is False
    desk.execute("UPDATE hub.device_presence SET disconnected_at = NULL WHERE device_id = %s", shared.id)
    hub.clock.advance(online + 1)
    assert devices().connected[shared.id] is False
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
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    since = watch.now()
    watch.desk.execute("UPDATE hub.alert_state SET state = 'firing', rank = 0 WHERE state = 'pending'")
    watch.hub.clock.advance(60)
    return since


def own_rows(watch: Watch) -> dict[str | None, tuple[Any, ...]]:
    """State, `listed` and since of the rows of the rule about the connections, by the device (None: the rule's)."""
    stored = "SELECT labels ->> 'device', state, listed, since FROM hub.alert_state WHERE rule = %s"
    return {row[0]: tuple(row[1:]) for row in watch.desk.rows(stored, DISCONNECTED)}


def periods(watch: Watch, device: Actor | None = None) -> list[Any]:
    """The begin of each kept period in which the row of the device, by default the shared one, fired."""
    kept = (
        "SELECT (old_values ->> 'since')::timestamptz FROM hub.row_history WHERE table_name = 'alert_state'"
        " AND row_key -> 'labels' ->> 'device' = %s ORDER BY changed_at"
    )
    return [since for (since,) in watch.desk.rows(kept, (device or watch.shared).id)]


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
        connections_before = {watch.shared.id: False}
        found = inputs.read(old, watch.now(), context(watch, tmp_path).config, connections_before)
        reconnect(watch)
        assert connections(watch, tmp_path) is False
        assert woken == [jobs.BUSY_SECONDS]
        judge.store(old, judge.evaluate(rules.RULES, found, before, watch.now()))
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
    watch.hub.clock.advance(jobs.SETTLES.total_seconds())
    figures(watch, f"{USED} 0.4")
    assert judged(watch, tmp_path) is True
    lost = watch.now()
    assert own_rows(watch) == {None: ("pending", False, lost), watch.shared.id: ("pending", True, lost)}
    assert periods(watch) == [begin]
    missed = [item for item in caplog.records if jobs.MISSED_METRIC in item.getMessage()]
    assert len(missed) == (1 if whole else 0)
    assert judged(watch, tmp_path) is False  # the same connection ends nothing twice

    # a pending violation starts anew as well
    watch.hub.clock.advance(60)
    reconnect(watch)
    watch.desk.offline(watch.shared)
    watch.hub.clock.advance(1)
    assert judged(watch, tmp_path) is True
    assert own_rows(watch)[watch.shared.id] == ("pending", True, watch.now())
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


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_a_connection_committed_after_the_pass_it_is_older_than_ends_its_violation(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any
) -> None:
    """A connection is stamped before its commit. A pass in between finds the device lost and may begin a violation, or
    let it fire, later than that stamp; lost again before the next pass, the device still was connected meanwhile."""
    watch.desk.offline(watch.shared)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    watch.desk.execute("UPDATE hub.alert_state SET state = 'firing', rank = 0 WHERE state = 'pending'")
    begin = watch.now()
    reconnect(watch, ago=1)
    watch.hub.clock.advance(5)
    watch.desk.offline(watch.shared)
    watch.hub.clock.advance(1)
    assert judged(watch, tmp_path) is True
    assert own_rows(watch)[watch.shared.id] == ("pending", True, watch.now())
    assert periods(watch) == [begin]


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_a_silent_device_whose_connection_is_ended_later_keeps_its_violation(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any
) -> None:
    """`stream.presence_expire` ends the connection of a silent device after a pass may have found it lost."""
    watch.desk.online(watch.shared)
    watch.hub.clock.advance(watch.hub.config.device_online_seconds)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    begin = watch.now()
    assert own_rows(watch)[watch.shared.id] == ("pending", True, begin)
    watch.hub.clock.advance(5)
    watch.desk.offline(watch.shared)
    assert judged(watch, tmp_path) is False
    assert own_rows(watch)[watch.shared.id] == ("pending", True, begin)


@pytest.mark.parametrize("pass_of", [jobs.run, jobs.run_connections])
def test_a_loss_between_the_time_of_a_pass_and_its_read_begins_once(
    watch: Watch, tmp_path: Path, woken: list[float], pass_of: Any
) -> None:
    """A loss stamped after the time of the pass, but committed before its read, belongs to that pass and begins once."""
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    found = context(watch, tmp_path)

    def clock() -> Any:
        now = watch.now()
        watch.hub.clock.advance(0.001)
        watch.desk.offline(watch.shared)
        return now

    found.clock = clock
    begin = watch.now()
    assert pass_of(found) is True
    found.clock = watch.hub.clock
    assert own_rows(watch)[watch.shared.id] == ("pending", True, begin)
    watch.hub.clock.advance(1)
    assert pass_of(found) is False
    assert own_rows(watch)[watch.shared.id] == ("pending", True, begin)


Steps = tuple[tuple[str, float], ...]
"""What happens to the shared device, one after the other, each a millisecond later: its connection begins or ends, or it
sends a heartbeat; with how long before its commit the change was stamped."""
BEGIN, END, BEAT = ("begin", 0.0), ("end", 0.0), ("beat", 0.0)
LATE_BEGIN, LATE_END = ("begin", 0.7), ("end", 0.4)
LOST_NOW, LOST_NEXT = ("pending", "pass"), ("pending", "next")
FIRING, FIRES_NOW = ("firing", "before"), ("firing", "pass")
OK = ("ok", "")
# The table of ADR-4754: the state before the pass; what is committed after the time of the pass and before its read;
# what is committed after the read, before the pass stores anything; the row after the pass; the row after the next one;
# the begin of the firing periods that are kept then.
ORDERS: dict[str, tuple[str, Steps, Steps, tuple[str, str], tuple[str, str], list[str]]] = {
    "a heartbeat just in time": ("nearly silent", (), (BEAT,), OK, OK, []),
    "a heartbeat too late": ("silent", (), (BEAT,), LOST_NOW, OK, []),
    "a silent connection is ended": ("silent", (), (END,), LOST_NOW, LOST_NOW, []),
    "a loss before the read": ("connected", (END,), (), LOST_NOW, LOST_NOW, []),
    "a loss after the read": ("connected", (), (END,), OK, LOST_NEXT, []),
    "a loss committed late": ("connected", (), (LATE_END,), OK, LOST_NEXT, []),
    "lost and back before the read": ("connected", (END, BEGIN), (), OK, OK, []),
    "lost and back around the read": ("connected", (END,), (BEGIN,), LOST_NOW, OK, []),
    "lost and back after the read": ("connected", (), (END, BEGIN), OK, OK, []),
    "firing, back before the read": ("firing", (BEGIN,), (), OK, OK, ["before"]),
    "firing, back after the read": ("firing", (), (BEGIN,), FIRING, OK, ["before"]),
    "firing, back committed late": ("firing", (), (LATE_BEGIN,), FIRING, OK, ["before"]),
    "firing, back and lost before the read": ("firing", (BEGIN, END), (), LOST_NOW, LOST_NOW, ["before"]),
    "firing, back and lost around the read": ("firing", (BEGIN,), (END,), OK, LOST_NEXT, ["before"]),
    "firing, back and lost after the read": ("firing", (), (BEGIN, END), FIRING, LOST_NEXT, ["before"]),
    "firing, back and lost committed late": ("firing", (), (LATE_BEGIN, LATE_END), FIRING, LOST_NEXT, ["before"]),
    "firing and silent, ended": ("firing and silent", (END,), (), FIRING, FIRING, []),
    "firing and silent, heard": ("firing and silent", (), (BEAT,), FIRING, OK, ["before"]),
    "firing and silent, heard and ended": ("firing and silent", (), (BEAT, END), FIRING, LOST_NEXT, ["before"]),
    "due": ("due", (), (), FIRES_NOW, FIRES_NOW, []),
    "due, back before the read": ("due", (BEGIN,), (), OK, OK, []),
    "due, back after the read": ("due", (), (BEGIN,), FIRES_NOW, OK, ["pass"]),
    "due, back and lost before the read": ("due", (BEGIN, END), (), LOST_NOW, LOST_NOW, []),
    "due, back and lost around the read": ("due", (BEGIN,), (END,), OK, LOST_NEXT, []),
    "due, back and lost after the read": ("due", (), (BEGIN, END), FIRES_NOW, LOST_NEXT, ["pass"]),
    "due, back and lost committed late": ("due", (), (LATE_BEGIN, LATE_END), FIRES_NOW, LOST_NEXT, ["pass"]),
    "never connected, connected and lost late": (
        "due, never connected",
        (),
        (LATE_BEGIN, LATE_END),
        FIRES_NOW,
        LOST_NEXT,
        ["pass"],
    ),
}


def change(watch: Watch, device: Actor, steps: Steps) -> None:
    for what, ago in steps:
        watch.hub.clock.advance(0.001)
        at = watch.now() - timedelta(seconds=ago)
        if what == "begin":
            reconnect(watch, ago, device)
            continue
        column = "disconnected_at" if what == "end" else "last_heartbeat_at"
        query = f"UPDATE hub.device_presence SET {column} = %s WHERE device_id = %s AND disconnected_at IS NULL"
        watch.desk.execute(query, at, device.id)


def around_the_read(
    watch: Watch, patch: pytest.MonkeyPatch, device: Actor, before: Steps, after: Steps, real: Any = inputs.presences
) -> None:
    """The next read of the presences has these changes right before and right after it, each committed by itself."""
    steps = [before, after]

    def presences(connection: Any) -> Any:
        change(watch, device, steps.pop(0) if steps else ())
        found = real(connection)
        change(watch, device, steps.pop(0) if steps else ())
        return found

    patch.setattr(inputs, "presences", presences)


def begin_as(watch: Watch, tmp_path: Path, judged: Any, start: str) -> Actor:
    """A device in the state `start`, as a pass a moment ago stored it: the shared one, or one that never connected."""
    online, due = watch.hub.config.device_online_seconds, rules.DISCONNECTED.for_seconds
    forget = "UPDATE hub.alert_state SET state = 'ok', rank = 4, listed = false, seen = NULL WHERE rule = %s"
    watch.desk.execute(f"{forget} AND labels <> '{{}}'", DISCONNECTED)
    device = watch.fleet.platform_device()[0] if start == "due, never connected" else watch.shared
    if device == watch.shared:
        watch.desk.online(device)
    if start in ("firing", "due"):
        watch.desk.offline(device)
    if start == "firing and silent":
        watch.hub.clock.advance(online)
    figures(watch, f"{USED} 0.4")
    judged(watch, tmp_path)
    if start.startswith("firing"):
        watch.desk.execute("UPDATE hub.alert_state SET state = 'firing', rank = 0 WHERE state = 'pending'")
    if start.startswith("due"):
        since = watch.now() - timedelta(seconds=due - 1)
        watch.desk.execute("UPDATE hub.alert_state SET since = %s WHERE state = 'pending'", since)
    watch.hub.clock.advance({"nearly silent": online - 0.0005, "silent": online}.get(start, 1))
    return device


@pytest.mark.parametrize("judged", [evaluate, connections])
def test_every_order_of_a_change_and_a_pass(
    watch: Watch, tmp_path: Path, woken: list[float], judged: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The table of ADR-4754, row by row: what is committed before the read of a pass belongs to it, what is committed
    later to the next one, whatever its stamp, and no connection in between is lost."""
    found = {}
    for name, (start, before, after, *_) in ORDERS.items():
        device = begin_as(watch, tmp_path, judged, start)
        kept = len(periods(watch, device))
        stored = own_rows(watch).get(device.id)
        named = {} if stored is None else {stored[2]: "before"}
        rows = []
        for moment in ("pass", "next"):
            named[watch.now()] = moment
            with monkeypatch.context() as patch:
                around_the_read(watch, patch, device, *((before, after) if moment == "pass" else ((), ())))
                judged(watch, tmp_path)
            state, _, since = own_rows(watch).get(device.id, ("ok", False, None))
            rows.append(OK if state == "ok" else (state, named.get(since, str(since))))
            watch.hub.clock.advance(1)
        found[name] = (*rows, [named.get(since, str(since)) for since in periods(watch, device)[kept:]])
    assert found == {name: tuple(order[3:]) for name, order in ORDERS.items()}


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
    """The IDs of so many further devices without a connection, in the order the list fills up by."""
    return sorted(watch.fleet.platform_device()[0].id for _ in range(lost))


def leave(watch: Watch, device: str) -> None:
    left = "UPDATE hub.device SET state = 'decertified', updated_at = %s WHERE id = %s"
    watch.desk.execute(left, watch.now(), device)


def test_a_device_that_moves_up_in_a_full_list_is_no_missed_event(
    watch: Watch, tmp_path: Path, woken: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    """Two listed devices leave and two others take their places: one that was lost all the time, which is no event, and
    one that was lost since, which is one. The first has waited as long as it was lost, not since it is listed."""
    many = crowd(watch, judge.SERIES_MAX + 1)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    begin = watch.now()
    assert {device for device, row in own_rows(watch).items() if device and row[1]} == set(many[:-1])
    assert own_rows(watch)[None][1] is True  # the rule says that there are more
    caplog.clear()

    watch.hub.clock.advance(1)
    watch.desk.offline(watch.shared)
    for device in many[:2]:
        leave(watch, device)
    watch.hub.clock.advance(jobs.SETTLES.total_seconds())
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    listed = {device for device, row in own_rows(watch).items() if device and row[1]}
    assert listed == {*many[2:], watch.shared.id}
    assert own_rows(watch)[many[-1]] == ("pending", True, begin)
    assert told_as_missed(caplog) == {*many[:2], watch.shared.id}


def told_as_missed(caplog: pytest.LogCaptureFixture) -> set[str]:
    """The devices whose change the log names as one no event told, each once."""
    lines = [item.getMessage() for item in caplog.records if jobs.MISSED_METRIC in item.getMessage()]
    found = {line.split("device=")[1].split(":")[0] for line in lines}
    assert len(lines) == len(found)
    return found


def test_a_loss_committed_late_is_a_missed_event_in_a_full_list_too(
    watch: Watch, tmp_path: Path, woken: list[float], caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loss is stamped before an evaluation that could not see it. No event tells it, and the device comes into the
    list only as others leave: what counts is what that evaluation saw, not the stamp."""
    many = crowd(watch, judge.SERIES_MAX + 1)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    watch.hub.clock.advance(1)
    with monkeypatch.context() as patch:
        around_the_read(watch, patch, watch.shared, (), (LATE_END,))
        evaluate(watch, tmp_path)
    assert watch.shared.id not in own_rows(watch)
    caplog.clear()
    watch.hub.clock.advance(1)
    for device in many[:2]:
        leave(watch, device)
    watch.hub.clock.advance(jobs.SETTLES.total_seconds())
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    assert own_rows(watch)[watch.shared.id][:2] == ("pending", True)
    assert told_as_missed(caplog) == {*many[:2], watch.shared.id}


def test_the_rows_of_the_release_before_end_nothing_and_tell_no_missed_event(
    watch: Watch, tmp_path: Path, woken: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    """That release notes nothing of a lost device and keeps no row of one the list has no room for."""
    many = crowd(watch, judge.SERIES_MAX + 1)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    begin = watch.now()
    waiting = "state = 'pending' AND NOT listed AND labels <> '{}'"
    watch.desk.execute(f"UPDATE hub.alert_state SET state = 'ok', rank = 4 WHERE {waiting}")
    watch.desk.execute("UPDATE hub.alert_state SET seen = NULL")
    caplog.clear()
    leave(watch, many[0])
    watch.hub.clock.advance(jobs.SETTLES.total_seconds())
    evaluate(watch, tmp_path)
    assert {own_rows(watch)[device] for device in many[1:-1]} == {("pending", True, begin)}
    assert own_rows(watch)[many[-1]] == ("pending", True, watch.now())
    assert told_as_missed(caplog) == {many[0]}


@pytest.mark.parametrize("whole", [True, False])
def test_the_frame_names_no_time_of_a_violation_that_left_a_full_list(
    watch: Watch, tmp_path: Path, woken: list[float], published: publish.MemoryPublisher, whole: bool
) -> None:
    """The times of the frame are those of the oldest row shown. A device of a full list that connects and is lost again
    gives its place to one that had none, so its old row is not shown any more."""
    first, *others = sorted([watch.shared.id, *crowd(watch, judge.SERIES_MAX)])
    away = "UPDATE hub.device SET state = %s WHERE id = %s"
    watch.desk.offline(watch.shared)
    watch.desk.execute(away, "decertified", first)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    watch.desk.execute(away, "active", first)
    watch.hub.clock.advance(1)
    assert evaluate(watch, tmp_path) is True  # the rule says that there are more
    assert own_rows(watch)[first][:2] == ("pending", False)

    watch.hub.clock.advance(60)
    watch.desk.execute(
        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at, disconnected_at)"
        " VALUES (%s, 'test', %s, %s, %s) ON CONFLICT (device_id) DO UPDATE SET connected_at = EXCLUDED.connected_at,"
        " last_heartbeat_at = EXCLUDED.last_heartbeat_at, disconnected_at = EXCLUDED.disconnected_at",
        others[-1],
        *[watch.now()] * 3,
    )
    if not whole:  # the other rules were evaluated just now, so the row that left would be the oldest one
        watch.desk.execute("UPDATE hub.alert_state SET evaluated_at = %s WHERE rule <> %s", watch.now(), DISCONNECTED)
    admin(watch)
    published.clear()
    figures(watch, f"{USED} 0.4")
    assert (evaluate if whole else connections)(watch, tmp_path) is True
    assert own_rows(watch)[first][1] is True
    assert own_rows(watch)[others[-1]] == ("pending", False, watch.now())
    assert {item.data["evaluated_at"] for item in frames(published)} == {format_time(watch.now())}
    if whole:
        end = format_time(watch.now() + timedelta(seconds=STALE_SECONDS))
        assert {item.data["stale_at"] for item in frames(published)} == {end}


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
def test_a_pass_takes_its_time_in_its_turn(watch: Watch, tmp_path: Path, woken: list[float], pass_of: Any) -> None:
    """A pass that had to wait never dates its rows before those it replaces."""
    figures(watch, f"{USED} 0.4")
    free: list[Any] = []
    tried = "SELECT pg_catalog.pg_try_advisory_xact_lock(k) FROM unnest(%s::bigint[]) k"

    def clock() -> Any:
        with transaction(watch.hub.pool) as other:
            free.extend(other.execute(tried, ([jobs.ROWS_LOCK, jobs.EVALUATE_LOCK],)).fetchall())
        return watch.now()

    found = context(watch, tmp_path)
    found.clock = clock
    pass_of(found)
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
