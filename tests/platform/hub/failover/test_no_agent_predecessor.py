"""U-HUB-failover (ADR-087 with the predecessor rule of `agent_hub.sessions.derive.ran_no_agent_sql`): a main session
still starting on a device that fails is ended `device_failed` by the sweep before it ever worked - it ran no agent. Its
successor on another device does not resume from it: for a new task its entry in `GET /v1/device/state` names no
`resume_from` (before, the runner took the emergency path `context_missing` for a session that never had a
conversation). The failover entry stays: the instruction the lost start may have accepted is handed over as before."""

from __future__ import annotations

import pytest

from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.failover.test_sweep import fail, mains, state, sweep
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk


@pytest.fixture
def pair(world: World) -> Desk:
    """Two devices of the scene's organization, both online with room (as `test_sweep.two`)."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    return desk


def test_the_successor_of_a_start_lost_with_its_device_resumes_nothing(pair: Desk, fleet: Fleet) -> None:
    device, other = pair.scene.device, pair.scene.other_device
    pair.offline(other)
    task, lost = pair.started()
    pair.walk(lost, "vm_assigning", device=device)
    pair.online(other)
    fail(pair, device)
    assert sweep(pair) == 1
    found = mains(pair, task)
    assert [row[1:3] for row in found] == [("stopped", "device_failed"), ("requested", None)]
    successor = found[1][0]
    desired = state(fleet, other)
    entry = next(item for item in desired["sessions"] if item["session_id"] == successor)
    assert "resume_from" not in entry
    # the failover notice is unchanged for a device failure: the runner hands over what the lost start accepted
    assert [item["from_session"] for item in desired["failovers"] if item["session_id"] == successor] == [lost]


def test_the_successor_of_a_session_that_worked_resumes_it(pair: Desk, fleet: Fleet) -> None:
    """A session that worked before its device failed holds a conversation: its successor resumes from it."""
    device, other = pair.scene.device, pair.scene.other_device
    pair.offline(other)
    task, lost = pair.started()
    pair.walk(lost, "vm_assigning", "prompt_delivering", "working", device=device)
    pair.online(other)
    fail(pair, device)
    assert sweep(pair) == 1
    successor = mains(pair, task)[1][0]
    entry = next(item for item in state(fleet, other)["sessions"] if item["session_id"] == successor)
    assert entry["resume_from"] == lost
