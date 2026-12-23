"""U-HUB-capacity (ADR-1191 section 4, `agent_hub.capacity.starts` "No wait for the disk", V23 of
docs/platform/hub-call-inventory/): how a work start commits, through the route and `starts.dispatch`.

A grant commits without waiting for the flush of the write-ahead log, and so does its write log row; a move, which asks
the release of a session of another device, waits for it, and so does its write log row; the close of a run ticket that
ends a live attempt waits for it, a close that ends none does not. Each test reads the setting `synchronous_commit` and
the request's mark (`agent_hub.audit.recorder.Recording.flush_later`) at the end of `starts.dispatch`, inside the
request's transaction, and the mark the write log hands to the read log (`ReadLog.admit`)."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.audit import recorder
from agent_hub.capacity import starts
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_run_placement import ROOMY, operation, placed, run
from tests.platform.hub.capacity.test_work_start import PATH, request
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    return Moves(desk, fleet)


class Committed:
    """Per dispatched request: the setting `synchronous_commit` and the request's mark at the end of `dispatch`, and
    the mark the write log handed to the read log."""

    def __init__(self, scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
        self.settings: list[tuple[str, bool | None]] = []
        self.admitted: list[bool] = []
        dispatch = starts.dispatch
        log = scene.desk.hub.app.state.hub.read_log
        admit = log.admit

        def stated(db: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            answer = dispatch(db, *args, **kwargs)
            row = db.execute("SELECT pg_catalog.current_setting('synchronous_commit')").fetchone()
            found = recorder.RECORDER.get()
            self.settings.append((str(row[0]), None if found is None else found.flush_later))
            return answer

        def admitted(row: Any, query: str = "", *, flush_later: bool = False) -> None:
            if row.detail.get("route") == PATH:
                self.admitted.append(flush_later)
            admit(row, query, flush_later=flush_later)

        monkeypatch.setattr(starts, "dispatch", stated)
        monkeypatch.setattr(log, "admit", admitted)


def test_a_grant_commits_without_waiting_for_the_disk(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    committed = Committed(scene, monkeypatch)
    assert scene.fleet.client(scene.short).post(PATH, json=request(session)).json() == {"state": "grant"}
    assert committed.settings == [("off", True)]
    assert committed.admitted == [True]


def test_a_move_waits_for_the_disk(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """The judgement asks the release of the session to a device with room (`_move`): the transaction, and the write
    log row of the request, wait for the flush before the answer `moving` leaves."""
    third = scene.device()
    _, session = scene.task(state="working", away=(third,))
    scene.desk.online(scene.short, ROOM, load=(70, 50))
    scene.desk.online(scene.room, {**ROOM, "memory_free_mib": 6000}, load=(1, 2))
    scene.desk.online(third, ROOM, load=(20, 30))
    committed = Committed(scene, monkeypatch)
    assert scene.fleet.client(scene.short).post(PATH, json=request(session)).json() == {"state": "moving"}
    assert scene.mark(session).target == third.id
    assert committed.settings == [("on", False)]
    assert committed.admitted == [False]


def test_the_close_of_a_run_ticket_waits_for_the_disk_only_when_it_ends_a_live_attempt(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A close that ends a live attempt is on the disk before its answer (a lost end would revive an attempt its target
    already stopped); a close of a ticket without a live attempt commits without the wait, as a poll does."""
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    placed(scene, scene.short, scene.room)
    _, session = scene.task(state="working")
    op = operation(scene, session)
    client = scene.fleet.client(scene.short)
    committed = Committed(scene, monkeypatch)
    assert client.post(PATH, json=run(session, op)).json()["state"] == "placed"
    assert client.post(PATH, json=run(session, op, action="close")).json() == {"state": "closed"}
    assert client.post(PATH, json=run(session, op, action="close")).json() == {"state": "closed"}
    assert committed.settings == [("off", True), ("on", False), ("off", True)]
    assert scene.desk.rows("SELECT state FROM hub.run_placement WHERE session_id = %s", session) == [("cancelled",)]
