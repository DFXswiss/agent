"""The one-core rule of every work VM at the hub's admission of work starts (ADR-2054, `agent_hub.capacity.starts`,
`agent_hub.sessions.work_cap.start_cap`), on a real PostgreSQL through `POST /v1/device/work-start`.

The owner's decision of 2026-12-22, in the owner's words: "das ist ein problem, es sollen nur 1 core arbeits vm erlaubt
sein". While the switch `work_vm_one_core_all` is on, a ticket of the kind `work` above one core - whatever scope the
device starts it for: a task or session VM, a subagent's VM, the platform browser or the test VM of `test.run` - ends at
once with `impossible` and the reason `cap`, before any row of the task or session is taken, and the caller's own open
ticket of that size ends with it. One core and the kind `ci` are judged as before, and with the switch off (or only
`work_vm_one_core`, which the runner applies) a larger start is judged as before too.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.features import WORK_VM_ONE_CORE, WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.sessions import work_cap
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH, request
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk

LARGER = (2, 4, 8, 12)
"""The sizes above one core the class sold offers (`contracts/vm/packages.json`)."""


@pytest.fixture
def switches() -> Switches | None:
    """The test hub's own switches: every feature on, `work_vm_one_core_all` included (the suite's conftest leaves it
    off for the other modules of this directory)."""
    return None


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    desk.execute("UPDATE hub.device SET vm_class = 'M6'")
    return Moves(desk, fleet)


def sized(session: str, cpus: int, ticket: int = 1, action: str = "poll", kind: str = "work") -> dict[str, Any]:
    return {**request(session, ticket, action), "cpus": cpus, "kind": kind}


def tickets(scene: Moves, session: str) -> list[tuple[Any, ...]]:
    return scene.desk.rows(
        "SELECT cpus, kind, target IS NOT NULL, closed_at IS NOT NULL FROM hub.work_start WHERE session_id=%s"
        " ORDER BY seq",
        session,
    )


@pytest.mark.parametrize("cpus", LARGER)
def test_a_larger_work_start_is_refused_with_the_rule(scene: Moves, cpus: int) -> None:
    """Every size above one core ends at once, the rule named; nothing waits, nothing is granted, no ticket is kept."""
    _, session = scene.task(state="working")
    client = scene.fleet.client(scene.short)
    answer = client.post(PATH, json=sized(session, cpus)).json()
    assert answer == work_cap.start_refused(cpus, 1)
    assert answer["reason"] == "cap"
    assert "owner decision of 2026-12-22, KONZEPT E-97, ADR-2054" in answer["message"]
    assert tickets(scene, session) == []
    # asked again, the same answer: the session decides, never a silent repetition into a grant
    scene.desk.hub.clock.advance(4)
    assert client.post(PATH, json=sized(session, cpus, action="refuse")).json() == answer
    assert tickets(scene, session) == []


def test_one_core_is_admitted_as_before(scene: Moves) -> None:
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1)).json() == {"state": "grant"}
    assert tickets(scene, session) == [(1, "work", True, False)]
    assert client.post(PATH, json=sized(session, 1, action="close")).json() == {"state": "closed"}


def test_an_open_larger_ticket_from_before_the_switch_ends_with_the_refusal(scene: Moves) -> None:
    """A ticket of four cores granted before the switch came: its next poll is refused and the ticket is closed, so it
    holds the device's one grant no longer."""
    _, session = scene.task(state="working")
    now = scene.desk.hub.clock()
    scene.desk.execute(
        "INSERT INTO hub.work_start(session_id,ticket,caller,kind,cpus,memory_mib,disk_mib,created_at,expires_at,"
        "retry_at,target,granted_at) VALUES(%s,%s,%s,'work',4,8192,61440,%s,%s,%s,%s,%s)",
        session,
        sized(session, 4)["ticket"],
        scene.short.id,
        now,
        now + timedelta(seconds=30),
        now,
        scene.short.id,
        now,
    )
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 4)).json() == work_cap.start_refused(4, 1)
    assert tickets(scene, session) == [(4, "work", False, True)]


def test_a_close_of_a_larger_ticket_is_still_a_close(scene: Moves) -> None:
    _, session = scene.task(state="working")
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 8, action="close")).json() == {"state": "closed"}


def test_the_session_check_comes_first(scene: Moves) -> None:
    """A device that may not start work for the session gets `403` whatever the size: the rule answers no stranger."""
    _, session = scene.task(state="working")
    assert scene.fleet.client(scene.room).post(PATH, json=sized(session, 4)).status_code == 403


def test_a_ci_check_keeps_its_size(scene: Moves) -> None:
    """The VM of one CI check (kind `ci`) is no work VM: four cores are judged as before on the caller's device."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    answer = client.post(PATH, json=sized(session, 4, kind="ci")).json()
    assert answer == {"state": "grant"}
    assert tickets(scene, session) == [(4, "ci", True, False)]


@pytest.mark.parametrize("cpus", LARGER)
def test_a_larger_placed_test_run_is_refused_with_the_rule(scene: Moves, cpus: int) -> None:
    """#1776 (ADR-1776): the test VM of `test.run` starts with the kind `run`, placed by the hub; it is a work VM too,
    so a start above one core ends at once with the same answer, before any placement is judged, and nothing is kept."""
    from tests.platform.hub.capacity.test_run_placement import operation, run  # noqa: PLC0415

    _, session = scene.task(state="working")
    answer = scene.fleet.client(scene.short).post(PATH, json=run(session, operation(scene, session), cpus=cpus)).json()
    assert answer == work_cap.start_refused(cpus, 1)
    assert tickets(scene, session) == []
    assert (
        scene.desk.rows(
            "SELECT 1 FROM hub.run_placement p JOIN hub.work_start w ON w.seq = p.work_start WHERE w.session_id = %s",
            session,
        )
        == []
    )


@pytest.mark.parametrize(
    "switches",
    [
        feature_switches.without(WORK_VM_ONE_CORE_ALL, WORK_VM_ONE_CORE),
        feature_switches.without(WORK_VM_ONE_CORE_ALL),
    ],
    ids=["both-off", "only-work-vm-one-core"],
)
@pytest.mark.parametrize("cpus", LARGER)
def test_without_the_switch_a_larger_start_is_judged_as_before(scene: Moves, cpus: int) -> None:
    """The rollback: with the switch off the hub admits the sizes of the class table as before (with only
    `work_vm_one_core` on the runner holds the ordinary scopes to one core itself and leaves `test.run` its sizes)."""
    _, session = scene.task(state="working")
    answer = client_answer(scene, session, cpus)
    assert answer["state"] in ("grant", "waiting", "moving"), answer  # the placement of before decides
    assert answer.get("reason") != "cap"
    assert tickets(scene, session)[0][:2] == (cpus, "work")


def client_answer(scene: Moves, session: str, cpus: int) -> dict[str, Any]:
    response = scene.fleet.client(scene.short).post(PATH, json=sized(session, cpus))
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer
