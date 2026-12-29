"""The one-core rule of every work VM at the hub's admission of work starts (ADR-2054, `agent_hub.capacity.starts`,
`agent_hub.sessions.work_cap.start_cap`), on a real PostgreSQL through `POST /v1/device/work-start`.

The owner's decision of 2026-12-22, in the owner's words: "das ist ein problem, es sollen nur 1 core arbeits vm erlaubt
sein". While the switch `work_vm_one_core_all` is on, a ticket of the kind `work` above one core - a task or session VM,
a subagent's VM or the platform browser - ends at once with `impossible` and the reason `cap`, before any row of the
task or session is taken, and the caller's own open ticket of that size ends with it. One core and the kind `ci` are
judged as before, and with the switch off (or only `work_vm_one_core`, which the runner applies) a larger start is
judged as before too. The test VM of `test.run` is no work VM of the rule (a wrong reading of the owner's words,
corrected on 2026-12-24): the kind `run` is never capped, and a larger ticket of the kind `work` is judged as before
while the session has a running `test.run` of the asking device - when its source names it the test VM (`scope` `run`,
contracts/changes/ML-18-PLACED-VM-SCOPE.md) or names no scope, as an older runner or one that holds the device state of
another hub version; a start named an ordinary scope is refused.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.capacity import later, starts
from agent_hub.device.runner_version import KEPT_DISK_VERSION
from agent_hub.features import WORK_VM_ONE_CORE, WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.sessions import work_cap
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_run_placement import operation, run
from tests.platform.hub.capacity.test_work_start import PATH, request, waits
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


def test_an_open_larger_ticket_that_is_judged_right_now_ends_after_that(scene: Moves) -> None:
    """Another transaction holds the ticket's row: the poll never waits for it. The hub's worker goes on with the
    ticket after the answer, and the next poll gets the refusal."""
    _, session = scene.task(state="working")
    now = scene.desk.hub.clock()
    ticket = sized(session, 4)["ticket"]
    scene.desk.execute(
        "INSERT INTO hub.work_start(session_id,ticket,caller,kind,cpus,memory_mib,disk_mib,created_at,expires_at,"
        "retry_at) VALUES(%s,%s,%s,'work',4,8192,61440,%s,%s,%s)",
        session,
        ticket,
        scene.short.id,
        now,
        now + timedelta(seconds=30),
        now,
    )
    client = scene.fleet.client(scene.short)
    with (
        ThreadPoolExecutor(max_workers=1) as asks,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (session,))
        answer = asks.submit(client.post, PATH, json=sized(session, 4)).result(timeout=3).json()
        assert answer == {"state": "waiting", later.POLL_AFTER: later.FIRST_POLL_MS}
        body = starts.Request(**sized(session, 4))
        entry = later.Entry(scene.desk.hub.app.state.hub, UUID(scene.short.id), body, time.monotonic() + 60)
        assert later._judged(entry) == "row"  # the worker waits for no row either
    later.wait()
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
def test_a_larger_placed_test_run_is_judged_by_the_class_table(scene: Moves, cpus: int) -> None:
    """The test VM of a placed `test.run` (kind `run`, ADR-1776) is not capped: every size is judged for a placement
    as with the switch off."""
    _, session = scene.task(state="working")
    answer = scene.fleet.client(scene.short).post(PATH, json=run(session, operation(scene, session), cpus=cpus)).json()
    assert answer["state"] in ("placed", "unplaced"), answer
    assert answer.get("reason") != work_cap.CAP
    assert tickets(scene, session)[0][:2] == (cpus, "run")


@pytest.mark.parametrize("state", ["accepted", "executing"])
@pytest.mark.parametrize("cpus", LARGER)
def test_the_local_start_of_a_larger_test_vm_is_judged_as_before(scene: Moves, cpus: int, state: str) -> None:
    """A test VM on the session's own device starts with the kind `work`: while the session has a running `test.run` of
    that device the ticket is judged, never refused by the rule."""
    _, session = scene.task(state="working")
    operation(scene, session, state=state)
    answer = client_answer(scene, session, cpus)
    assert answer["state"] in ("grant", "waiting", "moving"), answer
    assert answer.get("reason") != work_cap.CAP
    assert tickets(scene, session)[0][:2] == (cpus, "work")


def kept(scene: Moves) -> None:
    """The asking device runs a runner of `KEPT_DISK_VERSION`, which names the scope of its work starts."""
    scene.desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", KEPT_DISK_VERSION, scene.short.id)


@pytest.mark.parametrize("scope", ["task", "session", "browser"])
@pytest.mark.parametrize("cpus", LARGER)
def test_an_ordinary_larger_start_during_a_test_run_is_refused(scene: Moves, cpus: int, scope: str) -> None:
    """The defect of #4329: a running `test.run` exempted every start of the session. A runner of `KEPT_DISK_VERSION`
    names what the VM is for, so an ordinary scope is refused with the rule, also while the session's `test.run` runs
    (`starts._exempt`)."""
    _, session = scene.task(state="working")
    kept(scene)
    operation(scene, session)
    body = {**sized(session, cpus), "scope": scope}
    assert scene.fleet.client(scene.short).post(PATH, json=body).json() == work_cap.start_refused(cpus, 1)
    assert tickets(scene, session) == []


@pytest.mark.parametrize("cpus", LARGER)
def test_a_start_without_a_scope_during_a_test_run_is_judged_as_an_older_runners(scene: Moves, cpus: int) -> None:
    """A runner of `KEPT_DISK_VERSION` that holds the device state of another hub version names no scope (a rollback
    or a new upgrade of the hub): its test VM is judged by the running `test.run` alone, as an older runner's, and not
    lost; without the `test.run` the same start is refused with the rule."""
    _, session = scene.task(state="working")
    kept(scene)
    assert client_answer(scene, session, cpus) == work_cap.start_refused(cpus, 1)
    operation(scene, session)
    answer = scene.fleet.client(scene.short).post(PATH, json=sized(session, cpus, ticket=2)).json()
    assert answer["state"] in ("grant", "waiting", "moving"), answer
    assert answer.get("reason") != work_cap.CAP


@pytest.mark.parametrize("cpus", LARGER)
def test_a_named_test_vm_during_its_test_run_is_judged_as_before(scene: Moves, cpus: int) -> None:
    """The test VM its source names (`scope` `run`) keeps its size while the session's `test.run` runs."""
    _, session = scene.task(state="working")
    kept(scene)
    operation(scene, session)
    answer = scene.fleet.client(scene.short).post(PATH, json={**sized(session, cpus), "scope": "run"}).json()
    assert answer["state"] in ("grant", "waiting", "moving", "placed", "unplaced"), answer
    assert answer.get("reason") != work_cap.CAP


def test_a_named_test_vm_without_a_test_run_is_refused(scene: Moves) -> None:
    """The source's word alone lifts nothing: without a running `test.run` the named test VM is refused as well."""
    _, session = scene.task(state="working")
    kept(scene)
    answer = scene.fleet.client(scene.short).post(PATH, json={**sized(session, 4), "scope": "run"}).json()
    assert answer == work_cap.start_refused(4, 1)


def test_a_larger_test_vm_gets_its_grant_and_one_not_free_now_waits(scene: Moves) -> None:
    """Four cores are granted where the device has them; a second start waits for the device's one open grant and is
    not refused."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    operation(scene, session)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 4)).json() == {"state": "grant"}
    assert waits(client.post(PATH, json=sized(session, 4, ticket=2)).json()) == ("waiting", "busy")
    assert tickets(scene, session) == [(4, "work", True, False), (4, "work", False, False)]


@pytest.mark.parametrize(
    "other",
    [
        {"state": "succeeded"},
        {"state": "failed"},
        {"kind": "workvm.request"},
        {"device": "room"},
        {"session": "another"},
    ],
    ids=["ended", "failed", "another-type", "another-device", "another-session"],
)
def test_only_a_running_test_run_of_the_session_and_device_lifts_the_rule(scene: Moves, other: dict[str, str]) -> None:
    """The exemption needs the hub's own record: an ended run, another operation, one of another device or of another
    session leaves the ticket a work VM's, refused with the rule."""
    _, session = scene.task(state="working")
    owner = scene.task(state="working")[1] if "session" in other else session
    operation(
        scene,
        owner,
        device=scene.room if "device" in other else None,
        kind=other.get("kind", "test.run"),
        state=other.get("state", "executing"),
    )
    assert client_answer(scene, session, 4) == work_cap.start_refused(4, 1)
    assert tickets(scene, session) == []


def test_the_running_test_run_is_read_by_the_index_of_running_operations(scene: Moves) -> None:
    """ADR-1191: the one added statement reads the partial index `operation_task_running`, never the whole table."""
    task, session = scene.task(state="working")
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        rows = connection.execute("EXPLAIN " + starts.TEST_RUNNING, (task, session, scene.short.id)).fetchall()
    plan = "\n".join(str(row[0]) for row in rows)
    assert "operation_task_running" in plan, plan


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
