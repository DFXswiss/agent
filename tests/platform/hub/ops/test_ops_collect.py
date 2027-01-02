"""U-HUB-ops (collect): what the hub itself knows for the operations page (`agent_hub.ops.collect`, 08-monitoring.md
section 8): each state of each source with its colour, a source that is not configured or has no current figure grey,
and the state of a device exactly as the platform overview judges it; and the one line of a registered operations source
from its stored results (`agent_hub.ops.sources`)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_hub import __version__
from agent_hub.config import LokiLogin
from agent_hub.crypto.encoding import format_time
from agent_hub.health import backup, subscriptions
from agent_hub.health.backup import BackupState
from agent_hub.health.subscriptions import SubscriptionState, Waiting
from agent_hub.loki import client
from agent_hub.ops import collect, sources
from agent_hub.ops.store import COLOURS, GREEN, GREY, RED, YELLOW, Item
from agent_hub.platform import fleet, fleet_state
from agent_hub.storage import textfile
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.loki.support import PASSWORD, PATH, URL, USER, LogStore, streams_body
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import M6
from tests.platform.hub.monitoring.test_overview import ROOMY

ORG = "0193002d-0000-7000-8000-00000000d0f0"
MINUTE = FIXED_NOW + timedelta(seconds=60)


def shown(found: Item) -> tuple[str, str]:
    return found.state, found.colour


def valid(found: Item, seconds: float = 60) -> bool:
    return (found.measured_at, found.stale_at) == (FIXED_NOW, FIXED_NOW + timedelta(seconds=seconds))


def test_every_state_of_a_source_has_a_colour() -> None:
    """A state one of these areas adds later must get its colour here, else its item is not named."""
    assert set(collect.DEVICE_COLOURS) == set(fleet_state.STATES)
    assert set(collect.BACKUP_COLOURS) | {backup.UNKNOWN} == set(backup.SEVERITY)
    assert set(collect.SUBSCRIPTION_COLOURS) == {subscriptions.OK, subscriptions.WAITING}


def result(kind: str, colour: str, state: str = "ok", *, seconds: float = 180, ahead: float = 0) -> dict[str, Any]:
    """A result as the list of the operations sources answers it, stored now by a clock `ahead` of the hub's."""
    end, at = FIXED_NOW + timedelta(seconds=seconds), FIXED_NOW + timedelta(seconds=ahead)
    times = {"measured_at": format_time(at), "stale_at": format_time(end)}
    return {"kind": kind, "state": state, "colour": colour, **times}


def of_source(*results: dict[str, Any], kind: str = "hub_env", interval: int | None = None) -> Item:
    source = {"id": "a", "kind": kind, "name": "hub-env-a", "interval_seconds": interval, "items": list(results)}
    return sources.source_item(source, FIXED_NOW)


def test_the_worst_result_decides_the_line_of_a_source() -> None:
    """Red, yellow, grey, green, and of equal ones the first; missing or old data keeps a source from being green."""
    assert set(sources.WORST_FIRST) == set(COLOURS)
    good, old = result("hub", GREEN), result("backup", GREY, "outdated")
    never = {**result("log_access", GREY, "not_reported"), "measured_at": None, "stale_at": None}
    high, full = result("host", YELLOW, "high"), result("host", RED, "full")
    for given, state, colour, deciding in (
        ([good, old, high, full], "full", RED, "host"),
        ([good, old, high], "high", YELLOW, "host"),
        ([good, old, never], "outdated", GREY, "backup"),
        ([good, never], "not_reported", GREY, "log_access"),
        ([good, result("tunnel", RED, "unreachable"), full], "unreachable", RED, "tunnel"),
    ):
        found = of_source(*given)
        assert (*shown(found), found.value) == (state, colour, {"result": deciding})
        assert (found.key, found.kind, found.ref, found.name) == ("hub_env:a", "hub_env", "a", "hub-env-a")
    assert (of_source(good, never).measured_at, of_source(good, never).stale_at) == (None, None)
    alone = of_source(result("live_tests", RED, "failed", seconds=93_600), kind="live_tests")
    assert (*shown(alone), alone.value) == ("failed", RED, {})  # its only result needs no name


def test_a_green_source_is_as_old_as_its_oldest_result_and_ends_with_the_first() -> None:
    found = of_source(result("hub", GREEN), result("log_access", GREEN, seconds=600))
    assert (*shown(found), found.value) == ("ok", GREEN, {})
    # the log access counts for 15 minutes, so with 10 of them left it was measured 5 minutes ago at the latest
    assert found.measured_at == FIXED_NOW - timedelta(minutes=5)
    assert found.stale_at == FIXED_NOW + timedelta(minutes=3)


def test_a_result_from_before_the_clock_was_set_back_keeps_a_source_from_being_green() -> None:
    """It arrived at a time that is now in the future, and a fresh result beside it does not hide that."""
    fresh, future = result("hub", GREEN), result("backup", GREEN, seconds=7200, ahead=3600)
    found = of_source(fresh, future)
    assert (*shown(found), found.value) == ("ok", GREY, {"result": "backup"})
    assert shown(of_source(future)) == ("ok", GREY)
    near = result("hub", GREEN, seconds=180.5, ahead=0.5)  # no more than two clocks differ
    assert shown(of_source(near)) == ("ok", GREEN)


def test_a_reporter_whose_clock_is_ahead_never_ends_the_pass() -> None:
    """Its result counts from its arrival, so its end may lie before the time it names."""
    found = of_source(result("host", RED, "full", ahead=300))
    assert valid(found, 180)
    # live tests count by their interval: three of 5 minutes
    found = of_source(result("live_tests", GREEN, "passed", seconds=900, ahead=300), kind="live_tests", interval=300)
    assert valid(found, 900)


@pytest.mark.parametrize(
    ("used", "state", "colour"),
    [(0, "ok", GREEN), (800, "ok", GREEN), (801, "warning", YELLOW), (900, "warning", YELLOW), (901, "critical", RED)],
)
def test_the_data_volume(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, used: int, state: str, colour: str) -> None:
    """The thresholds of its alert rules, each crossed only above the value."""
    monkeypatch.setattr(textfile, "volume", lambda directory: textfile.Volume(size=1000, free=1000 - used))
    found = collect.volume_item(tmp_path, FIXED_NOW)
    assert (*shown(found), found.value) == (state, colour, {"used_percent": round(used / 10)})
    assert valid(found)


def test_the_data_volume_without_a_figure_is_grey(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert collect.volume_item(None, FIXED_NOW) == Item("volume", "volume", "not_measured", GREY)
    assert collect.volume_item(tmp_path / "missing", FIXED_NOW) == Item("volume", "volume", "unknown", GREY)


@pytest.mark.parametrize(
    ("status", "colour"), [("ok", GREEN), ("degraded", YELLOW), ("stale", RED), ("failed", RED), ("unknown", GREY)]
)
def test_the_backup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: str, colour: str) -> None:
    """As the health route judges it, with the time of the last good one, measured when its file was read, not when it
    was collected; without a read of the last minute grey."""
    monkeypatch.setattr(backup, "STATES", backup.StateStore())
    assert collect.backup_item(tmp_path, FIXED_NOW) == Item("backup", "backup", "unknown", GREY, outside=True)
    last = FIXED_NOW - timedelta(hours=7)
    backup.STATES.put(tmp_path, (FIXED_NOW, BackupState(status, (), last, None, None)))
    for seconds in (0, 14):
        found = collect.backup_item(tmp_path, FIXED_NOW + timedelta(seconds=seconds))
        assert (*shown(found), found.value) == (status, colour, {"last_success_at": format_time(last)})
        assert valid(found, backup.CACHE_SECONDS)
    assert collect.backup_item(tmp_path, MINUTE) == Item("backup", "backup", "unknown", GREY, outside=True)
    assert collect.backup_item(None, FIXED_NOW) == Item("backup", "backup", "not_measured", GREY)


def test_the_waiting_subscriptions_are_a_number(monkeypatch: pytest.MonkeyPatch) -> None:
    """Counts alone; the item holds as long as the stored count, from the time it was made."""
    monkeypatch.setattr(subscriptions, "STATES", subscriptions.StateStore())
    assert collect.subscriptions_item(None, FIXED_NOW) == Item("subscriptions", "subscriptions", "not_measured", GREY)
    unknown = Item("subscriptions", "subscriptions", "unknown", GREY, outside=True)
    assert collect.subscriptions_item(ORG, FIXED_NOW) == unknown
    made = FIXED_NOW - timedelta(seconds=10)
    waiting = (Waiting("unreadable", "manual", None), Waiting("renewal_failed", "human_check", None))
    for state, colour, given in (("ok", GREEN, ()), ("waiting", YELLOW, waiting)):
        subscriptions.STATES.put(ORG, SubscriptionState(state, made, given))
        found = collect.subscriptions_item(ORG, FIXED_NOW)
        assert (*shown(found), found.value) == (state, colour, {"waiting": len(given)})
        assert (found.measured_at, found.stale_at) == (made, made + timedelta(seconds=subscriptions.CACHE_SECONDS))
    later = made + timedelta(seconds=subscriptions.CACHE_SECONDS)
    assert shown(collect.subscriptions_item(ORG, later)) == ("unknown", GREY)


# --- log access ------------------------------------------------------------------------------------------------------


@pytest.fixture
def logs(monkeypatch: pytest.MonkeyPatch) -> LogStore:
    """A double of the log store behind the hub's client."""
    found = LogStore(body=streams_body([], "matrix"))
    monkeypatch.setattr(client, "transport", found.transport())
    return found


LOGIN = LokiLogin(URL, USER, PASSWORD)


def test_the_log_access_is_one_query_that_reads_no_line(logs: LogStore) -> None:
    found = collect.log_access_item(LOGIN, FIXED_NOW)
    assert (*shown(found), found.value) == ("ok", GREEN, {})
    assert valid(found, collect.LOG_ACCESS_FRESH_SECONDS)
    ((method, path, query, _headers),) = logs.requests
    assert (method, path, query["query"], query["limit"]) == ("GET", PATH, "vector(1)", "1")
    assert query["start"] == query["end"]


@pytest.mark.parametrize(
    "failure",
    [
        {"status": 403},
        {"status": 500, "body": b"broken"},
        {"body": {"status": "success"}},
        {"raises": httpx.ConnectError("no way")},
        {"raises": TimeoutError()},
    ],
    ids=["refused", "broken", "no-result", "unreachable", "slow"],
)
def test_a_log_store_that_does_not_answer_is_red(logs: LogStore, failure: dict[str, Any]) -> None:
    """The item says that the access failed and nothing of the answer."""
    for name, value in failure.items():
        setattr(logs, name, value)
    found = collect.log_access_item(LOGIN, FIXED_NOW)
    assert (*shown(found), found.value) == ("failed", RED, {})
    assert valid(found, collect.LOG_ACCESS_FRESH_SECONDS)


def test_an_answer_that_is_too_large_is_red(logs: LogStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "MAX_BODY_BYTES", 8)
    assert shown(collect.log_access_item(LOGIN, FIXED_NOW)) == ("failed", RED)


def test_without_a_login_the_log_access_is_not_measured(logs: LogStore) -> None:
    assert collect.log_access_item(None, FIXED_NOW) == Item("log_access", "log_access", "not_measured", GREY)
    assert logs.requests == []


# --- devices ---------------------------------------------------------------------------------------------------------


def device_items(watch: Watch) -> dict[str, Item]:
    with watch.hub.pool.connection() as connection:
        found = collect.device_items(connection, watch.now(), watch.hub.config.device_online_seconds)
    return {str(item.ref): item for item in found}


def test_a_device_in_each_state(watch: Watch) -> None:
    """The one state of the platform overview, its reasons as codes, and the last contact of an offline device alone."""
    desk = watch.desk
    online, paused, restricted, offline = watch.own, watch.shared, desk.scene.other_device, desk.scene.device
    for device in (online, paused, offline):
        desk.set_capacity(device, ROOMY)
    desk.set_capacity(restricted, M6)
    desk.execute(
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_by = %s,"
        " placement_pause_reason = 'maintenance' WHERE id = %s",
        watch.now(),
        watch.admin.id,
        paused.id,
    )
    desk.offline(offline)
    desk.execute("UPDATE hub.device SET name_hint = NULL")
    desk.execute("UPDATE hub.device SET host_name = 'device-b' WHERE id = %s", paused.id)  # a platform device
    for device, name in ((online, "device-a"), (restricted, "Device-B")):
        desk.execute("UPDATE hub.device SET name_hint = %s WHERE id = %s", name, device.id)
    found = device_items(watch)
    assert {key: (*shown(item), item.name) for key, item in found.items()} == {
        online.id: ("online", GREEN, "device-a"),
        paused.id: ("paused", YELLOW, "device-b"),
        restricted.id: ("restricted", YELLOW, "Device-B"),
        offline.id: ("offline", RED, None),
    }
    assert found[online.id].value == {"reasons": []}
    # two devices of one name are told apart by the number the overview gives them
    assert {found[paused.id].value["number"], found[restricted.id].value["number"]} == {1, 2}
    assert found[restricted.id].value["reasons"] == ["capacity_low"]
    assert found[offline.id].value["reasons"] == ["offline"]
    assert found[offline.id].value["last_seen_at"] == format_time(watch.now())
    for key, item in found.items():
        assert (item.key, item.kind) == (f"device:{key}", "device")
        assert valid(item)


def test_guests_and_vms_never_change_a_device(watch: Watch) -> None:
    """08-monitoring.md section 1.2: a broken VM and one without memory leave the device's item as it was."""
    watch.desk.set_capacity(watch.own, ROOMY)
    before = device_items(watch)[watch.own.id]
    vm = watch.vm(watch.own, watch.mine.default_wg)
    watch.sample("vm", vm, watch.own, state="broken", reachable=False, mem_used_bytes=4000)
    assert device_items(watch)[watch.own.id] == before


def test_a_removed_device_is_no_item(watch: Watch) -> None:
    watch.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", watch.own.id)
    assert watch.own.id not in device_items(watch)


def test_all_items_of_a_pass(watch: Watch) -> None:
    """One item of each kind of the hub's own environment beside the devices; a bare hub measures only itself."""
    bare = replace(watch.hub.config, data_volume_dir=None, backup_status_dir=None, health_subscription_org=None)
    with watch.hub.pool.connection() as connection:
        found = collect.items(connection, bare, watch.now(), watch.now())
    alone = [item for item in found if item.kind != "device"]
    assert [(item.key, *shown(item)) for item in alone] == [
        ("hub", "ok", GREEN),
        ("database", "ok", GREEN),
        ("volume", "not_measured", GREY),
        ("backup", "not_measured", GREY),
        ("subscriptions", "not_measured", GREY),
    ]
    assert alone[0].value == {"version": __version__, "commit": bare.commit}
    assert {item.kind for item in found} == collect.KINDS
    assert len({item.key for item in found}) == len(found)


def test_a_name_is_cut_to_what_the_table_takes(monkeypatch: pytest.MonkeyPatch) -> None:
    row = {
        "device_id": ORG,
        "status": {"state": "offline", "reasons": []},
        "last_seen_at": None,
        "host_name": None,
        "name_hint": "d" * 300,
    }
    monkeypatch.setattr(fleet, "central_hosts", lambda connection: [])
    monkeypatch.setattr(fleet, "device_rows", lambda *args: [row])
    connection: Any = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchall=lambda: [(ORG,)]))
    (found,) = collect.device_items(connection, FIXED_NOW, 60)
    assert (found.name, found.value) == ("d" * collect.NAME_MAX, {"reasons": []})  # never seen: no last contact
