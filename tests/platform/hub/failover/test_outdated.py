"""U-HUB-failover (KONZEPT E-88, ADR-1299 section 3): a new prompt to a device whose runner is below the minimum runner
version is not delivered there - the device counts as offline for it - and the failover sweep continues the resting
session as a successor on a device that meets the minimum, from the newest checkpoint; without such a device the
successor waits `device_outdated` until the rescheduling places it. A running turn is never ended."""

from __future__ import annotations

from uuid import UUID

from agent_hub.device import runner_version
from agent_hub.failover import outdated
from agent_hub.scheduler import reschedule
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.failover.test_sweep import context, mains, routed, state, sweep, two, working
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.tasks.support import Desk, hints

__all__ = ["two"]


def _old(desk: Desk, device: Actor, version: int | None = None) -> None:
    desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", version, device.id)


def _prompted(desk: Desk, task: str) -> str:
    """A follow-up prompt of the writer; its event ID."""
    desk.hub.clock.advance(1)
    response = desk.prompt(desk.scene.writer, task)
    assert response.status_code == 200, response.text
    newest = desk.rows(
        "SELECT id FROM hub.event WHERE task_id = %s AND kind = 'prompt' ORDER BY scope_seq DESC LIMIT 1", task
    )
    return str(newest[0][0])


def test_a_prompt_to_a_resting_session_on_an_old_device_continues_on_a_compliant_one(
    two: Desk, fleet: Fleet, published: MemoryPublisher
) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    two.transition(lost, "idle")
    _old(two, device)
    published.clear()
    event = _prompted(two, task)
    # not delivered there: no hint, and the device state withholds it
    assert hints(published, device, kind="prompt") == []
    assert state(fleet, device)["pending_prompts"] == []
    assert sweep(two) == 1
    found = mains(two, task)
    successor = found[1][0]
    assert found == [
        (lost, "stopped", "device_failed", device.id, None),
        (successor, "requested", None, other.id, lost),
    ]
    assert [prompt.event_id for prompt in routed(two, task)[successor].pending] == [event]
    assert [entry["event_id"] for entry in state(fleet, other)["pending_prompts"]] == [event]
    # nothing more to do
    assert sweep(two) == 0


def test_without_a_compliant_device_the_successor_waits_device_outdated(two: Desk) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    two.transition(lost, "idle")
    _old(two, device)
    _old(two, other)
    _prompted(two, task)
    assert sweep(two) == 1
    found = mains(two, task)
    successor = found[1][0]
    assert found[1] == (successor, "requested", None, None, lost)
    assert (two.task(task)["state"], two.task(task)["state_reason"]) == ("scheduling", "device_outdated")
    # a device that meets the minimum again: the rescheduling places it there
    _old(two, other, runner_version.MINIMUM)
    assert reschedule.reschedule(context(two), [UUID(two.wg)]) == 1
    assert mains(two, task)[1][3] == other.id


def test_a_running_turn_on_an_old_device_is_never_ended(two: Desk, fleet: Fleet) -> None:
    """The prompt waits (withheld) while the turn runs; once the session rests, the sweep continues it elsewhere."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    _old(two, device)
    _prompted(two, task)
    assert state(fleet, device)["pending_prompts"] == []
    assert sweep(two) == 0
    assert mains(two, task)[0][1] == "working"
    two.transition(lost, "idle")
    assert sweep(two) == 1
    assert mains(two, task)[1][3] == other.id


def test_two_prompts_before_one_turn_leave_the_second_pending_and_it_moves(two: Desk) -> None:
    """Review 1 at 74fee18: each delivery step takes one older prompt (`prompts.delivered_count`), so two prompts sent
    before one turn leave the second pending although no prompt came after that turn; the sweep finds it."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    two.transition(lost, "idle")
    _prompted(two, task)
    second = _prompted(two, task)
    two.hub.clock.advance(1)
    two.transition(lost, "working")  # one turn: it delivers the first of the two
    two.transition(lost, "idle")
    assert [prompt.event_id for prompt in routed(two, task)[lost].pending] == [second]
    _old(two, device)
    with two.hub.pool.connection() as connection:
        assert outdated.due(connection, {device.id}) == [UUID(task)]
    assert sweep(two) == 1
    found = mains(two, task)
    assert found[1][3:] == (other.id, lost)
    assert [prompt.event_id for prompt in routed(two, task)[found[1][0]].pending] == [second]


def test_prompts_carried_into_a_resting_session_move_with_it(two: Desk) -> None:
    """A prompt the previous main session did not deliver is carried into the next one (`prompts.carry_over`): the
    next one rests on the old device without having delivered it, and the sweep finds it."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    carried = _prompted(two, task)
    # the device ends the session after its turn with the prompt still pending: the next main session takes it
    two.offline(other)
    two.hub.clock.advance(1)
    two.transition(lost, "stopped")
    nxt = mains(two, task)[1]
    assert nxt[3] == device.id
    two.online(other)
    two.walk(nxt[0], "vm_assigning", "prompt_delivering", "idle")
    assert [prompt.event_id for prompt in routed(two, task)[nxt[0]].pending] == [carried]
    _old(two, device)
    with two.hub.pool.connection() as connection:
        assert outdated.due(connection, {device.id}) == [UUID(task)]
    assert sweep(two) == 1
    successor = mains(two, task)[2]
    assert successor[3:] == (other.id, nxt[0])
    assert [prompt.event_id for prompt in routed(two, task)[successor[0]].pending] == [carried]


def test_a_resting_session_without_a_new_prompt_stays(two: Desk) -> None:
    task, lost = working(two)
    two.transition(lost, "idle")
    _old(two, two.scene.device)
    with two.hub.pool.connection() as connection:
        assert outdated.devices(connection, two.hub.clock(), context(two).config.device_online_seconds)
    assert sweep(two) == 0
    assert mains(two, task) == [(lost, "idle", None, two.scene.device.id, None)]
