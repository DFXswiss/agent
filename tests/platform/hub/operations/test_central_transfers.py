"""U-HUB-operations (rule E-62, ADR-538 section 4b, step P4): the operation protocol at the hub - the route of a
pre-check, the pre-check request, the transfer relay between the session's device and the central executor (answer,
peek, take) and the request for re-delivery (03-api.md section 4.16a; `agent_hub.central.transfers`).

The scene is real, as `tests/platform/hub/central/test_central.py` builds it: the session runs on a certified platform
device that joined the scene's organization and workgroup through the membership log and announced `central.handover`;
the central executor is another such device with a root-signed central certificate, the feature `central.operations`
and a live connection. Nothing of the routing is replaced: an executor is lost by going offline or by its
decertification, and the registration routes through `agent_hub.central.store.route_operation` itself, with the
hand-over of the session's device (`handover`, the boot key and its `handover-boot` signature, `Scene.handover`).
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub import signals
from agent_hub.central import store, transfers
from agent_hub.central.transfer import KEEP, RELAY, Relay
from agent_hub.crypto import central as crypto
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.device.features import record_features
from agent_hub.errors import HubError
from agent_hub.stream.publish import MemoryPublisher
from agent_runner.central.handover import sign_boot
from tests.platform.hub.conftest import root_private_key
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import item as outbox_item

Json = dict[str, Any]
ROUTE = "/v1/device/central-checks/route"
CHECKS = "/v1/device/central-checks"
ANSWER = "/v1/device/central-transfers/answer"
PEEK = "/v1/device/central-transfers/peek"
TAKE = "/v1/device/central-transfers/take"
REDELIVER = "/v1/device/central-transfers/redeliver"


def b64u(size: int) -> str:
    return b64u_encode(secrets.token_bytes(size))


@pytest.fixture(autouse=True)
def empty_relay() -> Iterator[None]:
    RELAY.clear()
    yield
    RELAY.clear()


class Scene:
    """The session's platform device and a central executor (module docstring)."""

    def __init__(self, ops: Ops) -> None:
        self.ops = ops
        self.device = self.platform()
        self.announce(self.device, store.HANDOVER)
        self.executor = self.central()

    def platform(self) -> Actor:
        """A certified platform device that joined the scene's organization and workgroup (membership log)."""
        device, _seq = self.ops.fleet.platform_device()
        self.ops.scene.world.join(self.ops.scene.draft, device, wgs={self.ops.scene.wg: "device"})
        return device

    def central(self) -> Actor:
        """A platform device of the workgroup named in a valid central certificate that takes operations, online."""
        device = self.platform()
        self.certificate(device)
        self.announce(device, "central.operations")
        self.heartbeat(device)
        return device

    def certificate(self, device: Actor) -> None:
        """A root-signed central certificate at the head of the platform log (`POST /v1/platform/central`)."""
        head = len(self.ops.fleet.platform.entries) - 1
        body = crypto.make_certificate(root_private_key(), device=device.id, seq=head)
        response = self.ops.hub.root.post("/v1/platform/central", json={"certificate": body})
        assert response.json() == {"stored": True}, response.text

    def seq(self, device: Actor) -> int:
        """The device's certification in the hub's projection of the platform log."""
        return int(self.ops.desk.rows("SELECT certified_seq FROM hub.device WHERE id = %s", device.id)[0][0])

    def heartbeat(self, device: Actor, *, ago: float = 0) -> None:
        """The device's live connection, its last heartbeat `ago` seconds before the hub's time."""
        seen = self.ops.hub.clock() - timedelta(seconds=ago)
        self.ops.desk.execute(
            "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
            " VALUES (%s, 'test', %s, %s) ON CONFLICT (device_id) DO UPDATE SET last_heartbeat_at = %s",
            device.id,
            seen,
            seen,
            seen,
        )

    def offline(self, device: Actor) -> None:
        self.heartbeat(device, ago=3600)

    def decertify(self, device: Actor) -> None:
        self.ops.fleet.platform.post({"type": "device_decertify", "device": device.id})

    def session(self) -> str:
        return self.ops.session(self.device)[1]

    def expire(self, operation: str) -> None:
        """The session's device gives the routed operation up (outbox `operation_transition` `expired`)."""
        seq = self.ops.outbox.position(self.device) + 1
        body = {
            "operation_id": operation,
            "state": "expired",
            "error_code": "timeout",
            "at": self.ops.outbox.now(-0.01),
        }
        statuses = self.ops.outbox.statuses(outbox_item(seq, "operation_transition", body), device=self.device)
        assert [status for _seq, status, _error in statuses] == ["ok"], statuses

    def handover(self, session: str, operation: str, device: Actor | None = None) -> Json:
        """The hand-over of a registration (ADR-538 section 4b point 1): a fresh boot key and the signature of the
        session's device over it (`agent_runner.central.handover.sign_boot`, label `handover-boot`)."""
        boot_key = b64u(32)
        signer = (device or self.device).identity.sig
        boot_sig = sign_boot(signer, boot_key=boot_key, operation_id=operation, session_id=session)
        return {"handover": True, "boot_key": boot_key, "boot_sig": boot_sig}

    def registration(
        self, session: str, operation: str, op_type: str = "github.commit", *, handed: bool = True
    ) -> Json:
        """The body of the registration of the session's device, with the hand-over unless `handed` is False."""
        body = self.ops.request(session, op_type, operation=operation, dedupe=f"handed-{operation}", device=self.device)
        return {**body, **(self.handover(session, operation) if handed else {})}

    def register(self, session: str, operation: str, op_type: str = "github.commit", *, handed: bool = True) -> Json:
        response = self.ops.register(self.registration(session, operation, op_type, handed=handed), self.device)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def announce(self, device: Actor, *features: str) -> None:
        with self.ops.hub.pool.connection() as connection, connection.transaction():
            record_features(connection, UUID(device.id), list(features))

    def post(self, device: Actor, path: str, body: Json) -> httpx.Response:
        return self.ops.fleet.client(device).post(path, json=body)

    def raw(self, device: Actor, path: str, body: Json) -> httpx.Response:
        return self.ops.fleet.client(device).post(path, json=body, extensions=NOT_CONTRACT)

    def ok(self, device: Actor, path: str, body: Json) -> Json:
        response = self.post(device, path, body)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def route(self, operation: str, session: str, op_type: str = "github.commit") -> Json:
        return self.ok(self.device, ROUTE, {"operation_id": operation, "session_id": session, "type": op_type})

    def item(self, operation: str, session: str, kind: str = "params", **change: Any) -> Json:
        fields = {
            "kind": kind,
            "operation_id": operation,
            "sender": transfers.SENDERS[kind],
            "session_id": session,
            "v": 1,
        }
        found: Json = {
            "fields": {**fields, **change.pop("fields", {})},
            "content": b64u(96),
            "keys": [{"device": self.executor.id, "seq": self.seq(self.executor), "sealed": b64u(80)}],
        }
        found.update(change)
        return found

    def request(self, operation: str, session: str, *items: Json) -> httpx.Response:
        body = {"operation_id": operation, "items": list(items) or [self.item(operation, session)]}
        return self.post(self.device, CHECKS, body)

    def answer(self, operation: str, kind: str, **value: Any) -> httpx.Response:
        return self.post(self.executor, ANSWER, {"operation_id": operation, "kind": kind, **value})

    def sealed(self) -> Json:
        return {"sealed": b64u(120), "sig": b64u(64)}

    def peek(self, device: Actor, operation: str, kind: str) -> Json:
        return self.ok(device, PEEK, {"operation_id": operation, "kind": kind})

    def take(self, device: Actor, operation: str, kind: str) -> None:
        assert self.ok(device, TAKE, {"operation_id": operation, "kind": kind}) == {}

    def record(self, operation: str) -> list[tuple[Any, ...]]:
        return [
            tuple(row)
            for row in self.ops.desk.rows(
                "SELECT step, kind, device_id::text, executor_id::text FROM hub.central_transfer"
                " WHERE operation_id = %s ORDER BY id",
                operation,
            )
        ]

    def handed(self, op_type: str = "github.commit") -> tuple[str, str]:
        """An operation of a new session with a route of this protocol, which its registration routed to the
        executor (`store.route_operation`); its ID and session."""
        session = self.session()
        operation = new_id()
        self.route(operation, session, op_type)
        assert self.register(session, operation, op_type)["executor_id"] == self.executor.id
        return operation, session

    def redeliver(self, device: Actor, operation: str) -> httpx.Response:
        return self.post(device, REDELIVER, {"operation_id": operation, "boot_key": b64u(32), "boot_sig": b64u(64)})


@pytest.fixture
def scene(ops: Ops) -> Scene:
    return Scene(ops)


# -- the route ------------------------------------------------------------------------------------------------------


def routes(ops: Ops, operation: str) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in ops.desk.rows(
            "SELECT session_id::text, device_id::text, type, executor_id::text, executor_seq FROM hub.central_route"
            " WHERE operation_id = %s ORDER BY id",
            operation,
        )
    ]


def test_the_hub_names_the_executor_of_a_pre_check(scene: Scene, ops: Ops) -> None:
    session = scene.session()
    operation = new_id()
    seq = scene.seq(scene.executor)
    assert scene.route(operation, session) == {"executor_id": scene.executor.id, "seq": seq, "channel": None}
    assert routes(ops, operation) == [(session, scene.device.id, "github.commit", scene.executor.id, seq)]
    # the same request again answers the same executor and writes nothing
    assert scene.route(operation, session)["executor_id"] == scene.executor.id
    assert len(routes(ops, operation)) == 1
    # the executor goes offline and another one serves the workgroup: a new route to it
    other = scene.central()
    scene.offline(scene.executor)
    assert scene.route(operation, session) == {"executor_id": other.id, "seq": scene.seq(other), "channel": None}
    assert len(routes(ops, operation)) == 2
    # nobody serves the session now (the other one lost its certification): no hand-over
    scene.decertify(other)
    assert scene.route(new_id(), session) == {"executor_id": None, "seq": None, "channel": None}
    # a type without a credential is never handed over
    scene.heartbeat(scene.executor)
    assert scene.route(new_id(), session, "task.set_title") == {"executor_id": None, "seq": None, "channel": None}
    # the same operation ID for another type is a conflict
    response = scene.post(scene.device, ROUTE, {"operation_id": operation, "session_id": session, "type": "mail.find"})
    assert (response.status_code, response.json()["error"]) == (409, "id_conflict")


def test_a_route_follows_a_new_certification_of_its_executor(scene: Scene, ops: Ops) -> None:
    """An executor certified again under the same device ID seals with the keys of its new certification: the route
    of an operation names that `seq` in a new row, never the stored one."""
    session = scene.session()
    operation = new_id()
    first = scene.seq(scene.executor)
    assert scene.route(operation, session)["seq"] == first
    scene.decertify(scene.executor)
    again = ops.fleet.certify(scene.executor, ops.fleet.platform_invite())
    scene.certificate(scene.executor)  # a recertified device needs a new central certificate
    assert scene.seq(scene.executor) == again != first
    assert scene.route(operation, session) == {"executor_id": scene.executor.id, "seq": again, "channel": None}
    assert [row[4] for row in routes(ops, operation)] == [first, again]
    # the items now name the new certification
    assert scene.request(operation, session).status_code == 200


def test_a_moved_session_routes_its_pre_check_from_the_new_device(scene: Scene, ops: Ops) -> None:
    """After a move of the session the new device asks for the route: a new row of that device, from which alone the
    pre-check goes and to which alone its answer comes; the device the session left gets 404."""
    session = scene.session()
    operation = new_id()
    old = scene.device
    scene.route(operation, session)
    newer = scene.platform()
    scene.announce(newer, store.HANDOVER)
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", newer.id, session)
    body = {"operation_id": operation, "session_id": session, "type": "github.commit"}
    assert scene.post(old, ROUTE, body).status_code == 403  # the session no longer runs there
    seq = scene.seq(scene.executor)
    assert scene.ok(newer, ROUTE, body) == {"executor_id": scene.executor.id, "seq": seq, "channel": None}
    assert [row[1] for row in routes(ops, operation)] == [old.id, newer.id]
    items = {"operation_id": operation, "items": [scene.item(operation, session)]}
    assert scene.post(old, CHECKS, items).status_code == 404
    assert scene.post(newer, CHECKS, items).status_code == 200
    scene.answer(operation, "check", **scene.sealed())
    assert scene.post(old, PEEK, {"operation_id": operation, "kind": "check"}).status_code == 404
    assert "sealed" in scene.peek(newer, operation, "check")
    # the new device asks again: its own route is kept
    assert scene.ok(newer, ROUTE, body)["executor_id"] == scene.executor.id
    assert len(routes(ops, operation)) == 2


def test_a_device_the_session_left_neither_sends_nor_reads_a_pre_check(scene: Scene, ops: Ops) -> None:
    """The session moved and the new device has not asked for a route yet: the route still names the old device, but
    the pre-check follows the session - the old device's request, peek and take of the answer are 404."""
    session = scene.session()
    operation = new_id()
    old = scene.device
    scene.route(operation, session)
    scene.request(operation, session)
    scene.answer(operation, "check", **scene.sealed())
    newer = scene.platform()
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", newer.id, session)
    items = {"operation_id": operation, "items": [scene.item(operation, session)]}
    assert scene.post(old, CHECKS, items).status_code == 404
    read = {"operation_id": operation, "kind": "check"}
    assert scene.post(old, PEEK, read).status_code == 404
    assert scene.post(old, TAKE, read).status_code == 404
    assert RELAY.held() == 2  # nothing was taken or replaced


def test_only_the_session_device_that_hands_over_asks_for_a_route(scene: Scene, ops: Ops) -> None:
    session = scene.session()
    body = {"operation_id": new_id(), "session_id": session, "type": "github.commit"}
    assert scene.post(scene.executor, ROUTE, body).status_code == 403  # not the session's device
    unknown = scene.post(scene.device, ROUTE, {**body, "session_id": new_id()})
    assert unknown.status_code == 404
    scene.announce(scene.device)  # a runner that does not hand over
    assert scene.post(scene.device, ROUTE, body).status_code == 403


def test_a_device_of_an_organization_asks_for_no_route(scene: Scene, ops: Ops) -> None:
    """The scene's org device announces `central.handover` and still gets no route (D-538-1)."""
    scene.announce(ops.device, store.HANDOVER)
    session = scene.session()
    body = {"operation_id": new_id(), "session_id": session, "type": "github.commit"}
    assert scene.post(ops.device, ROUTE, body).status_code == 403


# -- the pre-check --------------------------------------------------------------------------------------------------


def test_the_pre_check_request_reaches_the_executor(scene: Scene, ops: Ops, published: MemoryPublisher) -> None:
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    published.clear()
    items = [scene.item(operation, session), scene.item(operation, session, "gitstate")]
    assert scene.request(operation, session, *items).json() == {}
    assert [str(entry.audience.id) for entry in published.items() if entry.frame == "reconcile"] == [scene.executor.id]
    assert scene.record(operation) == [("came", "params", scene.device.id, scene.executor.id)]
    # the executor reads the items without taking them, then takes them
    assert scene.peek(scene.executor, operation, "params") == {"items": items}
    assert scene.peek(scene.executor, operation, "params") == {"items": items}
    # nobody else reads them
    assert scene.post(scene.device, PEEK, {"operation_id": operation, "kind": "params"}).status_code == 404
    scene.take(scene.executor, operation, "params")
    assert scene.record(operation)[-1] == ("taken", "params", scene.device.id, scene.executor.id)
    scene.take(scene.executor, operation, "params")  # a repetition changes nothing
    assert len(scene.record(operation)) == 2
    assert scene.peek(scene.executor, operation, "params") == {"lost": "params_lost"}


def test_the_executor_waits_for_the_items_it_was_named_for(scene: Scene, ops: Ops) -> None:
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    assert scene.peek(scene.executor, operation, "params") == {"pending": True}
    # a pre-check answer before the request came, and a peek of it, have nothing to answer
    assert scene.answer(operation, "check", **scene.sealed()).status_code == 404
    assert scene.post(scene.device, PEEK, {"operation_id": operation, "kind": "check"}).status_code == 404


def test_a_pre_check_request_must_fit_its_route(scene: Scene, ops: Ops) -> None:
    session = scene.session()
    operation = new_id()
    # no route: nothing to send
    assert scene.request(operation, session).status_code == 404
    scene.route(operation, session)
    wrong_key = {"device": new_id(), "seq": scene.seq(scene.executor), "sealed": b64u(80)}
    refused = [
        [scene.item(operation, session, keys=[wrong_key])],
        [
            scene.item(
                operation,
                session,
                keys=[{**wrong_key, "device": scene.executor.id, "seq": scene.seq(scene.executor) + 1}],
            )
        ],
        [scene.item(operation, session, fields={"operation_id": new_id()})],
        [scene.item(operation, session, fields={"session_id": new_id()})],
        [scene.item(operation, session, fields={"sender": "runner"})],
        [scene.item(operation, session), scene.item(operation, session)],
        [scene.item(operation, session, "gitstate")],
        [scene.item(operation, session, content="AB")],  # not canonical base64url
    ]
    for items in refused:
        response = scene.raw(scene.device, CHECKS, {"operation_id": operation, "items": items})
        assert (response.status_code, response.json()["error"]) == (400, "params_invalid"), items
    # an item has a content in every form (04-crypto.md section 4.15g): the contract refuses one without
    params = scene.item(operation, session)
    params.pop("content")
    assert scene.raw(scene.device, CHECKS, {"operation_id": operation, "items": [params]}).status_code == 400
    bad_key = scene.item(
        operation, session, keys=[{"device": scene.executor.id, "seq": scene.seq(scene.executor), "sealed": "B" * 43}]
    )
    response = scene.raw(scene.device, CHECKS, {"operation_id": operation, "items": [bad_key]})
    assert response.json()["error"] == "params_invalid"
    assert scene.record(operation) == []
    assert RELAY.held() == 0
    # only the device the route named sends it
    other = scene.post(scene.executor, CHECKS, {"operation_id": operation, "items": [scene.item(operation, session)]})
    assert other.status_code == 404


def test_the_bound_of_a_value_is_its_encoded_text(scene: Scene, ops: Ops) -> None:
    """A value of exactly the bound as it travels passes, also with 192 KiB of plaintext; one character more is
    refused, with the reason that names the chunked form only where that form exists (a `gitstate` item, a result):
    a `params` item and a pre-check answer have no chunked path yet."""
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    at_bound = b64u_encode(secrets.token_bytes(transfers.VALUE_CHARS * 3 // 4))
    assert len(at_bound) == transfers.VALUE_CHARS
    assert (
        scene.raw(
            scene.device,
            CHECKS,
            {"operation_id": operation, "items": [scene.item(operation, session, content=at_bound)]},
        ).status_code
        == 200
    )
    above = b64u_encode(secrets.token_bytes(transfers.VALUE_CHARS * 3 // 4 + 1))
    response = scene.raw(
        scene.device, CHECKS, {"operation_id": operation, "items": [scene.item(operation, session, content=above)]}
    )
    assert response.status_code == 400
    assert response.json()["error"] == "params_invalid"
    assert response.json()["detail"] == {"pointers": ["/items/0/content"]}
    large_gitstate = scene.item(operation, session, "gitstate", content=above)
    response = scene.raw(
        scene.device, CHECKS, {"operation_id": operation, "items": [scene.item(operation, session), large_gitstate]}
    )
    assert response.json()["detail"] == {"pointers": ["/items/1/content"], "reason": "chunked_form"}
    scene.answer(operation, "check", sealed=at_bound, sig=b64u(64))
    assert scene.peek(scene.device, operation, "check")["sealed"] == at_bound
    response = scene.raw(
        scene.executor, ANSWER, {"operation_id": operation, "kind": "check", "sealed": above, "sig": b64u(64)}
    )
    assert response.status_code == 400
    assert response.json()["detail"] == {"pointers": ["/sealed"]}
    handed, _session = scene.handed()
    response = scene.raw(
        scene.executor, ANSWER, {"operation_id": handed, "kind": "result", "sealed": above, "sig": b64u(64)}
    )
    assert response.json()["detail"] == {"pointers": ["/sealed"], "reason": "chunked_form"}
    assert scene.answer(handed, "result", sealed=at_bound, sig=b64u(64)).status_code == 200


def test_the_pre_check_answer_reaches_the_session_device(scene: Scene, ops: Ops, published: MemoryPublisher) -> None:
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    scene.request(operation, session)
    assert scene.peek(scene.device, operation, "check") == {"pending": True}
    # only the executor of the route answers
    wrong = scene.post(scene.device, ANSWER, {"operation_id": operation, "kind": "check", **scene.sealed()})
    assert wrong.status_code == 404
    published.clear()
    value = scene.sealed()
    assert scene.answer(operation, "check", **value).json() == {}
    assert [str(entry.audience.id) for entry in published.items() if entry.frame == "reconcile"] == [scene.device.id]
    assert scene.peek(scene.device, operation, "check") == value
    scene.take(scene.device, operation, "check")
    assert scene.peek(scene.device, operation, "check") == {"lost": "check_lost"}
    assert scene.record(operation) == [
        ("came", "params", scene.device.id, scene.executor.id),
        ("came", "check", scene.device.id, scene.executor.id),
        ("taken", "check", scene.device.id, scene.executor.id),
    ]
    # a new attempt drops an answer of the earlier one still held
    scene.answer(operation, "check", **scene.sealed())
    scene.request(operation, session)
    assert scene.peek(scene.device, operation, "check") == {"pending": True}


def test_a_lost_executor_loses_the_pre_check(scene: Scene, ops: Ops) -> None:
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    scene.request(operation, session)
    scene.offline(scene.executor)  # offline before it answered
    assert scene.peek(scene.device, operation, "check") == {"lost": "check_lost"}


def test_a_restart_of_the_hub_loses_what_the_relay_held(scene: Scene, ops: Ops) -> None:
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    scene.request(operation, session)
    RELAY.clear()
    assert scene.peek(scene.executor, operation, "params") == {"lost": "params_lost"}
    scene.answer(operation, "check", **scene.sealed())
    RELAY.clear()
    assert scene.peek(scene.device, operation, "check") == {"lost": "check_lost"}
    # a take of what is no longer held changes nothing
    before = scene.record(operation)
    scene.take(scene.device, operation, "check")
    assert scene.record(operation) == before


def test_an_answer_must_have_its_form(scene: Scene, ops: Ops) -> None:
    operation, _session = scene.handed()
    key = {"sealed": b64u(80), "sig": b64u(64)}
    refused = [
        ("check", {}),
        ("check", {**scene.sealed(), "key": key}),
        ("gitstate", {"key": key}),  # a large git metadata answer has its seal as well (04-crypto.md 4.15f)
        ("gitstate", {"key": key, "sig": b64u(64)}),
        ("result", {"key": key}),
        ("result_gone", scene.sealed()),
        ("result", {"sealed": "AB", "sig": b64u(64)}),
        ("result", {**scene.sealed(), "key": {"sealed": "B" * 43, "sig": b64u(64)}}),
    ]
    for kind, value in refused:
        response = scene.raw(scene.executor, ANSWER, {"operation_id": operation, "kind": kind, **value})
        assert (response.status_code, response.json()["error"]) == (400, "params_invalid"), (kind, value)
    assert scene.record(operation) == []


def test_bounds_of_a_value() -> None:
    assert len(transfers._decoded(b64u(64), "/sealed")) == 64
    with pytest.raises(HubError, match="params_invalid") as empty:
        transfers._decoded("", "/sealed")
    assert empty.value.detail == {"pointers": ["/sealed"]}
    with pytest.raises(HubError, match="params_invalid") as key:
        transfers._decoded("A" * (transfers.KEY_CHARS + 4), "/key/sealed", transfers.KEY_CHARS)
    assert key.value.detail == {"pointers": ["/key/sealed"]}  # a key item never takes the chunked form


# -- the result -----------------------------------------------------------------------------------------------------


def test_the_result_and_its_git_metadata_reach_the_session_device(scene: Scene, ops: Ops) -> None:
    operation, _session = scene.handed()
    assert scene.peek(scene.device, operation, "result") == {"pending": True}
    assert scene.peek(scene.device, operation, "gitstate") == {"pending": True}
    # above the bound: the seal names the chunked form ({"large": ...}) and the key item travels next to it
    gitstate = {**scene.sealed(), "key": {"sealed": b64u(80), "sig": b64u(64)}}
    result = {**scene.sealed(), "key": {"sealed": b64u(80), "sig": b64u(64)}}
    assert scene.answer(operation, "gitstate", **gitstate).json() == {}
    assert scene.answer(operation, "result", **result).json() == {}
    assert scene.peek(scene.device, operation, "gitstate") == gitstate
    assert scene.peek(scene.device, operation, "result") == result
    # only the session's device reads them, and only the executor of the operation posts them
    assert scene.post(scene.executor, PEEK, {"operation_id": operation, "kind": "result"}).status_code == 404
    assert scene.post(scene.device, ANSWER, {"operation_id": operation, "kind": "result_gone"}).status_code == 404
    scene.take(scene.device, operation, "gitstate")
    scene.take(scene.device, operation, "result")
    assert scene.peek(scene.device, operation, "result") == {"lost": "result_lost"}
    assert scene.peek(scene.device, operation, "gitstate") == {"lost": "gitstate_lost"}


def test_the_end_of_an_operation_drops_its_pre_check_but_keeps_its_result(scene: Scene, ops: Ops) -> None:
    """When the operation reaches a final state (the signal `operation.finished`), the relay drops its pre-check items
    and answer; the result and the git metadata answer stay for their delivery and re-delivery."""
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    scene.request(operation, session)
    scene.answer(operation, "check", **scene.sealed())
    assert scene.register(session, operation)["executor_id"] == scene.executor.id
    result, gitstate = scene.sealed(), scene.sealed()
    scene.answer(operation, "gitstate", **gitstate)
    scene.answer(operation, "result", **result)
    assert RELAY.held() == 4
    scene.expire(operation)
    assert RELAY.held() == 2
    assert scene.peek(scene.executor, operation, "params") == {"lost": "params_lost"}
    assert scene.peek(scene.device, operation, "check") == {"lost": "check_lost"}
    assert scene.peek(scene.device, operation, "gitstate") == gitstate
    assert scene.peek(scene.device, operation, "result") == result
    # an operation that never passed the relay holds nothing to drop
    signals.emit(
        "operation.finished",
        operation_id=UUID(new_id()),
        session_id=UUID(session),
        task_id=UUID(new_id()),
        org_id=UUID(new_id()),
        state="succeeded",
    )
    assert RELAY.held() == 2


def test_no_git_metadata_for_an_operation_without_git_state(scene: Scene) -> None:
    operation, _session = scene.handed("mail.find")
    response = scene.answer(operation, "gitstate", **scene.sealed())
    assert (response.status_code, response.json()["error"]) == (400, "params_invalid")


def test_a_lost_executor_loses_an_open_result(scene: Scene) -> None:
    operation, _session = scene.handed()
    scene.decertify(scene.executor)  # its certificate is gone before it answered
    assert scene.peek(scene.device, operation, "result") == {"lost": "result_lost"}


def test_an_operation_that_was_not_handed_over_has_no_transfers(scene: Scene, ops: Ops) -> None:
    session = scene.session()
    # a route of the protocol, but a registration without the hand-over: the session's device executes it
    operation = new_id()
    scene.route(operation, session)
    assert "executor_id" not in scene.register(session, operation, handed=False)
    assert scene.answer(operation, "result", **scene.sealed()).status_code == 404
    assert scene.post(scene.device, PEEK, {"operation_id": operation, "kind": "result"}).status_code == 404
    assert scene.redeliver(scene.device, operation).status_code == 404
    # an operation nobody knows
    assert scene.post(scene.device, TAKE, {"operation_id": new_id(), "kind": "check"}).status_code == 404


# -- the re-delivery ------------------------------------------------------------------------------------------------


def test_a_lost_result_is_delivered_again(scene: Scene, ops: Ops, published: MemoryPublisher) -> None:
    operation, _session = scene.handed()
    scene.answer(operation, "result", **scene.sealed())
    # only an operation that ended is delivered again
    assert scene.redeliver(scene.device, operation).status_code == 404
    scene.expire(operation)
    RELAY.clear()  # a restart of the hub
    assert scene.peek(scene.device, operation, "result") == {"lost": "result_lost"}
    published.clear()
    boot_key, boot_sig = b64u(32), b64u(64)
    body = {"operation_id": operation, "boot_key": boot_key, "boot_sig": boot_sig}
    assert scene.ok(scene.device, REDELIVER, body) == {}
    assert [str(entry.audience.id) for entry in published.items() if entry.frame == "reconcile"] == [scene.executor.id]
    rows = ops.desk.rows(
        "SELECT device_id::text, executor_id::text, boot_key, boot_sig FROM hub.central_transfer"
        " WHERE operation_id = %s AND step = 'redeliver'",
        operation,
    )
    assert [(row[0], row[1], b64u_encode(bytes(row[2])), b64u_encode(bytes(row[3]))) for row in rows] == [
        (scene.device.id, scene.executor.id, boot_key, boot_sig)
    ]
    # not there yet: no loss
    assert scene.peek(scene.device, operation, "result") == {"pending": True}
    assert scene.peek(scene.device, operation, "gitstate") == {"pending": True}
    value = scene.sealed()
    scene.answer(operation, "result", **value)
    assert scene.peek(scene.device, operation, "result") == value


def test_a_redelivery_the_executor_cannot_serve_is_gone(scene: Scene, ops: Ops) -> None:
    operation, _session = scene.handed()
    scene.expire(operation)
    scene.redeliver(scene.device, operation)
    scene.answer(operation, "result_gone")
    assert scene.peek(scene.device, operation, "result") == {"gone": True}
    assert scene.peek(scene.device, operation, "gitstate") == {"gone": True}


def test_a_redelivery_nobody_answers_is_gone_after_30_minutes(scene: Scene, ops: Ops) -> None:
    operation, _session = scene.handed()
    scene.expire(operation)
    scene.redeliver(scene.device, operation)
    ops.hub.clock.advance(transfers.GONE_AFTER.total_seconds() - 1)
    assert scene.peek(scene.device, operation, "result") == {"pending": True}
    ops.hub.clock.advance(1)
    assert scene.peek(scene.device, operation, "result") == {"gone": True}


def test_a_moved_session_takes_its_result_on_the_new_device(scene: Scene, ops: Ops) -> None:
    operation, session = scene.handed()
    scene.answer(operation, "result", **scene.sealed())
    scene.expire(operation)
    newer = scene.platform()
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", newer.id, session)
    # the device the session left asks no more; the new one asks and becomes the receiver
    assert scene.redeliver(scene.device, operation).status_code == 404
    response = scene.redeliver(newer, operation)
    assert response.status_code == 200, response.text
    assert scene.post(scene.device, PEEK, {"operation_id": operation, "kind": "result"}).status_code == 404
    assert scene.peek(newer, operation, "result") == {"pending": True}  # the result sealed for the old key is dropped
    value = scene.sealed()
    scene.answer(operation, "result", **value)
    assert scene.record(operation)[-1] == ("came", "result", newer.id, scene.executor.id)
    assert scene.peek(newer, operation, "result") == value
    scene.take(newer, operation, "result")
    assert scene.record(operation)[-1] == ("taken", "result", newer.id, scene.executor.id)


def test_a_redelivery_names_a_key_and_a_signature(scene: Scene, ops: Ops) -> None:
    operation, _session = scene.handed()
    scene.expire(operation)
    for key, sig in (("B" * 43, b64u(64)),):  # a key that is not canonical base64url
        body = {"operation_id": operation, "boot_key": key, "boot_sig": sig}
        response = scene.raw(scene.device, REDELIVER, body)
        assert (response.status_code, response.json()["error"]) == (400, "params_invalid")


# -- the relay ------------------------------------------------------------------------------------------------------


def test_the_relay_keeps_a_value_at_most_30_minutes(clock: Any) -> None:
    relay = Relay()
    key = (UUID(new_id()), "result")
    relay.put(key, {"sealed": "a"}, clock())
    relay.put(key, {"sealed": "b"}, clock())  # a value that comes again takes the place of the one held
    assert relay.peek(key, clock()) == {"sealed": "b"}
    assert relay.held() == 1
    assert relay.peek(key, clock.advance(KEEP.total_seconds())) == {"sealed": "b"}
    assert relay.peek(key, clock.advance(1)) is None
    assert relay.held() == 0
    assert not relay.take(key)
