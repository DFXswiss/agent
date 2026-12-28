"""U-HUB-monitoring (overview): `GET /v1/monitoring/overview?org=` - the three levels, the rights filter of 08 section 6
(shared platform device, foreign workgroup), `stale`, `capacity_low` and usage (03-api.md section 4.11; R-7.1, R-7.2,
R-7.6)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import parse_time
from agent_hub.monitoring import read
from agent_hub.workgroups import read as workgroups_read
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_stream import MEMORY
from tests.platform.hub.orgs.support import new_id

FIGURES = Path(__file__).parents[4] / "contracts/fixtures/api/monitoring-overview.response/valid/figures.json"

USAGE = {
    "requests": 3,
    "input_tokens": 1200,
    "output_tokens": 300,
    "cache_read_tokens": 50,
    "cache_write_tokens": 20,
    "thinking_tokens": 10,
    "cost_micro_usd": 4500,
    "cost_basis": "provider",
    "context_used_tokens": 9000,
    "context_window_tokens": 128000,
    "last_provider": "test-provider",
}

ROOMY = {"vm_memory_budget_mib": 65536, "vm_memory_used_mib": 0, "pool_ready": 0, "memory_free_mib": 65536}
"""The capacity of a device that reports its free RAM; one that does not is `unreported` (VM-SLOTS.md)."""


def overview(watch: Watch, actor: Any, org: str | None = None) -> dict[str, Any]:
    response = actor.browser.get("/v1/monitoring/overview", params={"org": org or watch.mine.id})
    assert response.status_code == 200, response.text
    return dict(response.json())


def by(items: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    return {item[key]: item for item in items}


def add_usage(watch: Watch, session: str) -> None:
    columns = ", ".join(["session_id", *USAGE, "updated_at"])
    params = [session, *USAGE.values(), watch.now()]
    watch.desk.execute(f"INSERT INTO hub.usage_counter ({columns}) VALUES ({', '.join(['%s'] * len(params))})", *params)


def test_the_admin_sees_devices_vms_and_sessions(watch: Watch) -> None:
    default, hidden = watch.mine.default_wg, watch.hidden
    vm = watch.vm(watch.own, default)
    hidden_vm = watch.vm(watch.own, hidden, "stopped")
    watch.vm(watch.own, None, "pool")
    watch.vm(watch.own, default, "deleted")
    task, session = watch.session(watch.own, default)
    _, hidden_session = watch.session(watch.own, hidden)
    _, ended = watch.session(watch.own, default, state="stopped")
    _, gone = watch.session(watch.own, default, state="stopped")
    watch.desk.execute("UPDATE hub.session SET ended_at = %s WHERE id = %s", watch.now() - timedelta(minutes=5), ended)
    watch.desk.execute("UPDATE hub.session SET ended_at = %s WHERE id = %s", watch.now() - timedelta(minutes=16), gone)
    add_usage(watch, session)
    watch.desk.set_capacity(watch.own, ROOMY)
    own_ts = watch.sample("device", watch.own.id, watch.own, age=20, cpu_ratio=1.25)
    watch.sample("device", watch.own.id, watch.own, age=40, cpu_ratio=0.25)
    watch.sample("vm", vm, watch.own, age=5)
    watch.sample("session", session, watch.own, age=5, state="working", mem_used_bytes=None)

    body = overview(watch, watch.admin)

    devices = by(body["devices"], "device_id")
    assert set(devices) == {watch.own.id, watch.shared.id}
    own = devices[watch.own.id]
    assert (own["online"], own["capacity_low"], own["stale"]) == (True, False, False)
    assert own["latest"]["ts"] == own_ts.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    assert own["latest"]["cpu_ratio"] == 1.25
    assert "free_vm_slots" not in own["latest"]
    assert (devices[watch.shared.id]["latest"], devices[watch.shared.id]["stale"]) == (None, True)
    vms = by(body["vms"], "vm_id")
    assert set(vms) == {vm, hidden_vm}
    assert vms[vm] == {
        "vm_id": vm,
        "device_id": watch.own.id,
        "wg_id": default,
        "state": "running",
        "latest": vms[vm]["latest"],
        "stale": False,
        "cpu_state": None,
        "sessions_total": 0,
    }
    assert vms[hidden_vm]["state"] == "stopped"
    assert vms[hidden_vm]["latest"] is None
    sessions = by(body["sessions"], "session_id")
    assert set(sessions) == {session, hidden_session, ended}
    found = sessions[session]
    assert (found["task_id"], found["wg_id"], found["state"]) == (task, default, "working")
    assert found["latest"]["mem_used_bytes"] is None
    assert found["usage"] == {**USAGE, "updated_at": found["usage"]["updated_at"]}
    assert sessions[ended]["usage"] is None


def test_a_member_sees_only_readable_workgroups(watch: Watch) -> None:
    vm = watch.vm(watch.own, watch.mine.default_wg)
    watch.vm(watch.own, watch.hidden)
    _, session = watch.session(watch.own, watch.mine.default_wg)
    watch.session(watch.own, watch.hidden)
    body = overview(watch, watch.member)
    assert {item["device_id"] for item in body["devices"]} == {watch.own.id, watch.shared.id}
    assert [item["vm_id"] for item in body["vms"]] == [vm]
    assert [item["session_id"] for item in body["sessions"]] == [session]


def test_a_shared_platform_device_shows_only_its_totals_to_each_org(watch: Watch) -> None:
    mine_vm = watch.vm(watch.shared, watch.mine.default_wg)
    other_vm = watch.vm(watch.shared, watch.other.default_wg)
    _, mine_session = watch.session(watch.shared, watch.mine.default_wg)
    _, other_session = watch.session(watch.shared, watch.other.default_wg, watch.other)
    watch.sample("device", watch.shared.id, watch.shared, free_mem_bytes=1 << 30)
    for entity_kind, entity_id in (("vm", mine_vm), ("vm", other_vm), ("session", other_session)):
        watch.sample(entity_kind, entity_id, watch.shared)
    mine = overview(watch, watch.member)
    other = overview(watch, watch.other.founder, watch.other.id)
    shared_mine = by(mine["devices"], "device_id")[watch.shared.id]
    shared_other = by(other["devices"], "device_id")[watch.shared.id]
    assert shared_mine == shared_other
    assert shared_mine["latest"]["free_mem_bytes"] == 1 << 30
    assert [item["vm_id"] for item in mine["vms"]] == [mine_vm]
    assert [item["session_id"] for item in mine["sessions"]] == [mine_session]
    assert [item["device_id"] for item in other["devices"]] == [watch.shared.id]
    assert [item["vm_id"] for item in other["vms"]] == [other_vm]
    assert [item["session_id"] for item in other["sessions"]] == [other_session]


def test_stale_and_capacity_low(watch: Watch) -> None:
    watch.desk.set_capacity(watch.own, ROOMY)
    watch.sample("device", watch.own.id, watch.own, age=60)
    watch.sample("device", watch.shared.id, watch.shared, age=60.001)
    watch.desk.set_capacity(
        watch.shared,
        {"vm_memory_budget_mib": 65536, "vm_memory_used_mib": 65536, "pool_ready": 0, "memory_free_mib": 0},
    )
    devices = by(overview(watch, watch.admin)["devices"], "device_id")
    assert (devices[watch.own.id]["stale"], devices[watch.own.id]["capacity_low"]) == (False, False)
    assert (devices[watch.shared.id]["stale"], devices[watch.shared.id]["capacity_low"]) == (True, True)
    watch.desk.offline(watch.own)
    assert by(overview(watch, watch.admin)["devices"], "device_id")[watch.own.id]["online"] is False


def test_an_org_without_entities(watch: Watch) -> None:
    lonely = watch.world.private_org()
    assert overview(watch, lonely.founder, lonely.id) == {
        "devices": [],
        "vms": [],
        "sessions": [],
        "workvms": [],
        "sessions_total": 0,
        "truncated": False,
        "devices_truncated": False,
        "summary": {"capacity_low": 0, "memory_alarms": 0, "unassigned": 0},
    }


def test_the_overview_serves_the_figures_of_the_shared_fixture(watch: Watch) -> None:
    """M6 (`contracts/fixtures/api/monitoring-overview.response/valid/figures.json`, which the web client renders and
    the agent tool prints as well): a device with its load score and its network rates (10 000 and 20 000
    bytes in 10 s), a VM with a fresh memory alarm, a VM of a device the org does not list, a session on that VM and one
    without a VM, and a work VM whose alarm is stale - the hub serves the fixture's figures and `summary`."""
    fixture = json.loads(FIGURES.read_text())
    wg = watch.mine.default_wg
    watch.desk.set_capacity(watch.own, fixture["devices"][0]["capacity"])
    measured = fixture["devices"][0]["load"]
    watch.desk.measure(watch.own, measured["cpu_pct"], measured["memory_pct"])
    watch.sample("device", watch.own.id, watch.own, age=15, net_rx_bytes=100000, net_tx_bytes=200000)
    watch.sample("device", watch.own.id, watch.own, age=5, net_rx_bytes=110000, net_tx_bytes=220000)
    vm = watch.vm(watch.own, wg)
    watch.sample("vm", vm, watch.own, age=5, memory=MEMORY)
    unlisted = watch.vm(watch.shared, wg)
    watch.desk.execute(
        "UPDATE hub.org_member SET removed_seq = 99 WHERE org_id = %s AND principal_id = %s",
        watch.mine.id,
        watch.shared.id,
    )
    _, placed = watch.session(watch.own, wg)
    watch.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, placed)
    add_usage(watch, placed)
    _, loose = watch.session(watch.own, wg, state="suspended")
    watch.sample("workvm", "wvm-0a000071", watch.own, age=120, session=placed, memory=MEMORY)

    body = overview(watch, watch.admin)

    assert body["summary"] == fixture["summary"]
    [device] = body["devices"]
    expected = fixture["devices"][0]
    # the device's load (ADR-819): the score and its two figures as the hub stored the measurement, fresh at its clock
    for key in ("score_pct", "cpu_pct", "memory_pct", "fresh"):
        assert device["load"][key] == expected["load"][key], key
    assert "cpu_use" not in device
    for key in ("capacity_low", "capacity_reasons", "memory_use"):
        assert device[key] == expected[key], key
    rates = ("net_rx_rate", "net_tx_rate")
    assert [device["latest"][key] for key in rates] == [expected["latest"][key] for key in rates] == [1000.0, 2000.0]
    # the shares of memory and disk in use (1000 of 4000, 2000 of 8000); the available memory inside a VM (1 of 8 GiB)
    shares = ("mem_share", "disk_share", "guest_mem_available_share")
    served = [device["latest"][key] for key in shares]
    assert served == [expected["latest"][key] for key in shares] == [0.25, 0.25, None]
    placed_vm = by(body["vms"], "vm_id")[vm]
    assert placed_vm["latest"]["guest_mem_available_share"] == fixture["vms"][0]["latest"]["guest_mem_available_share"]
    assert placed_vm["latest"]["guest_mem_available_share"] == 0.125
    # the moment the device's sample (5 s old) turns stale: 60 s after it was taken
    stale_at = parse_time(device["latest"]["ts"]) + timedelta(seconds=read.STALE_SECONDS)
    assert parse_time(device["latest"]["stale_at"]) == stale_at
    assert {item["vm_id"] for item in body["vms"]} == {vm, unlisted}
    assert {item["session_id"]: item["vm_id"] for item in body["sessions"]} == {placed: vm, loose: None}
    assert [item["vm_id"] for item in fixture["sessions"]] == [fixture["vms"][0]["vm_id"], None]
    # the share of the context window in use (9 000 of 128 000 tokens); none without usage
    contexts = {item["session_id"]: item["context_share"] for item in body["sessions"]}
    assert contexts == {placed: fixture["sessions"][0]["context_share"], loose: None}
    assert fixture["sessions"][0]["context_share"] == 9000 / 128000
    [workvm] = body["workvms"]
    assert (workvm["stale"], workvm["latest"]["mem_alarms"]) == (True, ["reserve", "pressure"])


def test_the_unassigned_sessions_are_counted_before_the_cap(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """M6: `summary.unassigned` counts every session without a listed VM - none, a deleted one or one of a workgroup
    the member does not read - also beyond `SESSIONS_MAX`."""
    wg = watch.mine.default_wg
    gone = watch.vm(watch.own, wg, "deleted")
    hidden = watch.vm(watch.own, watch.hidden)
    placed = watch.vm(watch.own, wg)
    sessions = [watch.session(watch.own, wg)[1] for _ in range(4)]
    for session, vm in zip(sessions, (gone, hidden, placed), strict=False):
        watch.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, session)
    monkeypatch.setattr(read, "SESSIONS_MAX", 1)
    body = overview(watch, watch.member)
    assert (len(body["sessions"]), body["sessions_total"]) == (1, 4)
    assert body["summary"]["unassigned"] == 3


def test_the_work_vm_memory_alarms_are_counted_before_the_cap(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """M6: `summary.memory_alarms` counts the work VMs with a fresh alarm of every session the member sees, also of the
    sessions beyond `SESSIONS_MAX`; a stale alarm, a work VM without an alarm and one of a workgroup the member does not
    read count no more."""
    wg = watch.mine.default_wg
    sessions = [watch.session(watch.own, wg)[1] for _ in range(3)]
    for number, session in enumerate(sessions[:2]):
        watch.sample("workvm", f"wvm-0b00000{number}", watch.own, age=5, session=session, memory=MEMORY)
    watch.sample("workvm", "wvm-0b000002", watch.own, age=120, session=sessions[2], memory=MEMORY)
    watch.sample("workvm", "wvm-0b000003", watch.own, age=5, session=sessions[2])
    _, hidden = watch.session(watch.own, watch.hidden)
    watch.sample("workvm", "wvm-0b000004", watch.own, age=5, session=hidden, memory=MEMORY)
    assert overview(watch, watch.member)["summary"]["memory_alarms"] == 2
    monkeypatch.setattr(read, "SESSIONS_MAX", 1)
    body = overview(watch, watch.member)
    assert (len(body["sessions"]), body["sessions_total"]) == (1, 3)
    # the listed session (the newest) has only the work VMs without a fresh alarm; the two alarms are of the others
    assert {item["workvm_id"] for item in body["workvms"]} == {"wvm-0b000002", "wvm-0b000003"}
    assert body["summary"]["memory_alarms"] == 2


def test_a_work_vm_whose_deletion_was_confirmed_is_listed_no_more(watch: Watch) -> None:
    """Task 01a297b9: a work VM whose newest sample is the runner's `deleted` sample leaves the org's overview at once,
    also when an older `running` sample arrives after it; a work VM that only stopped being sampled (a runner offline)
    stays, stale, until the grace ends."""
    session = watch.session(watch.own, watch.mine.default_wg)[1]
    watch.sample("workvm", "wvm-0c000001", watch.own, age=30, session=session)
    watch.sample("workvm", "wvm-0c000001", watch.own, age=10, session=session, state="deleted")
    watch.sample("workvm", "wvm-0c000002", watch.own, age=10, session=session, state="deleted")
    watch.sample("workvm", "wvm-0c000002", watch.own, age=40, session=session)  # delivered late
    watch.sample("workvm", "wvm-0c000003", watch.own, age=120, session=session)
    body = overview(watch, watch.member)
    listed = by(body["workvms"], "workvm_id")
    assert set(listed) == {"wvm-0c000003"}
    assert (listed["wvm-0c000003"]["state"], listed["wvm-0c000003"]["stale"]) == ("running", True)


def test_a_deletion_confirmed_between_the_two_reads_is_not_shown(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #1887: the list of work VMs (`org_view`) and their newest samples (`latest_samples`) are two
    statements; a `deleted` sample that commits between them never shows a work VM in the state `deleted`. Both read
    one snapshot, so this answer shows the VM as it was and the next one shows it no more."""
    session = watch.session(watch.own, watch.mine.default_wg)[1]
    watch.sample("workvm", "wvm-0c000004", watch.own, age=30, session=session)
    original = read.org_view

    def racing(*args: Any, **kwargs: Any) -> Any:
        view = original(*args, **kwargs)
        watch.sample("workvm", "wvm-0c000004", watch.own, age=1, session=session, state="deleted")
        return view

    monkeypatch.setattr(read, "org_view", racing)
    (shown,) = overview(watch, watch.member)["workvms"]
    assert (shown["workvm_id"], shown["latest"]["state"]) == ("wvm-0c000004", "running")
    monkeypatch.setattr(read, "org_view", original)
    assert overview(watch, watch.member)["workvms"] == []


def test_a_sample_carries_the_network_rates_since_the_sample_before(watch: Watch) -> None:
    """M6: the rates are computed when a sample is read (`read.net_rates`): none for the first sample, bytes per second
    since the sample before, none after a counter reset or without the counter."""
    vm = watch.vm(watch.own, watch.mine.default_wg)

    def rates() -> list[Any]:
        latest = by(overview(watch, watch.admin)["vms"], "vm_id")[vm]["latest"]
        return [latest["net_rx_rate"], latest["net_tx_rate"]]

    watch.sample("vm", vm, watch.own, age=40, net_rx_bytes=1000, net_tx_bytes=1000)
    assert rates() == [None, None]
    watch.sample("vm", vm, watch.own, age=30, net_rx_bytes=1500, net_tx_bytes=3000)
    assert rates() == [50.0, 200.0]
    watch.sample("vm", vm, watch.own, age=20, net_rx_bytes=10, net_tx_bytes=None)
    assert rates() == [None, None]
    assert read.net_rates(watch.now(), 1, 1, (None, None, None)) == {"net_rx_rate": None, "net_tx_rate": None}


def test_a_share_is_given_only_between_values_that_fit_together() -> None:
    """E-58 (the hub computes every figure once): `read.share` is the one rule of the CPU, memory, disk and available
    shares - used over present, none without both values, without a positive present value or when the used value
    exceeds it (a VM's host footprint may lie a little above its RAM)."""
    assert read.share(1, 4) == 0.25
    assert read.share(4, 4) == 1.0
    assert read.share(0, 4) == 0.0
    assert read.share(None, 4) is None
    assert read.share(1, None) is None
    assert read.share(1, 0) is None
    assert read.share(16 * 2**30, 8 * 2**30) is None


def test_devices_beyond_the_cap_are_reported(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-086 section 2 (KOR-35): the devices come from the org's device list; when its cap cuts them the overview
    says so (`devices_truncated`) instead of hiding the rest silently."""
    assert overview(watch, watch.admin)["devices_truncated"] is False
    monkeypatch.setattr(workgroups_read, "DEVICES_MAX", 1)
    body = overview(watch, watch.admin)
    assert (len(body["devices"]), body["devices_truncated"]) == (1, True)


def test_sessions_are_bounded_most_recently_active_first(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-086 section 2 (KOR-35): at most `SESSIONS_MAX` sessions, ordered by the hub time of their newest state
    transition (else their creation), ties by ID, with `sessions_total` and `truncated`."""
    wg = watch.mine.default_wg
    first = watch.session(watch.own, wg)[1]
    watch.hub.clock.advance(5)
    second = watch.session(watch.own, wg)[1]
    watch.hub.clock.advance(5)
    third = watch.session(watch.own, wg)[1]
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at) VALUES (%s, 1, 'working',"
            " %s, %s)",
            (first, watch.now(), watch.now() + timedelta(seconds=1)),
        )
    body = overview(watch, watch.admin)
    assert [item["session_id"] for item in body["sessions"]] == [first, third, second]
    assert (body["sessions_total"], body["truncated"]) == (3, False)
    monkeypatch.setattr(read, "SESSIONS_MAX", 2)
    body = overview(watch, watch.admin)
    assert [item["session_id"] for item in body["sessions"]] == [first, third]
    assert (body["sessions_total"], body["truncated"]) == (3, True)


def test_overview_refusals(watch: Watch) -> None:
    for org in (watch.mine.id, new_id(), "nope"):
        response = watch.other.founder.browser.get(
            "/v1/monitoring/overview", params={"org": org}, extensions={"contract": False}
        )
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    response = watch.admin.browser.get("/v1/monitoring/overview", extensions={"contract": False})
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/org"]}},
    )
    response = watch.admin.browser.get(
        "/v1/monitoring/overview", params={"org": watch.mine.id, "x": "1"}, extensions={"contract": False}
    )
    assert response.status_code == 400


def test_a_removed_device_disappears(watch: Watch) -> None:
    watch.desk.execute(
        "UPDATE hub.org_member SET removed_seq = 99 WHERE org_id = %s AND principal_id = %s",
        watch.mine.id,
        watch.own.id,
    )
    assert {item["device_id"] for item in overview(watch, watch.admin)["devices"]} == {watch.shared.id}
    watch.desk.execute("UPDATE hub.device SET capacity = %s WHERE id = %s", Jsonb({}), watch.shared.id)
    assert overview(watch, watch.admin)["devices"][0]["capacity_low"] is True
