"""U-HUB-scheduler (KONZEPT E-89, ADR-1299): the minimum runner version on the paths that hand a device new work, from
the version a runner names on its live channel to the platform overview.

The owner's rule of 2026-12-15: „wenn eine Maschine nicht die erwartete Mindestversion lokal am Laufen hat, dann darf
der Hub dieser Maschine keine Aufträge geben.“ `test_runner_version.py` covers the comparison, the scheduler's point 1a,
the chosen device, waiting work, the rescheduling, children and the central executors. This module adds what a runner
reports on the header path (a lower, an equal and a greater version, none and a malformed one), the exact answer of
`GET /v1/platform/fleet` for each, a reconnect with the release's runner that makes a device eligible again, the target
of a work VM start's move (`agent_hub.capacity.starts`): a device below the minimum takes none of them, a compliant
device takes the work, and the device's own running work goes on (ADR-1299 section 4). The next attempt of a refused
child is in `tests/platform/hub/operations/test_child_retry_runner_version.py`."""

from __future__ import annotations

from uuid import UUID

import pytest

from agent_hub.device import runner_version
from agent_hub.features import WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.scheduler import load, reschedule
from agent_hub.stream import presence
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH, request
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.fleet_beat import built
from tests.platform.hub.orgs.support import World
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.tasks.support import Desk

MINIMUM = runner_version.MINIMUM
LOWER, EQUAL, GREATER = str(MINIMUM - 1), str(MINIMUM), str(MINIMUM + 1)


@pytest.fixture
def switches() -> Switches | None:
    """The work VM starts of this module ask for two cores (`test_work_start.request`): every feature on but the
    one-core rule of every work VM, which would refuse them at once (ADR-2054, `capacity/test_work_start_cap.py`)."""
    return feature_switches.without(WORK_VM_ONE_CORE_ALL)


def _connect(desk: Desk, device: str, header: str | None) -> None:
    """A connection of the device's runner that names `header` in `Agent-Runner-Version`, judged as the live channel
    judges it (`agent_hub.stream.routes`: `runner_version.parse` of the header, then `presence.connect`). The runner
    announces the features it announced before (`Agent-Features` of every connection): only its version changes."""
    reported = runner_version.Reported(runner_version.parse(header))
    with desk.hub.pool.connection() as connection, connection.transaction():
        found = connection.execute("SELECT features FROM hub.device WHERE id = %s", (device,)).fetchone()
        presence.connect(
            connection,
            UUID(device),
            "a",
            desk.hub.clock(),
            desk.hub.config.device_online_seconds,
            features=list(found[0] or []) if found else [],
            runner=reported,
        )


def _below(desk: Desk) -> dict[str, bool]:
    """`Candidate.below_minimum` of every candidate of the scene's workgroup."""
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), desk.hub.config.device_online_seconds)
    return {item.device_id: item.below_minimum for item in found}


REPORTS = [
    ("lower", LOWER, {"state": "below_minimum_version", "running": MINIMUM - 1, "expected": MINIMUM}),
    ("equal", EQUAL, {"state": "ok", "running": MINIMUM, "expected": MINIMUM}),
    ("greater", GREATER, {"state": "ok", "running": MINIMUM + 1, "expected": MINIMUM}),
    ("missing", None, {"state": "below_minimum_version", "running": None, "expected": MINIMUM}),
    ("malformed", f"v{MINIMUM}", {"state": "below_minimum_version", "running": None, "expected": MINIMUM}),
    ("leading zero", f"0{MINIMUM}", {"state": "below_minimum_version", "running": None, "expected": MINIMUM}),
    # a commit of a release is no version: commits do not order (ADR-1299, "Alternatives")
    (
        "sha",
        "6be68415942999c6b4415fa54a6682924afdd1ee",
        {"state": "below_minimum_version", "running": None, "expected": MINIMUM},
    ),
]


@pytest.mark.parametrize(("name", "header", "shown"), REPORTS, ids=[row[0] for row in REPORTS])
def test_what_a_runner_names_decides_its_candidacy_and_the_overview(
    world: World, fleet: Fleet, name: str, header: str | None, shown: dict[str, object]
) -> None:
    """Versions compare as whole numbers; a missing or malformed version (also a commit hash) fails closed as unknown,
    below every minimum. The platform overview answers exactly the hub's judgement, also for an online device."""
    desk = Desk(org_device_scene(world))
    grant_operator(desk, fleet, desk.scene.writer)
    device = desk.scene.other_device.id
    desk.online(desk.scene.other_device)
    _connect(desk, device, header)
    assert _below(desk)[device] is (shown["state"] == runner_version.BELOW_MINIMUM_VERSION), name
    built()  # the next build of the fleet's beat
    answer = desk.scene.writer.browser.get("/v1/platform/fleet")
    assert answer.status_code == 200, answer.text
    row = next(item for item in answer.json()["devices"] if item["device_id"] == device)
    assert row["online"] is True
    assert row["runner_version"] == shown


def test_a_device_that_reconnects_with_the_minimum_is_eligible_again(world: World) -> None:
    """Below the minimum the next session goes to the compliant device, with both below it waits `device_outdated`
    without a device, and once the old runner reconnects with the release's version the rescheduling places it there;
    a downgrade makes the device ineligible again."""
    desk = Desk(org_device_scene(world))
    old, new = desk.scene.device, desk.scene.other_device
    for device in (old, new):
        desk.online(device)
    _connect(desk, old.id, LOWER)
    _task, first = desk.started()
    assert desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", first) == [(new.id,)]
    _connect(desk, new.id, None)
    task, waiting = desk.started()
    assert desk.task(task)["state_reason"] == "device_outdated"
    assert desk.rows("SELECT device_id FROM hub.session WHERE id = %s", waiting) == [(None,)]
    assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 0
    _connect(desk, old.id, EQUAL)  # the reconnect with the runner of the release
    assert _below(desk) == {old.id: False, new.id: True}
    assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 1
    assert desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", waiting) == [(old.id,)]
    _connect(desk, old.id, LOWER)  # a downgrade: the column holds the runner that runs now
    assert _below(desk)[old.id] is True


@pytest.fixture
def moves(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    return Moves(desk, fleet)


def test_a_work_vm_start_never_moves_to_a_device_below_the_minimum(moves: Moves) -> None:
    """The least loaded target of a work VM start's move is below the minimum: the start stays on its session's own
    device (its running work, ADR-1299 section 4) and no release is asked; once that runner reconnects with the
    release's version the same start moves there."""
    _task, session = moves.task(state="working")
    moves.desk.online(moves.short, ROOM, load=(55, 30))
    moves.desk.online(moves.room, ROOM, load=(5, 10))
    _connect(moves.desk, moves.room.id, LOWER)
    client = moves.fleet.client(moves.short)
    assert client.post(PATH, json=request(session)).json() == {"state": "grant"}
    assert moves.mark(session).target is None
    assert client.post(PATH, json=request(session, action="close")).json() == {"state": "closed"}
    moves.desk.hub.clock.advance(4)
    _connect(moves.desk, moves.room.id, EQUAL)
    assert client.post(PATH, json=request(session, 2)).json() == {"state": "moving"}
    assert moves.mark(session).target == moves.room.id
