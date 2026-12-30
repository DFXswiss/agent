"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 2 and 6): the polls of a work start whose own device can start
no work VM now (`agent_hub.capacity.starts.Request.unready`, ML-18, contracts/changes/ML-18-UNREADY-DEVICE.md), each
single call at a volume like production's; every call answers within the maximum.

The estate is the one of `test_work_start_placed_timing.py`: `_seeded` of `test_work_start_timing.py`, every device a
certified platform device that announced `work.placed`, and `PLACEMENTS` ended placements. Here the caller has the disk
as well, so only the field keeps the start away from it. The switch `work_vm_anywhere` is on; a caller without
`work.placed` takes the same path as every caller while the switch is off (`starts._close_unready`).

Measured, at least `TRIES` calls each, at the hub (`HubTime`), every figure asserted below `BOUND`:

- `admission, placed elsewhere`: a new ticket judged in full over the 300 devices and placed on another one than the
  caller;
- `admission, closed`: the same where no other device takes part: judged over the workgroup's candidates, the ticket
  ends `closed`;
- the paths of `LOCK_FREE`, which take no placement lock, each alone and again (`HELD`) while another connection holds
  the audit lock and the placement lock (`agent_hub.scheduler.occupancy.lock`): the poll of a placed ticket, of a closed
  one whose VM runs and of a closed one without a VM, and with a caller for which nothing is placed the `closed` of a
  new ticket, the `closed` that ends an unstarted placement, and the answer of a closed ticket whose VM runs.

No request judges an admission: the hub's worker does after the answer and the next poll tells it
(`agent_hub.capacity.later`); its figure is the slower one of the two requests (`told.Told`).
The write log's window stays open for the whole run, as there.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from agent_hub.features import WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.scheduler import occupancy
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_work_start_placed_timing import (
    _ANNOUNCED,
    _HISTORY,
    _ONLY_OTHER,
    HELD,
    PLACEMENTS,
    REPORT,
    body,
)
from tests.platform.hub.capacity.test_work_start_timing import BOUND, PATH, TRIES, _report, _seeded
from tests.platform.hub.capacity.told import Told
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

PLACED_ELSEWHERE = "admission, placed elsewhere"
CLOSED_AT_ONCE = "admission, closed"
LOCK_FREE = (
    "poll of a placed ticket",
    "poll of a closed ticket, its VM runs",
    "poll of a closed ticket, no VM",
    "nothing placed for the caller: new ticket closed",
    "nothing placed for the caller: placement ended",
    "nothing placed for the caller: its VM runs",
)
"""The paths that take no placement lock, measured with and without both locks held."""
_CALLER_ROOMY = (
    "UPDATE hub.device SET capacity = capacity || jsonb_build_object('workvm_disk_room_mib', 1048576)"
    " WHERE id = %(caller)s"
)
"""The caller holds the disk of a work VM like every other device."""
_NOT_CALLER = "UPDATE hub.device SET features = array_remove(features, 'work.placed') WHERE id = %(caller)s"
"""Nothing is placed for the caller any more."""
_ONLY_CALLER = "UPDATE hub.device SET features = array_remove(features, 'work.placed') WHERE id <> %(caller)s"
"""No other device takes part in placements."""


@pytest.fixture
def switches() -> Switches | None:
    """Every feature on but the one-core rule of every work VM: `work_vm_anywhere` on."""
    return feature_switches.without(WORK_VM_ONE_CORE_ALL)


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.usefixtures("work_starts_left")
def test_the_polls_of_an_unready_device_answer_within_the_maximum_at_production_volume(  # noqa: PLR0915 - one path per block
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    mains = _seeded(desk, migrated_db)
    values = {"now": hub.clock(), "caller": scene.device.id, "other": scene.other_device.id}

    def devices(*statements: str) -> None:
        """The test's own unmeasured step, off the hub's timed pool."""
        with seeding(hub.pool) as connection:
            for statement in statements:
                connection.execute(statement, values)

    devices(_ANNOUNCED, _CALLER_ROOMY)
    with seeding(hub.pool) as connection:
        connection.execute(_HISTORY, {**values, "count": PLACEMENTS})
        connection.execute("ANALYZE hub.work_placement, hub.device")
    quiet(migrated_db, "hub.work_placement", "hub.device")
    central_images.seed(migrated_db)  # ML-05: the run with the switch on counts the live image builds too
    monkeypatch.setattr(hub.app.state.hub.read_log, "window", 24 * 3600.0)
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    source, target = Told(fleet.client(scene.device), hub_time), fleet.client(scene.other_device)
    figures: dict[str, list[float]] = {}
    client: dict[str, list[float]] = {}
    answers: dict[str, list[str]] = {}

    def measured(name: str, session: str, ticket: int, expected: str) -> dict[str, Any]:
        """One measured poll that names `unready`: its status 200, its state and its figure at the hub."""
        before = len(hub_time.seconds)
        started = time.perf_counter()
        response = source.post(PATH, json={**body(session, ticket), "unready": "image"})
        client.setdefault(name, []).append(time.perf_counter() - started)
        assert response.status_code == 200, (name, response.text)
        answer: dict[str, Any] = response.json()
        assert answer["state"] == expected, (name, answer)
        assert len(hub_time.seconds) == before + 1, "a measured call leaves exactly one figure"
        figures.setdefault(name, []).append(hub_time.seconds[-1])
        answers.setdefault(name, []).append(str(answer.get("placement_state") or answer["state"]))
        return answer

    @contextmanager
    def locks(suffix: str) -> Iterator[None]:
        """With `HELD`, another writer holds the audit and the placement lock."""
        if suffix != HELD:
            yield
            return
        with hub.pool.connection() as holder, holder.transaction():
            occupancy.lock(holder)
            yield

    # each placement holds the one grant of its target, so every start goes to another device of the 300
    for index in range(2 * TRIES):
        placed = measured(PLACED_ELSEWHERE, mains[index], 100 + index, "placed")
        assert placed["device_id"] != scene.device.id
    first, second = mains[2 * TRIES], mains[2 * TRIES + 1]
    devices(_NOT_CALLER)
    for turn, suffix in enumerate(("", HELD)):
        with locks(suffix):
            for index in range(turn * TRIES, (turn + 1) * TRIES):
                measured("nothing placed for the caller: placement ended" + suffix, mains[index], 100 + index, "closed")
                measured("nothing placed for the caller: new ticket closed" + suffix, first, 1000 + index, "closed")
    assert desk.rows("SELECT count(*) FROM hub.work_placement WHERE state <> 'ended'") == [(2 * TRIES,)]
    assert desk.rows("SELECT count(*) FROM hub.work_placement WHERE state = 'cancelled'") == [(2 * TRIES,)]
    opened = "SELECT count(*) FROM hub.work_start WHERE session_id = %s AND caller = %s"
    assert desk.rows(opened, first, scene.device.id) == [(0,)]

    def polls(name: str, session: str, ticket: int, expected: str) -> None:
        """`TRIES` polls of one ticket, alone and under the held locks."""
        for suffix in ("", HELD):
            with locks(suffix):
                for _ in range(TRIES):
                    measured(name + suffix, session, ticket, expected)

    devices(_ANNOUNCED, _ONLY_OTHER)  # the one other device whose requests the harness can sign
    placed = source.post(PATH, json={**body(second, 1), "unready": "image"}).json()
    assert (placed["state"], placed["device_id"]) == ("placed", scene.other_device.id), placed
    polls("poll of a placed ticket", second, 1, "placed")
    for event in ("accepted", "started"):
        report = {"placement_id": placed["placement_id"], "event": event, "reason": None}
        assert target.post(REPORT, json=report).status_code == 200
    polls("poll of a closed ticket, its VM runs", second, 1, "placed")
    devices(_NOT_CALLER)
    polls("nothing placed for the caller: its VM runs", second, 1, "placed")
    devices(_ANNOUNCED, _ONLY_CALLER)
    for index in range(TRIES):
        measured(CLOSED_AT_ONCE, first, 2000 + index, "closed")
    polls("poll of a closed ticket, no VM", first, 2000, "closed")

    _report(figures, client, answers)
    counts = {name: len(found) for name, found in figures.items()}
    lock_free = {name + suffix: TRIES for name in LOCK_FREE for suffix in ("", HELD)}
    assert counts == {PLACED_ELSEWHERE: 2 * TRIES, CLOSED_AT_ONCE: TRIES, **lock_free}
    running = [name for name in answers if "its VM runs" in name]
    assert all(set(answers[name]) == {"running"} for name in running), answers
    assert all(max(found) < BOUND for found in figures.values()), figures
    central_images.check()  # switch on: one `IMAGE_BUILDS` per occupancy count; off: none
