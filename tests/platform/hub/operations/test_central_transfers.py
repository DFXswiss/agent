"""U-HUB-operations (rule E-62, ADR-538 section 4b, step P4): the operation protocol at the hub - the route of a
pre-check, the pre-check request, the transfer relay between the session's device and the central executor (answer,
peek, take) and the request for re-delivery (03-api.md section 4.16a; `agent_hub.central.transfers`).

The scene's org devices stand in for a platform device of the session (`ops.device`) and a central executor
(`ops.scene.other_device`): the platform check, the executor's certification and its presence are set per test, and
the candidates the routing rule names are the executor (the rule itself is tested in `tests/platform/hub/central`).
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub import signals
from agent_hub.central import store, transfers
from agent_hub.central.transfer import KEEP, RELAY, Relay
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.device.features import record_features
from agent_hub.errors import HubError
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.orgs.support import Actor, new_id

Json = dict[str, Any]
SEQ = 7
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
    """The session's device, the executor and what the hub reads of them."""

    def __init__(self, ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ops = ops
        self.device: Actor = ops.device
        self.executor: Actor = ops.scene.other_device
        self.candidates: list[UUID] = [UUID(self.executor.id)]
        self.present = True
        monkeypatch.setattr(store, "is_platform_device", lambda _connection, _device: True)
        monkeypatch.setattr(store, "candidates", lambda _connection, **_options: list(self.candidates))
        monkeypatch.setattr(transfers, "certified_seq", lambda _connection, _device, _root: SEQ)
        monkeypatch.setattr(store, "is_executor", lambda _connection, _device, _root: self.present)
        monkeypatch.setattr(store, "online", lambda _connection, devices, **_options: list(devices))
        self.announce(self.device, store.HANDOVER)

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
            "keys": [{"device": self.executor.id, "seq": SEQ, "sealed": b64u(80)}],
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
        """A routed operation of a new session with a route of this protocol; its ID and session."""
        _task, session = self.ops.session()
        operation = new_id()
        self.route(operation, session, op_type)
        body = self.ops.request(session, op_type, operation=operation, dedupe=f"handed-{operation}")
        assert self.ops.register(body).json()["executor_id"] == self.executor.id
        return operation, session

    def redeliver(self, device: Actor, operation: str) -> httpx.Response:
        return self.post(device, REDELIVER, {"operation_id": operation, "boot_key": b64u(32), "boot_sig": b64u(64)})


@pytest.fixture
def scene(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> Scene:
    found = Scene(ops, monkeypatch)

    def route(_connection: Any, **options: Any) -> UUID | None:
        return UUID(found.executor.id) if store.needs_credential(options["operation_type"]) else None

    monkeypatch.setattr(store, "route_operation", route)
    return found


# -- the route ------------------------------------------------------------------------------------------------------


def test_the_hub_names_the_executor_of_a_pre_check(scene: Scene, ops: Ops) -> None:
    _task, session = ops.session()
    operation = new_id()
    assert scene.route(operation, session) == {"executor_id": scene.executor.id, "seq": SEQ, "channel": None}
    rows = ops.desk.rows(
        "SELECT session_id::text, device_id::text, type, executor_id::text, executor_seq FROM hub.central_route"
        " WHERE operation_id = %s",
        operation,
    )
    assert rows == [(session, scene.device.id, "github.commit", scene.executor.id, SEQ)]
    # the same request again answers the same executor and writes nothing
    assert scene.route(operation, session)["executor_id"] == scene.executor.id
    assert len(ops.desk.rows("SELECT id FROM hub.central_route WHERE operation_id = %s", operation)) == 1
    # an executor that no longer serves the session: a new route to the next one
    other = UUID(new_id())
    scene.candidates = [other]
    assert scene.route(operation, session)["executor_id"] == str(other)
    assert len(ops.desk.rows("SELECT id FROM hub.central_route WHERE operation_id = %s", operation)) == 2
    # nobody serves the session now: the device registers without hand-over
    scene.candidates = []
    assert scene.route(new_id(), session) == {"executor_id": None, "seq": None, "channel": None}
    # a type without a credential is never handed over
    scene.candidates = [UUID(scene.executor.id)]
    assert scene.route(new_id(), session, "task.set_title") == {"executor_id": None, "seq": None, "channel": None}
    # the same operation ID for another type is a conflict
    response = scene.post(scene.device, ROUTE, {"operation_id": operation, "session_id": session, "type": "mail.find"})
    assert (response.status_code, response.json()["error"]) == (409, "id_conflict")


def test_only_the_session_device_that_hands_over_asks_for_a_route(scene: Scene, ops: Ops) -> None:
    _task, session = ops.session()
    body = {"operation_id": new_id(), "session_id": session, "type": "github.commit"}
    assert scene.post(scene.executor, ROUTE, body).status_code == 403  # not the session's device
    unknown = scene.post(scene.device, ROUTE, {**body, "session_id": new_id()})
    assert unknown.status_code == 404
    scene.announce(scene.device)  # a runner that does not hand over
    assert scene.post(scene.device, ROUTE, body).status_code == 403


def test_a_device_of_an_organization_asks_for_no_route(scene: Scene, ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "is_platform_device", lambda _connection, _device: False)
    _task, session = ops.session()
    body = {"operation_id": new_id(), "session_id": session, "type": "github.commit"}
    assert scene.post(scene.device, ROUTE, body).status_code == 403


# -- the pre-check --------------------------------------------------------------------------------------------------


def test_the_pre_check_request_reaches_the_executor(scene: Scene, ops: Ops, published: MemoryPublisher) -> None:
    _task, session = ops.session()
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
    _task, session = ops.session()
    operation = new_id()
    scene.route(operation, session)
    assert scene.peek(scene.executor, operation, "params") == {"pending": True}
    # a pre-check answer before the request came, and a peek of it, have nothing to answer
    assert scene.answer(operation, "check", **scene.sealed()).status_code == 404
    assert scene.post(scene.device, PEEK, {"operation_id": operation, "kind": "check"}).status_code == 404


def test_a_pre_check_request_must_fit_its_route(scene: Scene, ops: Ops) -> None:
    _task, session = ops.session()
    operation = new_id()
    # no route: nothing to send
    assert scene.request(operation, session).status_code == 404
    scene.route(operation, session)
    wrong_key = {"device": new_id(), "seq": SEQ, "sealed": b64u(80)}
    refused = [
        [scene.item(operation, session, keys=[wrong_key])],
        [scene.item(operation, session, keys=[{**wrong_key, "device": scene.executor.id, "seq": SEQ + 1}])],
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
    bad_key = scene.item(operation, session, keys=[{"device": scene.executor.id, "seq": SEQ, "sealed": "B" * 43}])
    response = scene.raw(scene.device, CHECKS, {"operation_id": operation, "items": [bad_key]})
    assert response.json()["error"] == "params_invalid"
    assert scene.record(operation) == []
    assert RELAY.held() == 0
    # only the device the route named sends it
    other = scene.post(scene.executor, CHECKS, {"operation_id": operation, "items": [scene.item(operation, session)]})
    assert other.status_code == 404


def test_the_bound_of_a_value_is_its_encoded_text(scene: Scene, ops: Ops) -> None:
    """A value of exactly the bound as it travels passes, also with 192 KiB of plaintext; one character more is
    refused with the reason that names the chunked form."""
    _task, session = ops.session()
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
    assert response.json()["detail"] == {"pointers": ["/items/0/content"], "reason": "chunked_form"}
    scene.answer(operation, "check", sealed=at_bound, sig=b64u(64))
    assert scene.peek(scene.device, operation, "check")["sealed"] == at_bound
    response = scene.raw(
        scene.executor, ANSWER, {"operation_id": operation, "kind": "check", "sealed": above, "sig": b64u(64)}
    )
    assert response.status_code == 400
    assert response.json()["detail"] == {"pointers": ["/sealed"], "reason": "chunked_form"}


def test_the_pre_check_answer_reaches_the_session_device(scene: Scene, ops: Ops, published: MemoryPublisher) -> None:
    _task, session = ops.session()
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
    _task, session = ops.session()
    operation = new_id()
    scene.route(operation, session)
    scene.request(operation, session)
    scene.present = False  # offline, or its certificate is gone, before it answered
    assert scene.peek(scene.device, operation, "check") == {"lost": "check_lost"}


def test_a_restart_of_the_hub_loses_what_the_relay_held(scene: Scene, ops: Ops) -> None:
    _task, session = ops.session()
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
    _task, session = ops.session()
    operation = new_id()
    scene.route(operation, session)
    scene.request(operation, session)
    scene.answer(operation, "check", **scene.sealed())
    body = ops.request(session, "github.commit", operation=operation, dedupe=f"ended-{operation}")
    assert ops.register(body).json()["executor_id"] == scene.executor.id
    result, gitstate = scene.sealed(), scene.sealed()
    scene.answer(operation, "gitstate", **gitstate)
    scene.answer(operation, "result", **result)
    assert RELAY.held() == 4
    ops.step(operation, "expired", error_code="timeout")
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
    scene.present = False
    assert scene.peek(scene.device, operation, "result") == {"lost": "result_lost"}


def test_an_operation_that_was_not_handed_over_has_no_transfers(scene: Scene, ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session, "github.commit", dedupe="not-handed")  # routed, but no route of the protocol
    ops.register(body)
    operation = body["operation_id"]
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
    ops.step(operation, "expired", error_code="timeout")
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
    ops.step(operation, "expired", error_code="timeout")
    scene.redeliver(scene.device, operation)
    scene.answer(operation, "result_gone")
    assert scene.peek(scene.device, operation, "result") == {"gone": True}
    assert scene.peek(scene.device, operation, "gitstate") == {"gone": True}


def test_a_redelivery_nobody_answers_is_gone_after_30_minutes(scene: Scene, ops: Ops) -> None:
    operation, _session = scene.handed()
    ops.step(operation, "expired", error_code="timeout")
    scene.redeliver(scene.device, operation)
    ops.hub.clock.advance(transfers.GONE_AFTER.total_seconds() - 1)
    assert scene.peek(scene.device, operation, "result") == {"pending": True}
    ops.hub.clock.advance(1)
    assert scene.peek(scene.device, operation, "result") == {"gone": True}


def test_a_moved_session_takes_its_result_on_the_new_device(scene: Scene, ops: Ops) -> None:
    operation, session = scene.handed()
    scene.answer(operation, "result", **scene.sealed())
    ops.step(operation, "expired", error_code="timeout")
    newer, _ = ops.fleet.platform_device()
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
    ops.step(operation, "expired", error_code="timeout")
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
