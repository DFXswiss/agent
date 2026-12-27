"""A work start whose own device can start no new work VM now (ML-18, `agent_hub.capacity.starts.Request.unready`,
contracts/changes/ML-18-UNREADY-DEVICE.md): its work image is missing, the volume of its slot homes is away or its
network boundary does not hold.

The scene of `test_work_start_placed.py`: the session's device `A` and a second device `B`, both with room. While the
polls of a ticket name `unready`, the judgement leaves `A` out as it leaves a device out that refused the ticket; where
no other device could ever take the start, or none may (the switch off, a caller without `work.placed`), the answer is
`closed` at once and the runner refuses with its own reason.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.capacity import disk, starts
from agent_hub.workplace import store as work
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.capacity.test_work_start_disk import child, sized
from tests.platform.hub.capacity.test_work_start_placed import (
    FULL,
    GIB,
    ROOMY,
    busy,
    placements,
    poll,
    report,
    scene,
    switches,
    ticket_of,
)

__all__ = ["scene", "switches"]

CLOSED = {"state": "closed"}


def lacking(scene: Moves, session: str, reason: str = "image", ticket: int = 1) -> Any:
    """`A`'s poll of the session's ticket that names why `A` can start no work VM now."""
    body = {**sized(session, ticket, 1), "unready": reason}
    answer = scene.fleet.client(scene.short).post(PATH, json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


def later(scene: Moves) -> None:
    """The ticket's retry time passed; both devices reported again, `A` with room, `B` full."""
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    scene.desk.online(scene.short, ROOMY)
    scene.desk.online(scene.room, FULL)


def without_the_feature(scene: Moves, device: Any) -> None:
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, 'work.placed') WHERE id = %s", device.id
    )


@pytest.mark.parametrize("reason", ["image", "volume", "boundary"])
def test_the_start_goes_to_another_device_though_the_callers_own_is_first_in_the_order(
    scene: Moves, reason: str
) -> None:
    """`B` carries the work, so the order alone names `A` (`test_work_start_placed.py`, the reversed scene): with
    `unready` the start goes to `B`."""
    _, session = scene.task(state="working")
    busy(scene, scene.room, 3)
    answer = lacking(scene, session, reason)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)
    assert placements(scene, session) == [(scene.room.id, "placed", None)]


def test_a_start_the_other_device_refused_waits_for_it_and_never_goes_to_the_caller(scene: Moves) -> None:
    """`B` is held back after its refusal and `A` has room but cannot start: the ticket waits `refused`."""
    _, session = scene.task(state="working")
    placement = lacking(scene, session)["placement_id"]
    assert report(scene, scene.room, placement, "refused", "no_room").json() == {"state": "refused"}
    scene.desk.hub.clock.advance(int(starts.RETRY.total_seconds()) + 1)
    scene.desk.online(scene.short, ROOMY)
    scene.desk.online(scene.room, ROOMY)
    assert lacking(scene, session) == {"state": "waiting"}
    assert ticket_of(scene, session)[3] == starts.REFUSED
    assert [row[:2] for row in placements(scene, session)] == [(scene.room.id, "refused")]


def test_the_caller_is_judged_again_once_its_poll_names_nothing(scene: Moves) -> None:
    """`B` is full for now: the start waits for it while `A` names `unready`; the first poll without it goes to `A`."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.room, FULL)
    assert lacking(scene, session, "boundary") == {"state": "waiting"}
    assert ticket_of(scene, session)[3] == starts.DISK
    later(scene)
    assert lacking(scene, session, "boundary") == {"state": "waiting"}
    later(scene)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.short.id)


def test_without_another_eligible_device_the_start_is_closed_at_once(scene: Moves) -> None:
    """`B` takes no part: a wait could end only at `A`, whose runner knows why it cannot start and says so."""
    _, session = scene.task(state="working")
    without_the_feature(scene, scene.room)
    assert lacking(scene, session) == CLOSED
    assert ticket_of(scene, session)[2:4] == (True, work.INELIGIBLE)
    assert lacking(scene, session) == CLOSED  # the closed ticket stays closed
    assert placements(scene, session) == []


def test_a_disk_no_other_device_can_ever_hold_closes_the_start(scene: Moves) -> None:
    """`B` can never hold the VM's disk: `closed`, never `impossible`, which would speak for `A` as well."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.room, {**FULL, disk.MAX: 10 * GIB})  # below the clone of one core
    assert lacking(scene, session) == CLOSED
    assert ticket_of(scene, session)[2:4] == (True, starts.DISK)
    assert placements(scene, session) == []


@pytest.mark.parametrize("switches", [True], indirect=True)
def test_with_the_switch_off_it_only_closes(scene: Moves) -> None:
    """`work_vm_anywhere` off: no ticket opens, and a grant `A` already holds goes back instead of being renewed."""
    task, session = scene.task(state="working")
    assert lacking(scene, session) == CLOSED
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]
    sub = child(scene, task, session)
    assert poll(scene, sub, 2) == {"state": "grant"}
    assert lacking(scene, sub, ticket=2) == CLOSED
    assert ticket_of(scene, sub)[2] is True
    assert placements(scene, sub) == []


def test_a_caller_that_did_not_announce_the_feature_is_only_closed(scene: Moves) -> None:
    _, session = scene.task(state="working")
    without_the_feature(scene, scene.short)
    assert lacking(scene, session) == CLOSED
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]


def test_only_a_work_start_names_it_and_only_with_a_known_reason(scene: Moves) -> None:
    _, session = scene.task(state="working")
    client = scene.fleet.client(scene.short)
    for body in ({"kind": "ci", "unready": "image"}, {"kind": "work", "unready": "slots"}):
        assert client.post(PATH, json={**sized(session, 1, 1), **body}).status_code == 400, body
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]
