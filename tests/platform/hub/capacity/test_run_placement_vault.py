"""The vault items of a placed test run at the hub (ADR-1776 section 5, amendment of 2026-12-28): the run's ticket names
them, the hub places the run on own devices of the organization only and answers the target of its running attempt for
exactly these items, under the same release as the session's device (`agent_hub.runplace.store.opens_item`,
`agent_hub.vault.store.session`). Every other device, attempt, item and tool is refused as before.

The scene is the one of `test_run_placement`, with own devices of the organization in place of platform devices: the
session's device `scene.short`, whose disk is full, and `scene.room`, which takes the runs. The owner of the task is the
only writer of the workgroup, as a release into the VMs of a task needs it (ADR-904 decision 3).
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.runplace import store
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import FULL, REPORT, ROOMY, operation, placed, run
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.vault.test_vault import _record, _stored, _vm

Json = dict[str, Any]
FORBIDDEN = (403, {"error": "forbidden"})
UNCHECKED: Json = {"extensions": {"contract": False}}
"""A request the contract refuses is sent all the same: the hub refuses it itself."""


def own(scene: Moves, *devices: Actor) -> None:
    """The devices are own devices of the scene's organization that take placed runs."""
    placed(scene, *devices)
    scene.desk.execute(
        "UPDATE hub.device SET kind = 'org', owner_org = %s WHERE id = ANY(%s::uuid[])",
        scene.desk.org,
        [device.id for device in devices],
    )


def only_writer(scene: Moves) -> None:
    """The admin who created the workgroup gives up its write access: the task's owner alone writes."""
    scene.desk.execute(
        "UPDATE hub.wg_access SET revoked_seq = 1 WHERE wg_id = %s AND user_id <> %s AND access = 'write'",
        scene.desk.wg,
        scene.desk.scene.writer.id,
    )


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOMY)
    desk.online(desk.scene.other_device, ROOMY)
    moves = Moves(desk, fleet)
    own(moves, moves.short, moves.room)
    only_writer(moves)
    return moves


def item_of(scene: Moves, task: str | None, kind: str = "login") -> tuple[str, Json]:
    """An item of the workgroup, released into the VMs of `task` for an hour (None: not released), and its record."""
    writer = scene.desk.scene.writer
    record = _record(writer, "wg", scene.desk.wg, kind=kind)
    item = _stored(writer, record)
    if task is not None:
        assert _vm(writer, item, task, minutes=60).status_code == 200
    return item, record


def working(scene: Moves, *away: Actor) -> tuple[str, str]:
    """A task and its working session on `scene.short`, whose disk is full: its runs go to another device."""
    task, session = scene.task(state="working", away=away)
    scene.desk.online(scene.short, FULL)
    for device in (scene.room, *away):
        scene.desk.online(device, ROOMY)
    return task, session


def ask(scene: Moves, session: str, op: str, items: list[str] | None, ticket: int = 1, *, action: str = "poll") -> Any:
    body = run(session, op, ticket, action=action)
    body = body if items is None else {**body, "vault": items}
    return scene.fleet.client(scene.short).post(PATH, json=body)


def report(scene: Moves, device: Actor, answer: Json, event: str, **extra: Any) -> Json:
    body = {"placement_id": answer["placement_id"], "event": event, **extra}
    response = scene.fleet.client(device).post(REPORT, json=body)
    assert response.status_code == 200, response.text
    return dict(response.json())


def starts(scene: Moves, device: Actor, answer: Json) -> None:
    """The target takes the attempt and gets the hub's one `go`."""
    assert answer["device_id"] == device.id, answer
    report(scene, device, answer, "accepted")
    assert report(scene, device, answer, "started", token="a" * 32)["go"] is True


def use(scene: Moves, device: Actor, item: str, session: str, tool: str = "test_env") -> tuple[int, Any]:
    response = scene.fleet.client(device).post(
        f"/v1/device/vault/items/{item}/use", json={"session_id": session, "tool": tool}
    )
    return response.status_code, response.json()


def refused(reason: str) -> tuple[int, Json]:
    return 403, {"error": "forbidden", "detail": {"reason": reason}}


def test_only_the_target_of_the_running_attempt_opens_the_items_the_run_named(scene: Moves) -> None:
    third = scene.device(ROOMY)
    own(scene, third)
    task, session = working(scene, third)
    scene.desk.offline(third)
    (item, record), (other, _record_of_other) = item_of(scene, task), item_of(scene, task)
    answer = ask(scene, session, operation(scene, session), [item]).json()
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id), answer
    # placed and accepted, it has not got the hub's `go`: nothing yet
    assert use(scene, scene.room, item, session) == FORBIDDEN
    report(scene, scene.room, answer, "accepted")
    assert use(scene, scene.room, item, session) == FORBIDDEN
    assert report(scene, scene.room, answer, "started", token="a" * 32)["go"] is True
    for tool in ("test_env", "vm_file"):
        status, body = use(scene, scene.room, item, session, tool)
        assert (status, body["id"], body["record"]) == (200, item, record)
    # no other tool, no item the run did not name although it is released, no other device, no other session
    for tool in ("work_env", "web_request", "browser"):
        assert use(scene, scene.room, item, session, tool) == FORBIDDEN
    assert use(scene, scene.room, other, session) == FORBIDDEN
    assert use(scene, third, item, session) == FORBIDDEN
    _, foreign = scene.task(state="working")
    assert use(scene, scene.room, item, foreign) == FORBIDDEN
    # the session's device asks as before
    assert use(scene, scene.short, item, session)[0] == 200
    # the attempt ended: the device is a stranger to the session again
    report(scene, scene.room, answer, "ended", outcome="passed")
    assert use(scene, scene.room, item, session) == FORBIDDEN
    # the hub audits the same action, naming the device that asked; a device that may not ask writes no use
    rows = scene.desk.rows(
        "SELECT result, device_id::text, session_id::text, detail FROM hub.audit"
        " WHERE action = 'vault.use' ORDER BY seq"
    )
    assert rows == [
        ("ok", scene.room.id, session, {"tool": "test_env"}),
        ("ok", scene.room.id, session, {"tool": "vm_file"}),
        ("ok", scene.short.id, session, {"tool": "test_env"}),
    ]


def test_the_release_and_the_policy_decide_for_the_target_as_for_the_session_s_device(scene: Moves) -> None:
    task, session = working(scene)
    (item, _), (unreleased, _), (seed, _) = (
        item_of(scene, task),
        item_of(scene, None),
        item_of(scene, task, kind="totp"),
    )
    answer = ask(scene, session, operation(scene, session), [item, unreleased, seed]).json()
    starts(scene, scene.room, answer)
    for device in (scene.short, scene.room):
        assert use(scene, device, item, session)[0] == 200
        assert use(scene, device, unreleased, session) == refused("vm")
        assert use(scene, device, seed, session) == refused("kind")
    # the release ran out, or names another task
    past = scene.now() - timedelta(seconds=1)
    scene.desk.execute("UPDATE hub.vault_item SET vm_until = %s WHERE id = %s", past, item)
    assert use(scene, scene.room, item, session) == refused("vm")
    writer = scene.desk.scene.writer
    other_task, _ = scene.task(state="working")
    assert _vm(writer, item, other_task).status_code == 200
    assert use(scene, scene.room, item, session) == refused("vm")
    assert _vm(writer, item, task).status_code == 200
    assert use(scene, scene.room, item, session)[0] == 200
    assert writer.browser.post(f"/v1/vault/items/{item}/revoke", json={}).status_code == 200
    assert use(scene, scene.room, item, session) == refused("revoked")


def test_a_replaced_attempt_opens_nothing_and_the_next_one_does(scene: Moves) -> None:
    third = scene.device(ROOMY)
    own(scene, third)
    task, session = working(scene, third)
    scene.desk.offline(third)
    item, _ = item_of(scene, task)
    op = operation(scene, session)
    first = ask(scene, session, op, [item]).json()
    assert first["device_id"] == scene.room.id
    report(scene, scene.room, first, "refused", reason="disk")
    scene.desk.online(third, ROOMY)
    scene.desk.hub.clock.advance(4)
    second = ask(scene, session, op, [item]).json()
    starts(scene, third, second)
    assert use(scene, scene.room, item, session) == FORBIDDEN
    assert use(scene, third, item, session)[0] == 200


def uses(scene: Moves) -> int:
    """How many uses of an item the hub audited."""
    ((count,),) = scene.desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'vault.use'")
    return int(count)


def belongs_to_another_organization(scene: Moves, device: Actor) -> None:
    """The device's owner is another organization, a member of which it is, so its key still signs it in
    (`agent_hub.device.keys.RESOLVE`); it stays assigned to the scene's workgroup."""
    other = scene.desk.scene.world.public_org()
    scene.desk.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'device', 'device', 0)",
        other.id,
        device.id,
    )
    scene.desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", other.id, device.id)


def unassigned(scene: Moves, device: Actor) -> None:
    """The admin takes the device, whose only workgroup it is, out of the workgroup: an entry of the signed log, from
    which the hub reads a device's workgroups, and new keys for those who stay."""
    found = scene.desk.scene
    draft, admin = found.draft, found.admin
    draft.add("device_unassign", admin, device=device.id, wg=found.wg)
    wraps: list[Json] = []
    for scope, scope_id in (("wg", found.wg), ("org", found.org)):
        draft.add("rotate", admin, scope=scope, scope_id=scope_id, epoch=2)
        wraps += draft.wraps(admin, scope, scope_id, 2, [admin, found.writer, found.reader, scene.short])
    response = draft.post(admin, wraps)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("ending", ["lease", "operation", "device", "kind", "owner", "assignment"])
def test_an_attempt_that_holds_no_longer_opens_nothing(scene: Moves, ending: str) -> None:
    """Its lease ran out, its operation ended, its device is active no more, is no own device (rule E-62) or one of
    another organization, or is assigned to the workgroup no more: refused at once, before anything settled the
    attempt's row, and no use is audited."""
    task, session = working(scene)
    item, _ = item_of(scene, task)
    op = operation(scene, session)
    starts(scene, scene.room, ask(scene, session, op, [item]).json())
    assert use(scene, scene.room, item, session)[0] == 200
    if ending == "lease":
        scene.desk.hub.clock.advance(int(2 * store.ATTEMPT_LEASE.total_seconds()) + 1)
        assert use(scene, scene.short, item, session)[0] == 200
    elif ending == "operation":
        scene.desk.execute("UPDATE hub.operation SET state = 'failed' WHERE id = %s", op)
    elif ending == "device":
        scene.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", scene.room.id)
    elif ending == "kind":
        scene.desk.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", scene.room.id)
    elif ending == "owner":
        belongs_to_another_organization(scene, scene.room)
    else:
        unassigned(scene, scene.room)
    audited = uses(scene)
    assert audited >= 1
    assert use(scene, scene.room, item, session)[0] in ((401, 403) if ending == "device" else (403,))
    assert uses(scene) == audited
    assert scene.desk.rows("SELECT state FROM hub.run_placement") == [("running",)]


def test_a_run_with_vault_items_goes_to_own_devices_of_the_organization_only(scene: Moves) -> None:
    """Rule E-62: a platform device never opens a credential, so it is no target of such a run - the same run without
    items goes there, and with them it goes to an own device or waits."""
    third = scene.device(ROOMY)
    placed(scene, third)  # a platform device
    task, session = working(scene, third)
    scene.desk.online(scene.room, FULL)
    item, _ = item_of(scene, task)
    assert ask(scene, session, operation(scene, session), None).json()["device_id"] == third.id
    op = operation(scene, session)
    waiting = ask(scene, session, op, [item], ticket=2).json()
    assert (waiting["state"], waiting["reason"]) == ("unplaced", "disk"), waiting
    scene.desk.online(scene.room, ROOMY)
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.room, ROOMY)
    scene.desk.online(third, ROOMY)
    assert ask(scene, session, op, [item], ticket=2).json()["device_id"] == scene.room.id


def test_the_items_are_bound_to_the_operation(scene: Moves) -> None:
    _, session = working(scene)
    items = sorted(new_id() for _ in range(2))
    op = operation(scene, session)
    assert ask(scene, session, op, items).json()["state"] == "placed"
    assert ask(scene, session, op, items[::-1]).json()["state"] == "placed"  # the order says nothing
    for others in (None, items[:1], [*items, new_id()]):
        assert ask(scene, session, op, others).status_code == 409
        assert ask(scene, session, op, others, ticket=2).status_code == 409
    assert ask(scene, session, op, items, ticket=2).json()["duplicate"] is True
    rows = scene.desk.rows("SELECT vault_items::text[] FROM hub.work_start WHERE operation_id = %s ORDER BY seq", op)
    assert rows == [(items,), (items,)]


def test_a_ticket_of_a_runner_that_named_no_items_goes_on_and_gets_none(scene: Moves) -> None:
    """The runner was updated while its run was placed: the same ticket is answered, and its target stays refused."""
    task, session = working(scene)
    item, _ = item_of(scene, task)
    op = operation(scene, session)
    answer = ask(scene, session, op, None).json()
    starts(scene, scene.room, answer)
    again = ask(scene, session, op, [item]).json()
    assert (again["placement_id"], again["placement_state"]) == (answer["placement_id"], "running")
    assert scene.desk.rows("SELECT vault_items FROM hub.work_start WHERE operation_id = %s", op) == [(None,)]
    assert use(scene, scene.room, item, session) == FORBIDDEN
    # another ticket of the operation brings none either
    assert ask(scene, session, op, [item], ticket=2).status_code == 409


@pytest.mark.parametrize("names", ["the same", "none"])
def test_a_close_with_other_items_ends_nothing_and_a_rightful_one_ends_the_run(scene: Moves, names: str) -> None:
    """A runner that gives a run up after its restart names no items (`agent_runner.runplace.source.start_of`)."""
    _, session = working(scene)
    items = sorted(new_id() for _ in range(2))
    op = operation(scene, session)
    starts(scene, scene.room, ask(scene, session, op, items).json())
    rows = "SELECT state, reason FROM hub.run_placement"
    for others in (items[:1], [*items, new_id()], [new_id()]):
        assert ask(scene, session, op, others, action="close").status_code == 409
    assert scene.desk.rows(rows) == [("running", None)]
    answer = ask(scene, session, op, items[::-1] if names == "the same" else None, action="close")
    assert (answer.status_code, answer.json()) == (200, {"state": "closed"})
    assert scene.desk.rows(rows) == [("cancelled", "operation_ended")]


def test_a_close_that_names_items_ends_a_ticket_that_has_none(scene: Moves) -> None:
    """The runner was updated while its run was placed."""
    _, session = working(scene)
    op = operation(scene, session)
    starts(scene, scene.room, ask(scene, session, op, None).json())
    assert ask(scene, session, op, [new_id()], action="close").json() == {"state": "closed"}
    assert scene.desk.rows("SELECT state FROM hub.run_placement") == [("cancelled",)]


def spelled(form: str) -> str:
    """An ID that names an item to `uuid.UUID` and is not the contract's lower-case UUIDv7."""
    one = new_id()
    if form == "version 4":
        return str(uuid.uuid4())
    if form == "upper case":
        return "A" + one[1:].upper()  # at least one letter
    return {"no dashes": one.replace("-", ""), "braces": f"{{{one}}}", "urn": f"urn:uuid:{one}"}[form]


@pytest.mark.parametrize("action", ["poll", "close"])
@pytest.mark.parametrize("form", ["version 4", "upper case", "no dashes", "braces", "urn"])
def test_an_item_that_is_no_lower_case_uuidv7_is_invalid_and_opens_no_ticket(
    scene: Moves, form: str, action: str
) -> None:
    _, session = working(scene)
    body = {**run(session, operation(scene, session), action=action), "vault": [new_id(), spelled(form)]}
    assert scene.fleet.client(scene.short).post(PATH, json=body, **UNCHECKED).status_code == 400
    assert scene.desk.rows("SELECT 1 FROM hub.work_start WHERE kind = 'run'") == []


@pytest.mark.parametrize("form", ["empty", "twice", "many", "null", "text"])
def test_items_of_another_form_are_invalid(scene: Moves, form: str) -> None:
    _, session = working(scene)
    one = new_id()
    items: Any = {
        "empty": [],
        "twice": [one, one],
        "many": [new_id() for _ in range(17)],
        "null": None,
        "text": ["x"],
    }[form]
    body = {**run(session, operation(scene, session)), "vault": items}
    assert scene.fleet.client(scene.short).post(PATH, json=body, **UNCHECKED).status_code == 400
    assert scene.desk.rows("SELECT 1 FROM hub.work_start WHERE kind = 'run'") == []


def test_a_work_start_that_is_no_run_names_no_items(scene: Moves) -> None:
    _, session = working(scene)
    body = {"session_id": session, "ticket": "1" * 16, "cpus": 1, "kind": "work", "action": "poll", "vault": [new_id()]}
    assert scene.fleet.client(scene.short).post(PATH, json=body, **UNCHECKED).status_code == 400
