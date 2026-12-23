"""U-HUB-guestlink (timing, ML-06 first part, Review 2 fix 6; rule E-87, ADR-1191 section 6): the section `guest_links`
makes `GET /v1/device/state`, the open violation V1 of the hub call inventory, no slower and adds no statement to it.

The scene is the one of V1's own timing test (`tests/platform/hub/sessions/test_device_state_timing.py`, scene
`original`: the estate of `test_runner_version_timing.py`, the measured device's VMs with their occupying sessions and
the checkpoints of every task). The whole request is measured at the hub (`HubTime`, the first request cold, then
`TRIES` more) twice on the same scene: with every section of the hub, and with the section `guest_links` taken out of
the registry (`agent_hub.device.state.sections`), its field then absent as for a hub before it. The hub's own timing
(`agent_hub.http.timing.TIMINGS`) counts the statements of the route in each run. The test asserts that both runs ran
the same statements, the same number of times, and prints every figure of both; the figures are the before and after of
`docs/platform/hub-call-inventory/M-PR2235.md` (from CI). Whether a single request of V1 stays below 100 ms is V1's own
test and is not asserted here.
"""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.device import state
from agent_hub.guestlink import device_state
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, HubTime, _estate
from tests.platform.hub.sessions.test_device_state_timing import (
    CHECKPOINT_TABLES,
    ROUTE,
    TABLES,
    TRIES,
    _checkpoints,
    _route_statements,
    _vms,
)
from tests.platform.hub.tasks.support import Desk


def _run(fleet: Fleet, desk: Desk, monkeypatch: pytest.MonkeyPatch) -> tuple[list[float], dict[str, int]]:
    """The seconds of `1 + TRIES` requests of the device state and the statements they ran, per statement shape."""
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    client = fleet.client(desk.scene.device)
    before = _route_statements()
    for _ in range(1 + TRIES):  # the first one cold
        response = client.get(ROUTE)
        assert response.status_code == 200, response.text
    monkeypatch.setattr(desk.hub.app, "middleware_stack", stack)
    ran = {
        shape: count - before.get(shape, (0, 0, 0.0))[0]
        for shape, (count, _over, _largest) in _route_statements().items()
    }
    return hub_time.seconds, {shape: count for shape, count in ran.items() if count}


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_guest_link_section_adds_no_statement_to_the_device_state(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk(org_device_scene(world))
    _estate(desk, owner)
    _vms(owner, desk, elsewhere=False)
    _checkpoints(owner, desk)
    quiet(migrated_db, *dict.fromkeys((*SEEDED, *TABLES, *CHECKPOINT_TABLES)))
    registered = state.sections()
    assert device_state.SECTION in registered
    others = tuple(item for item in registered if item is not device_state.SECTION)
    # one request before both runs: what a first read of the device's state writes once (its read log row) falls into
    # neither run, so the two runs compare the same requests
    assert fleet.client(desk.scene.device).get(ROUTE).status_code == 200
    with_section, ran_with = _run(fleet, desk, monkeypatch)
    monkeypatch.setattr(state, "sections", lambda: others)
    without_section, ran_without = _run(fleet, desk, monkeypatch)
    for name, seconds, ran in (("with", with_section, ran_with), ("without", without_section, ran_without)):
        print(
            f"device state {name} the section guest_links: slowest {max(seconds) * 1000:.1f} ms,"
            f" cold {seconds[0] * 1000:.1f} ms, every request ms {[round(value * 1000, 1) for value in seconds]},"
            f" {sum(ran.values())} statements in {1 + TRIES} requests"
        )
    assert ran_with == ran_without  # the section runs no statement of its own
