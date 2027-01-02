"""The source of placed work VMs lists every placement it holds (ML-18, `agent_hub.workplace.store.held`, the body
`{held}` of `POST /v1/device/work-placements/cancel`): a running placement two lists in a row do not name ends, so a
source that lost its record leaves no VM behind. One missing list, a source that is offline and a runner that sends no
list end nothing.

The scene of `test_work_start_placed.py`: the work VMs are placed and started through the real routes.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID

import pytest

from agent_hub.scheduler import occupancy
from agent_hub.workplace import routes, store
from agent_hub.workplace.store import FORGOTTEN_AFTER, SOURCE_FORGOT
from tests.platform.hub.capacity.test_moves import Moves, _examined
from tests.platform.hub.capacity.test_placements_stopped import act
from tests.platform.hub.capacity.test_work_start_placed import (
    CANCEL,
    STATE,
    placements,
    poll,
    report,
    scene,
    switched_off,
    switches,
)
from tests.platform.hub.capacity.test_work_start_placed_switched_off import _placed, _running
from tests.platform.hub.capacity.test_work_start_placed_timing import _first_rows, _waiting
from tests.platform.hub.orgs.support import Actor

__all__ = ["scene", "switches"]

INTERVAL_S = 60
"""The source's interval (`agent_runner.workvm.tasks.INTERVAL`)."""
ANSWERED_S = 20
"""Ends a test whose request waits for a lock the test holds: no bound of the request's time."""


def listing(scene: Moves, *named: str, device: Actor | None = None) -> dict[str, Any]:
    """The answer to the source's list."""
    response = scene.fleet.client(device or scene.short).post(CANCEL, json={"held": list(named)})
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    assert list(answer) == ["ended", "standing"]
    return answer


def held(scene: Moves, *named: str, device: Actor | None = None) -> list[str]:
    """The placements the source's list ended."""
    ended: list[str] = listing(scene, *named, device=device)["ended"]
    return ended


def standing(scene: Moves, *named: str, device: Actor | None = None) -> dict[str, tuple[str, str | None]]:
    """How the named placements stand by the answer to the list: state and reason."""
    found = listing(scene, *named, device=device)["standing"]
    return {item["placement_id"]: (item["placement_state"], item["reason"]) for item in found}


def later(scene: Moves, seconds: float = INTERVAL_S) -> None:
    scene.desk.hub.clock.advance(seconds)


def marked(scene: Moves, session: str) -> bool:
    found = scene.desk.rows("SELECT missing_since IS NOT NULL FROM hub.work_placement WHERE session_id = %s", session)
    return bool(found[0][0])


def kept_marks(scene: Moves, placement: str) -> list[bool]:
    """The old values of `missing_since` in the history, in order: whether each was a time (rule E-66)."""
    kept = (
        "SELECT old_values ->> 'missing_since' IS NOT NULL FROM hub.row_history WHERE table_name = 'work_placement'"
        " AND row_key ->> 'id' = %s AND old_values ? 'missing_since' ORDER BY changed_at, id"
    )
    return [bool(row[0]) for row in scene.desk.rows(kept, placement)]


def test_only_a_report_that_changes_the_placement_hints_its_source(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The target reports every running VM `alive` every 30 s: the lease is renewed and the source hears nothing. The
    boot and the end of the VM are hinted to the source, and so is `alive` of a placement that ended."""
    hinted: list[tuple[UUID, str]] = []
    monkeypatch.setattr(routes, "hint", lambda device, kind: hinted.append((device, kind)))
    source = (UUID(scene.short.id), "reconcile")
    session, placement = _placed(scene)
    assert report(scene, scene.room, placement, "accepted").json() == {"state": "accepted"}
    hinted.clear()
    assert report(scene, scene.room, placement, "started").json() == {"state": "running"}
    assert hinted == [source]
    hinted.clear()
    lease = "SELECT expires_at FROM hub.work_placement WHERE session_id = %s"
    before = scene.desk.rows(lease, session)[0][0]
    later(scene, 30)
    assert report(scene, scene.room, placement, "alive").json() == {"state": "running"}
    assert scene.desk.rows(lease, session)[0][0] > before
    assert hinted == []
    assert report(scene, scene.room, placement, "ended").json() == {"state": "ended"}
    assert hinted == [source]
    hinted.clear()
    assert report(scene, scene.room, placement, "alive").json() == {"state": "ended"}
    assert hinted == [source]


def test_a_running_placement_its_source_forgot_ends_with_the_second_list(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The source crashed before it recorded the VM: its session goes on, its target reports the VM alive, and without
    the list both would last until the session ends. The target learns the end as every other one: the hint, its orders
    and the answer to its next report. The placement the source names stays."""
    hinted: list[tuple[UUID, str]] = []
    monkeypatch.setattr(routes, "hint", lambda device, kind: hinted.append((device, kind)))
    forgotten_session, forgotten = _running(scene)
    kept_session, kept = _running(scene)
    hinted.clear()
    assert held(scene, kept) == []
    assert placements(scene, forgotten_session) == [(scene.room.id, "running", None)]
    assert (marked(scene, forgotten_session), marked(scene, kept_session)) == (True, False)
    later(scene)
    assert report(scene, scene.room, forgotten, "alive").json() == {"state": "running"}  # the lease alone keeps it
    hinted.clear()
    assert held(scene, kept) == [forgotten]
    assert hinted == [(UUID(scene.room.id), "reconcile")]
    assert placements(scene, forgotten_session) == [(scene.room.id, "cancelled", SOURCE_FORGOT)]
    assert placements(scene, kept_session) == [(scene.room.id, "running", None)]
    listed = scene.fleet.client(scene.room).get(STATE).json()["work_placements"]
    assert [item["placement_id"] for item in listed] == [kept]
    assert report(scene, scene.room, forgotten, "alive").json() == {"state": "cancelled"}
    answer = poll(scene, forgotten_session)
    assert (answer["placement_state"], answer["reason"]) == ("cancelled", SOURCE_FORGOT)
    later(scene)
    assert held(scene, kept) == []  # ended once
    history = (
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'work_placement' AND row_key ->> 'id' = %s"
        " AND old_values ->> 'state' = 'running'"
    )
    assert scene.desk.rows(history, forgotten) == [(1,)]  # the end alone
    assert kept_marks(scene, forgotten) == [False]  # the mark, which stays on the ended row


def test_a_source_without_any_record_names_none(scene: Moves) -> None:
    """A device that lost its whole store sends an empty list."""
    session, placement = _running(scene)
    assert held(scene) == []
    later(scene)
    assert held(scene) == [placement]
    assert placements(scene, session) == [(scene.room.id, "cancelled", SOURCE_FORGOT)]


def test_a_placement_named_again_begins_anew(scene: Moves) -> None:
    session, placement = _running(scene)
    assert held(scene) == []
    later(scene)
    assert held(scene, placement) == []
    assert not marked(scene, session)
    assert kept_marks(scene, placement) == [False, True]  # the cleared time is kept
    later(scene)
    assert held(scene) == []  # the first of a new row
    assert placements(scene, session) == [(scene.room.id, "running", None)]


def test_the_same_list_repeated_counts_once(scene: Moves) -> None:
    """A repetition of one report, also shortly before `FORGOTTEN_AFTER`, is no second one."""
    session, placement = _running(scene)
    assert held(scene) == []
    assert held(scene) == []
    later(scene, FORGOTTEN_AFTER.total_seconds() - 1)
    assert held(scene) == []
    assert placements(scene, session) == [(scene.room.id, "running", None)]
    later(scene, 1)
    assert held(scene) == [placement]


def test_a_source_that_sends_no_list_loses_nothing(scene: Moves) -> None:
    """An older runner, and one that went offline after a list without the placement: the target's reports alone keep
    the VM, however long no further list comes."""
    session, placement = _running(scene)
    assert held(scene) == []
    scene.desk.offline(scene.short)
    for _ in range(10):
        later(scene)
        assert report(scene, scene.room, placement, "alive").json() == {"state": "running"}
    assert placements(scene, session) == [(scene.room.id, "running", None)]


def test_a_list_ends_only_the_callers_own_running_placements(scene: Moves) -> None:
    """The target's own list names no placement of the source: nothing happens to it, and naming another device's
    placement does not keep that one. A placement that has not started is left to its ticket's time."""
    running_session, running = _running(scene)
    placed_session, _placement = _placed(scene)
    for _ in range(3):
        assert held(scene, device=scene.room) == []
        later(scene, 50)
    assert not marked(scene, running_session)
    assert held(scene) == []
    later(scene)
    assert held(scene, running, device=scene.room) == []
    assert held(scene) == [running]
    assert [row[1] for row in placements(scene, placed_session)] == ["placed"]


def test_a_placement_whose_ticket_is_held_waits_for_the_next_list(scene: Moves) -> None:
    """Another request holds the ticket's row: the list neither waits for it nor ends the placement behind it."""
    session, placement = _running(scene)
    assert held(scene) == []
    later(scene)
    with scene.desk.hub.pool.connection() as other, other.transaction():
        other.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (session,))
        assert held(scene) == []
    assert placements(scene, session) == [(scene.room.id, "running", None)]
    assert held(scene) == [placement]


def test_a_list_waits_for_no_lock_of_the_placements_or_the_audit(scene: Moves) -> None:
    """Every list - one that changes nothing, one that marks a placement, clears its mark or ends it - is answered
    while another transaction holds the global audit lock and the placement lock (`occupancy.lock`), also as the first
    call of its write log key: that row is stored to wait for its place (`readwait.WORK_PLACEMENT_ROUTES`). Each answer
    is read before the locks are given back, so a list that waited for either would not answer (`ANSWERED_S`)."""
    hub = scene.desk.hub
    session, placement = _running(scene)

    def listed(*named: str) -> list[str]:
        _first_rows(hub.app.state.hub.read_log)
        with ThreadPoolExecutor(max_workers=1) as asks, hub.pool.connection() as holder, holder.transaction():
            occupancy.lock(holder)
            stored = _waiting(hub)
            ended = asks.submit(held, scene, *named).result(timeout=ANSWERED_S)
            assert _waiting(hub) == stored + 1
        return ended

    assert (listed(placement), marked(scene, session)) == ([], False)  # changes nothing
    assert (listed(), marked(scene, session)) == ([], True)
    assert (listed(placement), marked(scene, session)) == ([], False)
    assert (listed(), marked(scene, session)) == ([], True)
    later(scene)
    assert listed() == [placement]
    assert placements(scene, session) == [(scene.room.id, "cancelled", SOURCE_FORGOT)]


def test_a_list_reads_only_the_live_placements_and_their_tickets(scene: Moves) -> None:
    """`store.HELD_SQL` reads `hub.work_placement` by a partial index of the live placements and `hub.work_start` by
    its primary key: of an estate's history of ended placements it examines no row (`_examined`)."""
    for _ in range(2):
        _running(scene)
    assert held(scene) == []
    later(scene)
    assert len(held(scene)) == 2
    _session, named = _running(scene)
    _running(scene)
    now = scene.now()
    values = {"held": [named], "source": scene.short.id, "due": now - FORGOTTEN_AFTER, "step": store.HELD_STEP}
    indexes, examined = _examined(scene, store.HELD_SQL, values, "work_placement")
    assert indexes
    assert indexes <= {"work_placement_live", "work_placement_target"}
    assert examined == 2  # the two live ones, not the two ended ones
    tickets, _rows = _examined(scene, store.HELD_SQL, values, "work_start")
    assert tickets == {"work_start_pkey"}


def test_the_list_answers_how_each_placement_stands_as_its_poll_does(scene: Moves) -> None:
    """A running, a stopped and an ended VM in one answer, each with the word of the poll of its closed ticket, and
    none of them for another source."""
    sessions = [_running(scene) for _ in range(3)]
    (_, runs), (_, stops), (_, ends) = sessions
    act(scene, "stop", stops)
    assert report(scene, scene.room, ends, "ended").json() == {"state": "ended"}
    found = standing(scene, runs, stops, ends)
    assert [found[placement][0] for placement in (runs, stops, ends)] == ["running", "stopped", "ended"]
    for session, placement in sessions:
        polled = poll(scene, session)
        assert (polled["placement_id"], polled["placement_state"], polled["reason"]) == (placement, *found[placement])
    assert standing(scene, runs, stops, ends, device=scene.room) == {}
    assert standing(scene) == {}


def test_the_list_leaves_out_what_a_poll_has_to_judge(scene: Moves) -> None:
    """A VM that did not start yet, one that resumes, one whose target fell silent past its lease and one whose session
    is over: the source polls these, and the poll judges them as before."""
    _session, starts = _placed(scene)
    _session, resumes = _running(scene)
    act(scene, "stop", resumes)
    act(scene, "resume", resumes)
    over, ended = _running(scene)
    session, silent = _running(scene)
    assert set(standing(scene, starts, resumes, ended, silent)) == {ended, silent}
    scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", over)
    assert set(standing(scene, starts, resumes, ended, silent)) == {silent}
    later(scene, store.ATTEMPT_LEASE.total_seconds() + 1)
    assert standing(scene, silent) == {}
    assert placements(scene, session) == [(scene.room.id, "running", None)]  # the list judges no lease
    assert poll(scene, session)["placement_state"] == "lost"
    assert standing(scene, silent) == {silent: ("lost", store.REASON_LOST)}


def test_the_list_is_served_while_the_switch_is_off(scene: Moves) -> None:
    """As the other body: a placement made while the switch was on is settled after it went off."""
    _session, placement = _running(scene)
    with switched_off(scene):
        assert held(scene) == []
        later(scene)
        assert held(scene) == [placement]


@pytest.mark.parametrize("change", ["too-many", "no-uuid", "both-forms", "neither-form"])
def test_a_list_in_another_form_ends_nothing(scene: Moves, change: str) -> None:
    session, placement = _running(scene)
    assert held(scene) == []
    later(scene)
    bodies: dict[str, Any] = {
        "too-many": {"held": [placement] * (routes.HELD_MAX + 1)},
        "no-uuid": {"held": ["placement"]},
        "both-forms": {"held": [], "placement_id": placement, "reason": "released"},
        "neither-form": {},
    }
    refused = scene.fleet.client(scene.short).post(CANCEL, json=bodies[change], extensions={"contract": False})
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert placements(scene, session) == [(scene.room.id, "running", None)]
