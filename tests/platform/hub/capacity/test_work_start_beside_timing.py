"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 1, 2 and 6; V23 of docs/platform/hub-call-inventory/): the
path of `POST /v1/device/work-start` that waits `busy` beside an open grant (ML-15, `agent_hub.capacity.starts._beside`)
while `MOVES` moves book the caller, measured each single call at the volume of `test_work_start_timing.py`.

The estate is that test's (`_seeded`: 300 devices online with a fresh load score, 100,000 tasks, 520,000 sessions, a
million closed tickets, the waiting ones, the recent grants, the VM history), with the switch `central_images` off and
on (`central_images`, ML-05). The caller reports its measured disk and its free RAM (`_SEVERAL`), so it may hold several
grants, and takes part in no move; the first idle main session holds an open grant on it. `MOVES` stopped sessions of
other tasks hold an open release mark whose target is the caller (`_BOOKED_CALLER`), each booking `MOVE_NEED_MIB`: all
of them together leave the caller's reported RAM no room for a further start, so each of `TRIES` new tickets of
another idle main session is judged in full and waits with the reason `busy` - its disk fits, the RAM does not.

Measured at the hub (`HubTime`, from the request handed to the application to the last byte of its answer), each call
on its own against `BOUND`, no average. The hub's worker judges the start after the answer to its first poll and the
next one tells it (`agent_hub.capacity.later`): a call is these two requests, its figure the slower one.
Asserted besides: the bookings of the caller are read with `room.booked_many`, whose statements do not grow with
the moves (one for the moves, one batch of their tasks' needs, one for the open grants, one for the unstarted
children), and never task by task (`room.need_mib` at most once per judgement, the plan of a move
reading the judged task's own need): before #2651 the path read `room.booked_mib`, one round of `need_mib` statements
per booking move.
"""

from __future__ import annotations

import statistics
from typing import Any

import pytest

from agent_hub.capacity import room
from tests.platform.hub.capacity.test_work_start_timing import _SEVERAL, BOUND, PATH, TRIES, _seeded, body
from tests.platform.hub.capacity.told import Told
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

MOVES = 400
"""Open release marks whose target is the caller: far more than one device ever receives at once."""
MOVE_NEED_MIB = 12288
"""The need each mark books (`release_need_mib`): `MOVES` of them, 4,915,200 MiB, exceed the caller's 4,000,000 MiB free
(`_SEVERAL`)."""
_BOOKED_CALLER = """
UPDATE hub.session s SET release_target = %(caller)s, release_requested_at = %(now)s, release_closed_at = NULL,
  release_need_mib = %(need)s, release_cut = false
FROM (SELECT x.id FROM hub.session x
  WHERE x.state = 'stopped' AND x.device_id <> %(caller)s
    AND NOT EXISTS (SELECT 1 FROM hub.session m WHERE m.task_id = x.task_id AND m.device_id = %(caller)s)
  ORDER BY x.id LIMIT %(count)s) b
WHERE s.id = b.id
"""
"""`MOVES` open release marks to the caller, of tasks without a session there (a mark on a measured task would book its
own need)."""
_TICKET = "SELECT target, reason FROM hub.work_start WHERE session_id = %s AND ticket = %s AND closed_at IS NULL"
"""The open ticket of one try alone: the estate holds older open tickets of the same sessions (`_seeded`)."""


def _counted(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """The calls of `room.booked_many` and of `room.need_mib` from now on."""
    found = {"booked_many": 0, "need_mib": 0}
    booked_many, need_mib = room.booked_many, room.need_mib

    def many(*args: Any, **options: Any) -> dict[str, int]:
        found["booked_many"] += 1
        return booked_many(*args, **options)

    def one(*args: Any, **options: Any) -> int:
        found["need_mib"] += 1
        return need_mib(*args, **options)

    monkeypatch.setattr(room, "booked_many", many)
    monkeypatch.setattr(room, "need_mib", one)
    return found


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.usefixtures("work_starts_left")
def test_a_start_beside_an_open_grant_waits_busy_within_the_maximum_however_many_moves_book_the_device(
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, central_images: Switched
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    mains = _seeded(desk, migrated_db)
    central_images.seed(migrated_db)
    values = {"now": hub.clock(), "caller": scene.device.id, "need": MOVE_NEED_MIB, "count": MOVES}
    with seeding(hub.pool) as connection:  # the test's own unmeasured step, off the hub's timed pool
        connection.execute(_SEVERAL, values)
        marked = connection.execute(_BOOKED_CALLER, values).rowcount
    assert marked == MOVES, marked
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    caller = Told(fleet.client(scene.device), hub_time)

    def post(session: str, ticket: int, action: str = "poll") -> str:
        response = caller.post(PATH, json=body(session, ticket, action))
        assert response.status_code == 200, response.text
        return str(response.json()["state"])

    assert post(mains[0], 1) == "grant"  # the first grant: its runner's physical check decides, as before
    counted = _counted(monkeypatch)
    seconds: list[float] = []
    for index in range(TRIES):
        session, ticket = mains[1 + index], 100 + index
        before = len(hub_time.seconds)
        assert post(session, ticket) == "waiting"
        assert len(hub_time.seconds) == before + 1, "a measured call leaves exactly one figure"
        seconds.append(hub_time.seconds[-1])
        assert desk.rows(_TICKET, session, f"{ticket:016x}") == [(None, "busy")], index  # the disk fits, the RAM not
        post(session, ticket, "close")  # unmeasured: the next try is judged as the only waiting start
    print(
        f"WORK-START beside an open grant, {MOVES} moves to the caller, waiting busy: slowest"
        f" {max(seconds) * 1000:.1f} ms, median {statistics.median(seconds) * 1000:.1f} ms at the hub; every call ms"
        f" {[round(value * 1000, 1) for value in seconds]}"
    )
    assert counted["booked_many"] >= TRIES, counted  # the caller's bookings, once per try
    # never one booking move at a time (that was at least `MOVES` per try): at most the plan of a move reads the need of
    # the judged task itself, once per judgement (`room.plan`)
    assert counted["need_mib"] <= TRIES, counted
    assert all(value < BOUND for value in seconds), seconds
    central_images.check()
