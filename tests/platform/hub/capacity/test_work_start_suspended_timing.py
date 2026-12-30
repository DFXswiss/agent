"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 2 and 6): the early poll of `POST /v1/device/work-start` for a
suspended session whose `test.run` waits for a placed work VM (ML-18, `agent_hub.workplace.store.unjudged`).

Such a session is outside `starts.LIVE`, so the poll reads `starts.TEST_RUNNING` before it answers `waiting`; no other
timing test runs that statement on this path. The estate is the one of `test_work_start_timing.py` (`_seeded`, with
`OPERATIONS` ended `test.run` operations of the caller's sessions), every device announced `work.placed` and is full, so
no ticket is placed. Every measured call is the first early poll of a suspended session of its own.

Asserted: each of the `TRIES` calls at the hub (`HubTime`) and every statement the hub recorded for them stay below
`BOUND`, and `TEST_RUNNING` ran once per call.
"""

from __future__ import annotations

import pytest

from agent_hub.capacity import starts
from agent_hub.device.runner_version import KEPT_DISK_VERSION
from agent_hub.features import WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.http import timing
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_work_start import waits
from tests.platform.hub.capacity.test_work_start_timing import _TEST_RUNS, BOUND, PATH, TRIES, _seeded, body
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

_FULL = (
    f"UPDATE hub.device SET kind = 'platform', owner_org = NULL, vm_class = 'M6', runner_version = {KEPT_DISK_VERSION},"
    " features = array_append(array_remove(features, 'work.placed'), 'work.placed'),"
    " capacity = capacity || jsonb_build_object('workvm_disk_room_mib', 8192, 'workvm_disk_pool_mib', 0,"
    " 'workvm_disk_max_mib', 192512)"
)
"""Every device takes part in placements and has 8 GiB of disk now: a start waits, and no device takes it."""


@pytest.fixture
def switches() -> Switches | None:
    """Every feature on but the one-core rule of every work VM: `work_vm_anywhere` on."""
    return feature_switches.without(WORK_VM_ONE_CORE_ALL)


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_early_poll_of_a_suspended_session_answers_within_the_maximum_at_production_volume(
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(org_device_scene(world))
    hub = desk.hub
    sessions = _seeded(desk, migrated_db)[:TRIES]
    with seeding(hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool
        connection.execute(_FULL)
        connection.execute(_TEST_RUNS, {"now": hub.clock(), "sessions": sessions})
    quiet(migrated_db, "hub.device", "hub.operation")
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    caller = fleet.client(desk.scene.device)

    def poll(index: int, reason: str | None = None) -> None:
        """`waiting`, naming `reason` in `held_back` where the hub judged the ticket (ML-16) and none before its retry
        time."""
        response = caller.post(PATH, json=body(sessions[index], 100 + index))
        assert (response.status_code, *waits(response.json())) == (200, "waiting", reason), response.text

    for index in range(TRIES):
        poll(index, starts.DISK)  # the new ticket, judged in full; its retry time lies ahead, the clock stands still
    with seeding(hub.pool) as connection:
        connection.execute("UPDATE hub.session SET state = 'suspended' WHERE id = ANY(%s::uuid[])", (sessions,))
    before = len(hub_time.seconds)
    figures = timing.Timings()
    with monkeypatch.context() as recording:
        recording.setattr(timing, "TIMINGS", figures)
        for index in range(TRIES):
            poll(index)
    calls = hub_time.seconds[before:]
    statements = [kept for kept in figures.snapshot().statements if kept.owner.startswith("POST ")]
    slowest = max(statements, key=lambda kept: kept.largest)
    running = [kept for kept in statements if "FROM hub.operation" in kept.shape.text]
    print(
        f"WORK-START early poll of a suspended session: {max(calls) * 1000:.1f} ms at the hub, every call ms"
        f" {[round(value * 1000, 1) for value in calls]}; slowest statement {slowest.largest * 1000:.1f} ms"
        f" ({slowest.shape.text!r}); TEST_RUNNING {[round(kept.largest * 1000, 1) for kept in running]} ms"
    )
    assert len(calls) == TRIES
    assert sum(kept.count for kept in running) == TRIES, statements
    assert max(calls) < BOUND, calls
    assert slowest.largest < BOUND, slowest
