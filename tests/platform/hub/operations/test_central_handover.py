"""U-HUB-operations (rule E-62, ADR-538 section 4b point 1, step P4 part 2a): the hand-over of a registration under
`limits.api` 6 - `handover: true` with the session's boot key and the device's `handover-boot` signature over it, routed
only to the executor the operation's newest route names for the registering device, else `rejected` with
`params_lost` (03-api.md section 8.3; `agent_hub.central.store.route_operation`, `agent_hub.central.transfers.named`).

The scene is the real one of `test_central_transfers.Scene`: certified platform devices of the scene's organization
and workgroup, a root-signed central certificate, the announced features and a live connection. Nothing of the routing
is replaced: the route comes from `POST /v1/device/central-checks/route`, an executor is lost by going offline, by its
decertification or by a new certification, and the registration runs `store.route_operation` itself. The boot key's
signature is the runner's own (`agent_runner.central.handover.sign_boot`); the hub only stores it.
"""

from __future__ import annotations

import secrets
from typing import Any

import psycopg
import pytest

from agent_hub.central import store
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.keys import ed25519_public_raw
from agent_hub.device.features import CAPACITY_MOVE
from agent_hub.operations.device_state import API
from agent_hub.stream.publish import MemoryPublisher
from agent_runner.central.handover import verify_boot
from agent_runner.crypto.errors import CryptoError
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.operations.test_central_transfers import Scene, b64u
from tests.platform.hub.operations.test_reviews import facts
from tests.platform.hub.operations.test_task_todos import REPO, _repo
from tests.platform.hub.orgs.support import new_id

Json = dict[str, Any]


@pytest.fixture
def scene(ops: Ops) -> Scene:
    return Scene(ops)


def boot(ops: Ops, operation: str) -> tuple[bytes | None, bytes | None]:
    """`boot_key` and `boot_sig` of the operation row."""
    row = ops.desk.rows("SELECT boot_key, boot_sig FROM hub.operation WHERE id = %s", operation)[0]
    return (None if row[0] is None else bytes(row[0]), None if row[1] is None else bytes(row[1]))


def lost(ops: Ops, operation: str) -> None:
    """The registration was `rejected` with `params_lost`: the row, the decision's transition and its audit row."""
    assert ops.operation(operation)[:2] == ("rejected", store.LOST)
    assert ops.desk.rows("SELECT executor_id FROM hub.operation WHERE id = %s", operation) == [(None,)]
    assert ops.transitions(operation)[-1][1:3] == ("rejected", store.LOST)
    action, result, _kind, _actor, detail = ops.audit(operation)[-1]
    assert (action, detail["error_code"]) == ("operation.rejected", store.LOST), result


def test_the_hub_takes_the_hand_over_from_limits_api_6() -> None:
    """A runner sends `handover` only to a hub with `limits.api` 6 or more (03-api.md section 8.3)."""
    assert API >= 6  # 7: the model of a Review 2 in `review_once` (ADR-1145 as amended 2026-12-19)


def test_a_handed_over_registration_goes_to_the_executor_of_its_route(
    scene: Scene, ops: Ops, published: MemoryPublisher
) -> None:
    session = scene.session()
    operation = new_id()
    assert scene.route(operation, session)["executor_id"] == scene.executor.id
    body = scene.registration(session, operation)
    published.clear()
    response = ops.register(body, scene.device)
    assert response.json() == {"state": "accepted", "executor_id": scene.executor.id}, response.text
    contracts_registry().validate("api/device-operations.request.json", body)
    contracts_registry().validate("api/device-operations.response.json", response.json())
    assert ops.desk.rows("SELECT executor_id::text FROM hub.operation WHERE id = %s", operation) == [
        (scene.executor.id,)
    ]
    assert [str(entry.audience.id) for entry in published.items() if entry.frame == "reconcile"] == [scene.executor.id]
    # the row keeps the boot key and the device's signature as they came; the executor verifies the signature with the
    # key of the session's device (04-crypto.md section 4.15f), the hub never does
    key, sig = boot(ops, operation)
    assert (b64u_encode(key or b""), b64u_encode(sig or b"")) == (body["boot_key"], body["boot_sig"])
    verify_boot(
        ed25519_public_raw(scene.device.identity.sig),
        boot_key=body["boot_key"],
        operation_id=operation,
        session_id=session,
        boot_sig=body["boot_sig"],
    )
    # a repetition answers the same decision; another key or signature, or none, is another registration
    assert ops.register(body, scene.device).json() == {
        "state": "accepted",
        "executor_id": scene.executor.id,
        "replayed": True,
    }
    for changed in (
        {**body, "boot_key": b64u(32)},
        {**body, "boot_sig": b64u(64)},
        {key: value for key, value in body.items() if key not in ("handover", "boot_key", "boot_sig")},
    ):
        again = ops.register(changed, scene.device)
        assert (again.status_code, again.json()["error"]) == (409, "id_conflict")


def test_the_hub_stores_a_signature_it_does_not_check(scene: Scene, ops: Ops) -> None:
    """The hub only hands `boot_sig` on (04-crypto.md section 4.15f): a signature of another device, or none that
    verifies at all, is stored as it came, and the executor refuses to seal to it."""
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    # signed by another device than the session's
    body = {**scene.registration(session, operation), **scene.handover(session, operation, scene.executor)}
    assert ops.register(body, scene.device).json()["executor_id"] == scene.executor.id
    with pytest.raises(CryptoError, match="signature_invalid"):
        verify_boot(
            ed25519_public_raw(scene.device.identity.sig),
            boot_key=body["boot_key"],
            operation_id=operation,
            session_id=session,
            boot_sig=body["boot_sig"],
        )
    # random bytes
    other = new_id()
    scene.route(other, session)
    random_sig = {**scene.registration(session, other), "boot_sig": b64u_encode(secrets.token_bytes(64))}
    assert ops.register(random_sig, scene.device).json()["executor_id"] == scene.executor.id
    assert b64u_encode(boot(ops, other)[1] or b"") == random_sig["boot_sig"]


def test_a_registration_without_the_hand_over_stays_with_the_device(scene: Scene, ops: Ops) -> None:
    """Also from a runner that announced `central.handover` and with a route of the operation: the hub routes no
    registration by the announcement alone (ADR-538 section 4b point 1)."""
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    assert scene.register(session, operation, handed=False) == {"state": "accepted"}
    assert ops.desk.rows("SELECT executor_id FROM hub.operation WHERE id = %s", operation) == [(None,)]
    assert boot(ops, operation) == (None, None)
    # a repetition with the hand-over is another registration
    again = ops.register(scene.registration(session, operation), scene.device)
    assert (again.status_code, again.json()["error"]) == (409, "id_conflict")
    # without any route either
    assert scene.register(session, new_id(), "mail.find", handed=False) == {"state": "accepted"}


@pytest.mark.parametrize(
    ("key", "sig"),
    [
        (b"k" * 32, None),
        (None, b"s" * 64),
        (b"k" * 31, b"s" * 64),
        (b"k" * 32, b"s" * 63),
        (b"k" * 64, b"s" * 32),
    ],
)
def test_the_database_takes_the_boot_key_and_its_signature_only_together(
    scene: Scene, ops: Ops, key: bytes | None, sig: bytes | None
) -> None:
    """The check `operation_handover_boot` (migration 20261216063512_operation_handover; 02-data-model.md section 2.5:
    both or neither): a key without a signature, a signature without a key and a wrong length are refused by the
    database itself, also where the hub's own code would never write them; NULL in both and 32 and 64 bytes are
    taken."""
    session = scene.session()
    operation = new_id()
    assert scene.register(session, operation, handed=False) == {"state": "accepted"}
    write = "UPDATE hub.operation SET boot_key = %s, boot_sig = %s WHERE id = %s"
    with pytest.raises(psycopg.errors.CheckViolation, match="operation_handover_boot"):
        ops.desk.execute(write, key, sig, operation)
    assert boot(ops, operation) == (None, None)
    whole = (secrets.token_bytes(32), secrets.token_bytes(64))
    ops.desk.execute(write, *whole, operation)
    assert boot(ops, operation) == whole
    ops.desk.execute(write, None, None, operation)
    assert boot(ops, operation) == (None, None)


def test_a_hand_over_without_a_route_is_lost(scene: Scene, ops: Ops) -> None:
    session = scene.session()
    operation = new_id()
    body = scene.registration(session, operation)
    assert ops.register(body, scene.device).json() == {"state": "rejected", "error_code": store.LOST}
    lost(ops, operation)
    # its key and signature stay with the row (a repetition compares them) and the repetition answers the same
    assert boot(ops, operation)[0] is not None
    assert ops.register(body, scene.device).json() == {
        "state": "rejected",
        "error_code": store.LOST,
        "replayed": True,
    }


def test_a_hand_over_whose_executor_no_longer_serves_is_lost(scene: Scene, ops: Ops) -> None:
    """The executor that answered the pre-check went offline, lost its certification or was certified again (the guest
    sealed to the keys of the route's certification): nothing ran, and a new attempt starts with a new route."""
    session = scene.session()
    offline = new_id()
    scene.route(offline, session)
    scene.offline(scene.executor)
    assert scene.register(session, offline)["error_code"] == store.LOST
    lost(ops, offline)
    scene.heartbeat(scene.executor)
    decertified = new_id()
    scene.route(decertified, session)
    scene.decertify(scene.executor)
    assert scene.register(session, decertified)["error_code"] == store.LOST
    # certified again (a recertified device needs a new central certificate): a route now names the new `seq`
    ops.fleet.certify(scene.executor, ops.fleet.platform_invite())
    scene.certificate(scene.executor)
    recertified = new_id()
    seq = scene.route(recertified, session)["seq"]
    # and once more: the route's certification is not the executor's any more, the guest sealed to older keys
    scene.decertify(scene.executor)
    ops.fleet.certify(scene.executor, ops.fleet.platform_invite())
    scene.certificate(scene.executor)
    assert scene.seq(scene.executor) != seq
    assert scene.register(session, recertified)["error_code"] == store.LOST
    # a new attempt asks for a new route and is handed over
    again = new_id()
    assert scene.route(again, session)["seq"] == scene.seq(scene.executor)
    assert scene.register(session, again)["executor_id"] == scene.executor.id


def test_a_hand_over_must_fit_its_route(scene: Scene, ops: Ops) -> None:
    """The newest route names the registering device, the session and the type, else the registration and the route
    would disagree."""
    session = scene.session()
    other_type = new_id()
    scene.route(other_type, session, "github.commit")
    assert scene.register(session, other_type, "mail.find")["error_code"] == store.LOST
    # the route of another session of the same device
    other_session = new_id()
    scene.route(other_session, scene.session())
    assert scene.register(session, other_session)["error_code"] == store.LOST
    # the session moved: the new device registers, but the newest route still names the old one
    moved = new_id()
    scene.route(moved, session)
    newer = scene.platform()
    scene.announce(newer, store.HANDOVER)
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", newer.id, session)
    scene.device = newer
    assert scene.register(session, moved)["error_code"] == store.LOST
    # once the new device asked for its own route, its hand-over goes through
    routed = new_id()
    scene.route(routed, session)
    assert scene.register(session, routed)["executor_id"] == scene.executor.id


def test_a_hand_over_from_a_runner_that_does_not_hand_over_is_lost(scene: Scene, ops: Ops) -> None:
    """A device that no longer announces `central.handover`, and a device of an organization, which gets no route
    (D-538-1), are never handed over."""
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    scene.announce(scene.device)
    assert scene.register(session, operation)["error_code"] == store.LOST
    lost(ops, operation)
    scene.announce(ops.device, store.HANDOVER)
    _task, org_session = ops.session(ops.device)
    org_operation = new_id()
    body = ops.request(org_session, "github.commit", operation=org_operation, dedupe=new_id(), device=ops.device)
    body.update(scene.handover(org_session, org_operation, ops.device))
    assert ops.register(body, ops.device).json() == {"state": "rejected", "error_code": store.LOST}


def test_a_lost_hand_over_holds_no_dedupe_slot(scene: Scene, ops: Ops) -> None:
    """The slot the registration took before its routing holds nothing once it is `rejected`: the next attempt with
    the same tag takes it over (`agent_hub.operations.dedupe`)."""
    session = scene.session()
    first = new_id()
    body = ops.request(session, "github.commit", operation=first, dedupe="lost-slot", device=scene.device)
    body.update(scene.handover(session, first))
    assert ops.register(body, scene.device).json()["error_code"] == store.LOST
    again = new_id()
    scene.route(again, session)
    retry = ops.request(session, "github.commit", operation=again, dedupe="lost-slot", device=scene.device)
    retry.update(scene.handover(session, again))
    assert ops.register(retry, scene.device).json() == {"state": "accepted", "executor_id": scene.executor.id}
    assert ops.slot_holder("lost-slot") == again
    # a duplicate of a holder is never routed: its route is not even read
    duplicate = new_id()
    copy = ops.request(session, "github.commit", operation=duplicate, dedupe="lost-slot", device=scene.device)
    copy.update(scene.handover(session, duplicate))
    answer = ops.register(copy, scene.device).json()
    assert (answer["state"], answer["duplicate_of"], "executor_id" in answer) == ("duplicate", again, False)


def test_a_lost_hand_over_releases_its_review_claim(scene: Scene, ops: Ops) -> None:
    """A review comment whose hand-over is lost claimed its review row (H3b) before the routing: the row stops holding
    (`reviews.release`, kept), so the same review - the same facts - is accepted on a new attempt with a route instead
    of `review_duplicate` for good."""
    session = scene.session()
    review = facts(posted=[])
    first = new_id()
    body = ops.request(session, "github.comment", operation=first, review_once=review, device=scene.device)
    body.update(scene.handover(session, first))
    assert ops.register(body, scene.device).json() == {"state": "rejected", "error_code": store.LOST}
    released = "SELECT released_at IS NOT NULL FROM hub.review_claim WHERE operation_id = %s"
    assert ops.desk.rows(released, first) == [(True,)]  # kept, no longer holding
    again = new_id()
    scene.route(again, session, "github.comment")
    retry = ops.request(session, "github.comment", operation=again, review_once=review, device=scene.device)
    retry.update(scene.handover(session, again))
    assert ops.register(retry, scene.device).json() == {"state": "accepted", "executor_id": scene.executor.id}
    assert ops.desk.rows(released, again) == [(False,)]  # the new attempt holds the review


def children(ops: Ops, session: str) -> int:
    """The child sessions of `session`."""
    return int(ops.desk.rows("SELECT count(*) FROM hub.session WHERE parent_session_id = %s", session)[0][0])


def test_a_lost_hand_over_of_a_subagent_request_creates_no_child(scene: Scene, ops: Ops) -> None:
    """The child's device is chosen while the decision is still `accepted`; the routing then writes it `rejected` with
    `params_lost` (step 5), and only the decision written counts: no child session exists. Without the hand-over the
    same session's request is accepted with its child, so the device was chosen in the lost case as well. The
    session's device announces `capacity.move` as a current runner does: without an eligible device that has room the
    child then waits without one (rule E-92) instead of the request being denied."""
    scene.announce(scene.device, store.HANDOVER, CAPACITY_MOVE)
    session = scene.session()
    operation = new_id()
    body = scene.registration(session, operation, "subagent.request")
    assert ops.register(body, scene.device).json() == {"state": "rejected", "error_code": store.LOST}
    lost(ops, operation)
    assert children(ops, session) == 0
    answer = scene.register(session, new_id(), "subagent.request", handed=False)
    assert (answer["state"], "child_session_id" in answer) == ("accepted", True), answer
    assert children(ops, session) == 1


def test_a_lost_hand_over_of_a_task_capture_captures_no_task(scene: Scene, ops: Ops) -> None:
    """The other registration that creates something: a `task.capture` whose hand-over is lost captures no task."""
    _repo(ops)
    session = scene.session()
    operation, task = new_id(), new_id()
    body = scene.registration(session, operation, "task.capture")
    meta = ops.scene.wg_event(scene.device, "task.meta", task=task)
    new = {"task_id": task, "meta_event": meta}
    body["task_capture"] = {"repo": REPO, "list": "test-results", "entry": "hub/tasks", "new": new}
    assert ops.register(body, scene.device).json() == {"state": "rejected", "error_code": store.LOST}
    lost(ops, operation)
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE request_operation_id = %s", operation) == [(0,)]


@pytest.mark.parametrize(
    "change",
    [
        {"boot_sig": None},
        {"boot_key": None},
        {"handover": None},
        {"local_check": "rejected", "error_code": "params_invalid"},
    ],
)
def test_the_hand_over_comes_whole_and_only_with_a_passed_local_check(
    scene: Scene, ops: Ops, change: dict[str, Any]
) -> None:
    session = scene.session()
    operation = new_id()
    body = {**scene.registration(session, operation), **change}
    body = {key: value for key, value in body.items() if value is not None}
    response = ops.register(body, scene.device, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), response.text
    assert response.json()["detail"] == {"pointers": ["/handover"]}
    assert ops.desk.rows("SELECT count(*) FROM hub.operation WHERE id = %s", operation) == [(0,)]


@pytest.mark.parametrize(
    "change", [{"handover": False}, {"boot_key": "B" * 43}, {"boot_sig": b64u(32)}, {"boot_key": b64u(64)}]
)
def test_the_hand_over_has_its_form(scene: Scene, ops: Ops, change: dict[str, Any]) -> None:
    session = scene.session()
    body = {**scene.registration(session, new_id()), **change}
    response = ops.register(body, scene.device, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text


@pytest.mark.usefixtures("child_anywhere_off")
def test_a_lost_hand_over_of_a_subagent_request_creates_no_child_switch_off(scene: Scene, ops: Ops) -> None:
    """The child's device is chosen while the decision is still `accepted`; the routing then writes it `rejected` with
    `params_lost` (step 5), and only the decision written counts: no child session exists. Without the hand-over the
    same session's request is accepted with its child, so the device was chosen in the lost case as well."""
    session = scene.session()
    operation = new_id()
    body = scene.registration(session, operation, "subagent.request")
    assert ops.register(body, scene.device).json() == {"state": "rejected", "error_code": store.LOST}
    lost(ops, operation)
    assert children(ops, session) == 0
    answer = scene.register(session, new_id(), "subagent.request", handed=False)
    assert (answer["state"], "child_session_id" in answer) == ("accepted", True), answer
    assert children(ops, session) == 1
