"""U-HUB-guestlink (timing, ML-06 first part; rule E-87, ADR-1191 section 6): the section `guest_links` adds no
statement to `GET /v1/device/state`, the open violation V1 of the hub call inventory, and makes it no slower than with
the switch off, and the key lookup of every device request, which now also reads the device's kind, stays within
100 ms.

The scene is the one of V1's own timing test (`tests/platform/hub/sessions/test_device_state_timing.py`, scene
`original`: the estate of `test_runner_version_timing.py` with its devices, the measured device's VMs with their
occupying sessions and the checkpoints of every task). The measured device is made a platform device, so the section
really yields `guest_links` (on an organization's own device it is absent with the switch on or off).

- The whole request is measured at the hub (`HubTime`, the first request cold, then `TRIES` more) twice on the same
  scene: with the switch `guest_hub_link` on, where the answer names `guest_links` true, and with it read as off by the
  section, where the answer leaves it out. The hub's own timing (`agent_hub.http.timing.TIMINGS`) counts the statements
  of the route in each run. Asserted: both runs ran the same statements the same number of times, and the median of
  the warm requests with the switch on stays within `MARGIN_SHARE` and `MARGIN_SECONDS` of the median with it off.
  The whole request is not asserted within 100 ms: it stays V1, an open violation of its own; every figure of both
  runs is printed, so the before and after stand next to each other.
- The key lookup (`agent_hub.device.keys.RESOLVE`) in its text before this change and in its text now, each on a new
  connection (`launcher.timing.statement_figures`), for the measured platform device and for an organization's own
  device of the scene (whose lookup also reads its membership), every execution asserted within 100 ms and printed.

What it proves: the section changes which fields the answer has and nothing of the statements behind it or of the
request's time beyond the margin, and the key lookup with the kind stays within 100 ms at this volume, before and
after. The figures are the before and after of
`docs/platform/hub-call-inventory/M-PR2235.md`, taken from CI.
"""

from __future__ import annotations

import statistics
from typing import Any

import psycopg
import pytest

from agent_hub import features
from agent_hub.device import keys
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.launcher import timing as launcher_timing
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

RESOLVE_BEFORE = (
    "SELECT d.state, d.sig_pub, p.disabled_at IS NOT NULL,"
    " d.kind = 'org' AND NOT EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = d.owner_org"
    " AND m.principal_id = d.id AND m.removed_seq IS NULL)"
    " FROM hub.device d JOIN hub.principal p ON p.id = d.id WHERE d.id = %s"
)
"""The key lookup before this change, without `d.kind` (develop 639f4b39)."""

MARGIN_SHARE = 0.10
MARGIN_SECONDS = 0.002
"""The margin of the comparison of the device state with the switch on and off: the median of the warm requests with
it on stays within 10 % and 2 ms of the median with it off - the noise of two runs of the same statements on one
runner, not a time the section may take."""


def _run(fleet: Fleet, desk: Desk, monkeypatch: pytest.MonkeyPatch) -> tuple[list[float], dict[str, int], bool]:
    """The seconds of `1 + TRIES` requests of the device state, the statements they ran per statement shape, and
    whether the answer named `guest_links`."""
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
    named = response.json().get("guest_links") is True
    return hub_time.seconds, {shape: count for shape, count in ran.items() if count}, named


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_guest_link_section_adds_no_statement_and_the_key_lookup_stays_within_the_bound(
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
    # the measured device is a platform device, so the section yields `guest_links` (its sessions and VMs stay)
    owner.execute(
        "UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", (desk.scene.device.id,)
    )
    quiet(migrated_db, *dict.fromkeys((*SEEDED, *TABLES, *CHECKPOINT_TABLES)))
    # one request before both runs: what a first read of the device's state writes once (its read log row) falls into
    # neither run, so the two runs compare the same requests
    assert fleet.client(desk.scene.device).get(ROUTE).status_code == 200
    on_seconds, ran_on, named_on = _run(fleet, desk, monkeypatch)
    enabled = features.Switches.enabled

    def without_the_link(switches: features.Switches, name: str) -> bool:
        return name != features.GUEST_HUB_LINK and enabled(switches, name)

    monkeypatch.setattr(features.Switches, "enabled", without_the_link)
    off_seconds, ran_off, named_off = _run(fleet, desk, monkeypatch)
    monkeypatch.setattr(features.Switches, "enabled", enabled)
    for name, seconds, ran in (("on", on_seconds, ran_on), ("off", off_seconds, ran_off)):
        print(
            f"device state of a platform device, guest_hub_link {name}: warm median"
            f" {statistics.median(seconds[1:]) * 1000:.1f} ms, slowest {max(seconds) * 1000:.1f} ms,"
            f" cold {seconds[0] * 1000:.1f} ms, every request ms {[round(value * 1000, 1) for value in seconds]},"
            f" {sum(ran.values())} statements in {1 + TRIES} requests"
        )
    pool = desk.hub.pool

    def connect() -> psycopg.Connection[Any]:
        return psycopg.connect(pool.conninfo, **(pool.kwargs or {}))

    lookups = {
        f"{text} {kind}": launcher_timing.statement_figures(connect, statement, (device,))
        for text, statement in (("before", RESOLVE_BEFORE), ("now", keys.RESOLVE))
        for kind, device in (("platform", desk.scene.device.id), ("org", desk.scene.other_device.id))
    }
    for line in launcher_timing.statement_lines(lookups):
        print("ms key lookup", line)
    assert (named_on, named_off) == (True, False)  # the section really yields the field, and only while on
    assert ran_on == ran_off  # the section runs no statement of its own
    # the whole request stays the open violation V1: only the run with the switch on against the one with it off
    median_on, median_off = statistics.median(on_seconds[1:]), statistics.median(off_seconds[1:])
    assert median_on <= median_off * (1 + MARGIN_SHARE) + MARGIN_SECONDS, (median_on, median_off)
    slow = {name: found for name, found in launcher_timing.over(lookups).items() if found}
    assert not slow, slow
