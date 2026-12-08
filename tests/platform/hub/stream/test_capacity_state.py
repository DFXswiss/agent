"""CAPACITY-STATE (owner, 2026-12-04: "Hier verstehe ich nicht, warum der sagt, dass die Kapazität knapp ist"): a
runner's heartbeat over the real device socket, then every device list of the API names what is short - the really
free RAM, the promise, the queue - with the figures it came from. The M6 case is the contract fixture the web's device
card and the agent tool's `device list` show (web/tests/ui/devices.test.tsx, tests/platform/tool/test_devices.py), so
the three show the same state."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from tests.platform.hub.conftest import HubHarness, contracts_registry
from tests.platform.hub.events.support import Scene
from tests.platform.hub.stream.support import LiveHub, device_key, wait_for

ROOT = Path(__file__).resolve().parents[4]
FIXTURES = ROOT / "contracts" / "fixtures"
HEARTBEAT = json.loads((FIXTURES / "ws/device/heartbeat/valid/memory-queue.json").read_text())
"""The M6's heartbeat as its runner sends it now: 11.5 GiB really free, one VM slot, two work VMs of 8 GiB waiting."""
SERVED = json.loads((FIXTURES / "api/org-devices.response/valid/capacity-reasons.json").read_text())["devices"][0]
"""The M6's row as the hub serves it (the fixture the web and the agent tool read)."""


def _stored(hub: HubHarness, device: str) -> Any:
    with hub.pool.connection() as connection:
        row = connection.execute("SELECT capacity FROM hub.device WHERE id = %s", (uuid.UUID(device),)).fetchone()
    return None if row is None else row[0]


def _beat(scene: Scene, hub: HubHarness, live: LiveHub, capacity: dict[str, int]) -> None:
    client = live.device(device_key(hub.keys, scene.device, scene.org))
    assert client.hint()["type"] == "hello"
    client.heartbeat(capacity)
    assert wait_for(lambda: _stored(hub, scene.device.id) == capacity)


def _lists(scene: Scene) -> dict[str, dict[str, Any]]:
    """The scene device's row in every device list of the API a member reads, validated against its contract."""
    reader = scene.reader.browser
    admin = scene.admin.browser
    found: dict[str, dict[str, Any]] = {}
    for name, response, contract, key in (
        ("org", reader.get(f"/v1/orgs/{scene.org}/devices"), "api/org-devices.response.json", "devices"),
        ("workgroup", reader.get(f"/v1/workgroups/{scene.wg}"), "api/workgroup-get.response.json", "devices"),
        (
            "monitoring",
            admin.get(f"/v1/monitoring/overview?org={scene.org}"),
            "api/monitoring-overview.response.json",
            "devices",
        ),
    ):
        assert response.status_code == 200, (name, response.text)
        body = response.json()
        contracts_registry().validate(contract, body)
        found[name] = next(item for item in body[key] if item["device_id"] == scene.device.id)
    return found


def test_the_m6_waits_for_its_queue_and_is_not_short_of_memory(scene: Scene, hub: HubHarness, live: LiveHub) -> None:
    """The M6: 11.5 GiB really free and one VM slot, two work VMs of 8 GiB in its queue. The warning stays (the queue
    will take the RAM, so the device ranks after one without a queue), but it names the queue, not the memory, and the
    row is exactly what the web and the agent tool are tested with."""
    _beat(scene, hub, live, HEARTBEAT["capacity"])
    for name, row in _lists(scene).items():
        assert (row["capacity_low"], row["capacity_reasons"]) == (True, ["queued"]), name
        assert row["capacity"] == HEARTBEAT["capacity"], name
    # the warning, its reasons and the figures the web card draws (`Capacity.fields`)
    figures = ("capacity_low", "capacity_reasons", "memory_use", "cpu_use", "session_limit")
    served = {key: SERVED[key] for key in figures}
    # the served fixture is the hub's answer for this heartbeat, apart from the counters it does not need
    org_row = _lists(scene)["org"]
    assert {key: org_row[key] for key in served} == served
    assert {key: org_row["capacity"][key] for key in SERVED["capacity"]} == SERVED["capacity"]


M6 = HEARTBEAT["capacity"]


@pytest.mark.parametrize(
    ("change", "reasons"),
    [
        # really short of memory (measured): `memory`, red on the web
        (
            {"memory_free_mib": 1024, "memory_measured_free_mib": 1024, "memory_queued_mib": 0, "vms_queued": 0},
            ["memory"],
        ),
        # the RAM is free, every VM place is promised: `promised`
        ({"memory_free_mib": 0, "memory_promised_mib": 57344, "memory_queued_mib": 0, "vms_queued": 0}, ["promised"]),
        # nothing waits and 11.5 GiB are free: no warning at all
        ({"memory_queued_mib": 0, "vms_queued": 0}, []),
        # the CPU over its bound beside the queue
        ({"cpu_load_pct": 99}, ["cpu", "queued"]),
        # really short of memory while VMs wait: both named
        ({"memory_free_mib": 1024, "memory_measured_free_mib": 1024}, ["memory", "queued"]),
    ],
)
def test_every_list_names_what_is_short(
    scene: Scene, hub: HubHarness, live: LiveHub, change: dict[str, int], reasons: list[str]
) -> None:
    capacity = {**M6, **change}
    _beat(scene, hub, live, capacity)
    for name, row in _lists(scene).items():
        assert (row["capacity_low"], row["capacity_reasons"]) == (bool(reasons), reasons), name


def test_a_runner_before_the_change_is_read_as_before(scene: Scene, hub: HubHarness, live: LiveHub) -> None:
    """Old data: a runner before CAPACITY-STATE reported its room less its queue in one figure; the hub cannot tell a
    queue from a short host there and names it `memory`, as it warned before."""
    old = {key: M6[key] for key in M6 if not key.startswith("memory_") and key != "vms_queued"}
    _beat(scene, hub, live, {**old, "memory_free_mib": 0})
    for name, row in _lists(scene).items():
        assert (row["capacity_low"], row["capacity_reasons"]) == (True, ["memory"]), name
