"""U-HUB-alerts, the job and the route against a real PostgreSQL (ADR-4754): `alerts.evaluate` stores one row per rule
and series, tells the platform's admins of every evaluation and of a change only when there is one, keeps the values of
a window and removes them after it, and stores nothing when it fails; `GET /v1/platform/alerts` gives the stored rows to
platform admins alone."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub import signals
from agent_hub.alerts import inputs, jobs, rules
from agent_hub.alerts import signals as alert_signals
from agent_hub.alerts.evaluate import STALE_SECONDS
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.monitoring.read import STALE_SECONDS as SAMPLE_SECONDS
from agent_hub.storage import textfile
from agent_hub.stream import presence, publish
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_stream import MEMORY
from tests.platform.hub.orgs.support import Actor

ROUTE = "/v1/platform/alerts"
USED = "agent_hub_data_volume_used_ratio"
VOLUME = "agent-hub-data-volume-critical"
FAILING = "agent-hub-device-start-failing"
DISCONNECTED = "agent-runner-hub-disconnected"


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


def test_every_ended_firing_period_is_kept(watch: Watch, tmp_path: Path) -> None:
    """E-66: when a rule fired and for how long outlives its next state (`20261231235900_alert_state_history`)."""
    device = watch.shared.id
    begin = watch.now()

    def periods() -> list[tuple[Any, ...]]:
        return watch.desk.rows(
            "SELECT row_key, old_values ->> 'state', (old_values ->> 'since')::timestamptz,"
            " (old_values ->> 'evaluated_at')::timestamptz, sel_kind FROM hub.row_history"
            " WHERE table_name = 'alert_state' ORDER BY changed_at, row_key ->> 'labels'"
        )

    # the volume is pending for these minutes and never fires, so its end is no period
    for failures, used in ((3, 0.95), (4, 0.95), (0, 0.4)):
        assert periods() == []
        figures(
            watch,
            f"{USED} {used}",
            "# TYPE agent_hub_device_start_failures gauge",
            f'agent_hub_device_start_failures{{device="{device}"}} {failures}',
        )
        evaluate(watch, tmp_path)
        last = watch.now()
        watch.hub.clock.advance(60)
    ended = ("firing", begin, last - timedelta(seconds=60), "hub")
    # one of the series and one of the rule itself, which carries the worst state of its series
    assert sorted(periods(), key=str) == sorted(
        [({"rule": FAILING, "labels": labels}, *ended) for labels in ({}, {"device": device})], key=str
    )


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


@pytest.fixture
def wakes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """Every wake of a job the area asks for, with its delay."""
    found: list[tuple[str, float]] = []

    def wake(name: str, after: float = 0.0) -> bool:
        found.append((name, after))
        return True

    monkeypatch.setattr(jobs, "wake", wake)
    return found


def test_the_event_of_a_device_begins_an_evaluation_at_once(watch: Watch, wakes: list[tuple[str, float]]) -> None:
    """E-105: a connection that came or went is known at once and waits for no interval."""
    [job] = jobs.JOBS
    assert (job.name, job.wakeable) == (jobs.JOB, True)
    found = signals.configure()
    assert all(alert_signals.on_device in found[name] for name in alert_signals.SUBSCRIBERS)
    device = UUID(watch.shared.id)
    signals.configure(alert_signals.SUBSCRIBERS)  # the other areas do no work of their own here
    try:
        presence.announce_presence(device, False)
        assert wakes == []  # no figures measured yet: the first pass judges it
        figures(watch, f"{USED} 0.4")
        for online in (False, True):
            presence.announce_presence(device, online)
        signals.emit("device.retired", device_id=device)
        signals.emit("device.decertified", device=device)
    finally:
        signals.configure()
    assert wakes == [(jobs.JOB, 0.0)] * 4


def test_an_event_during_the_pass_of_another_process_is_judged_right_after_it(
    watch: Watch, tmp_path: Path, wakes: list[tuple[str, float]]
) -> None:
    figures(watch, f"{USED} 0.4")
    with transaction(watch.hub.pool) as other:
        other.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (jobs.EVALUATE_LOCK,))
        assert evaluate(watch, tmp_path) is False
        assert wakes == []  # a timed pass leaves it to the other process
        jobs.tell()
        assert evaluate(watch, tmp_path) is False
    assert wakes == [(jobs.JOB, 0.0), (jobs.JOB, jobs.BUSY_SECONDS)]
    wakes.clear()
    evaluate(watch, tmp_path)
    assert wakes == []  # judged: nothing waits any more


def test_a_pending_alert_fires_when_its_time_ends_and_not_at_the_next_interval(
    watch: Watch, tmp_path: Path, wakes: list[tuple[str, float]]
) -> None:
    reader = admin(watch)
    watch.desk.execute(
        "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s", watch.now(), watch.shared.id
    )
    [rule] = [rule for rule in rules.RULES if rule.id == DISCONNECTED]
    for _ in range(rule.for_seconds // 60 - 1):
        evaluate(watch, tmp_path)
        assert wakes == []
        watch.hub.clock.advance(60)
    watch.hub.clock.advance(15)
    evaluate(watch, tmp_path)
    assert [name for name, _ in wakes] == [jobs.JOB]
    assert wakes[0][1] == pytest.approx(45 + jobs.DUE_MARGIN)
    assert [row["state"] for row in of(read(reader), DISCONNECTED)] == ["pending"]
    watch.hub.clock.advance(45)
    evaluate(watch, tmp_path)
    assert [row["state"] for row in of(read(reader), DISCONNECTED)] == ["firing"]
    assert len(wakes) == 1


def test_a_woken_pass_measures_the_figures_only_when_they_are_old(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each measurement begins the window of the longest durations anew."""
    measured: list[bool] = []
    monkeypatch.setattr(inputs, "measure", lambda *_: measured.append(True))
    for age, count in ((0, 0), (inputs.MEASURE_SECONDS - 1, 0), (inputs.MEASURE_SECONDS, 1)):
        figures(watch, f"{USED} 0.4", age=age)
        jobs.run(context(watch, None))
        assert len(measured) == count, age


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
            return inputs.devices(connection, watch.now(), online)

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
    broken, running = watch.vm(shared, None, "broken"), watch.vm(shared, None)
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


@pytest.mark.parametrize("gone", ["01930014-0000-7000-8000-00000000dead", "no-device", ""])
def test_a_label_that_is_no_device_of_the_hub_has_no_name(watch: Watch, tmp_path: Path, gone: str) -> None:
    """Neither an unknown device nor a value that is no UUID keeps the list from its reader."""
    reader = admin(watch)
    figures(
        watch,
        "# TYPE agent_hub_device_start_failures gauge",
        f'agent_hub_device_start_failures{{device="{gone}"}} 3',
    )
    evaluate(watch, tmp_path)
    [failing] = of(read(reader), FAILING)
    assert (failing["labels"], failing["device_name"]) == ({"device": gone}, None)


def test_a_rule_that_left_the_catalogue_is_not_in_the_answer(watch: Watch, tmp_path: Path) -> None:
    reader = admin(watch)
    figures(watch, f"{USED} 0.4")
    evaluate(watch, tmp_path)
    watch.desk.execute("UPDATE hub.alert_state SET rule = 'agent-hub-former' WHERE rule = %s", VOLUME)
    assert {row["rule"] for row in read(reader)} == {rule.id for rule in rules.RULES} - {VOLUME}
    evaluate(watch, tmp_path)
    assert watch.desk.rows("SELECT listed FROM hub.alert_state WHERE rule = 'agent-hub-former'") == [(False,)]
