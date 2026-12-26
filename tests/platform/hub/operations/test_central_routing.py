"""U-HUB-operations (rule E-62, ADR-538 step P1): an accepted credential operation the hub routes to a central
executor - the stored `executor_id`, the answer (also on a repetition), the hint to the executor and who may report
the steps (03-api.md section 8.3; the routing rule itself is tested in `tests/platform/hub/central`)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.central import device_state
from agent_hub.central import store as central
from agent_hub.device.access import DeviceView
from agent_hub.device.state import StateRequest
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.operations.support import Ops


@pytest.fixture
def routed(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every operation the registration asks to route goes to the scene's other device, as to a central executor."""
    calls: list[dict[str, Any]] = []
    executor = UUID(ops.scene.other_device.id)

    def route(connection: Any, **options: Any) -> UUID | None:
        calls.append(options)
        return executor if central.needs_credential(options["operation_type"]) else None

    monkeypatch.setattr(central, "route_operation", route)
    return calls


def _platform(ops: Ops, *devices: str) -> None:
    """The scene's org devices become platform devices in `hub.device`, whose row the section reads for kind and
    features (`agent_hub.device.row`)."""
    ops.desk.execute(
        "UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = ANY(%s::uuid[])", list(devices)
    )


def _executors(monkeypatch: pytest.MonkeyPatch, *devices: str) -> None:
    """`devices` are the valid central executors, the one read the section asks (`central.executor_facts`); they
    announce no function and hold no central secret."""
    facts = {
        UUID(device): central.Executor(
            device=UUID(device),
            seq=1,
            sig=b"",
            features=frozenset(),
            current=True,
            heartbeat=None,
            kinds=frozenset(),
        )
        for device in devices
    }
    monkeypatch.setattr(central, "executor_facts", lambda _connection, _root: facts)


def _section(ops: Ops, device: str, now: datetime) -> dict[str, Any]:
    """The section `central` of the device's desired state at `now`."""
    with ops.hub.pool.connection() as connection:
        request = StateRequest(
            connection=connection,
            device_id=UUID(device),
            view=cast(DeviceView, None),  # the section reads no view
            now=now,
            config=ops.hub.config,
        )
        return dict(device_state.provide(request)["central"])


@pytest.mark.usefixtures("routed")
def test_the_desired_state_lists_routed_operations(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The executor reads the open operations routed to it, the session's device what became of its routed ones -
    open, or ended within the last hour (`agent_hub.central.device_state`)."""
    _task, session = ops.session()
    body = ops.request(session, "github.comment", dedupe="central-3")
    assert ops.register(body).json()["executor_id"] == ops.scene.other_device.id
    operation, executor, device = body["operation_id"], ops.scene.other_device.id, ops.device.id
    # the scene's org devices stand in for a platform device and a central executor
    _platform(ops, executor, device)
    _executors(monkeypatch, executor)
    now = ops.hub.clock()
    taken = _section(ops, executor, now)
    assert (taken["executor"], taken["routed"]) == (True, [])
    [row] = taken["operations"]
    assert {key: row[key] for key in ("operation_id", "session_id", "device_id", "type", "state")} == {
        "operation_id": operation,
        "session_id": session,
        "device_id": device,
        "type": "github.comment",
        "state": "accepted",
    }
    assert row["params_event_id"] == str(body["params_event"]["header"]["id"])
    seen = _section(ops, device, now)
    assert (seen["executor"], seen["operations"]) == (False, [])
    open_row = {"operation_id": operation, "executor_id": executor, "state": "accepted"}
    assert seen["routed"] == [{**open_row, "error_code": None, "result_event_id": None}]
    # given up: no longer the executor's work; the device still sees the outcome for an hour
    ops.step(operation, "expired", error_code="timeout")
    now = ops.hub.clock()
    assert _section(ops, executor, now)["operations"] == []
    assert [(item["state"], item["error_code"]) for item in _section(ops, device, now)["routed"]] == [
        ("expired", "timeout")
    ]
    assert _section(ops, device, now + timedelta(hours=1, seconds=1))["routed"] == []


@pytest.mark.usefixtures("routed")
def test_the_bound_of_routed_cuts_only_ended_operations(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """`routed` lists the open operations first: at the bound `PAGE` an ended one is cut, never a newer open one."""
    _task, session = ops.session()
    ended = ops.request(session, "github.comment", dedupe="central-bound-1")
    assert ops.register(ended).json()["executor_id"] == ops.scene.other_device.id
    ops.step(ended["operation_id"], "expired", error_code="timeout")
    newer = ops.request(session, "github.comment", dedupe="central-bound-2")
    assert ops.register(newer).json()["executor_id"] == ops.scene.other_device.id
    _platform(ops, ops.device.id)
    _executors(monkeypatch)
    now = ops.hub.clock()
    both = _section(ops, ops.device.id, now)["routed"]
    assert [(item["operation_id"], item["state"]) for item in both] == [
        (newer["operation_id"], "accepted"),
        (ended["operation_id"], "expired"),
    ]
    monkeypatch.setattr(device_state, "PAGE", 1)
    [kept] = _section(ops, ops.device.id, now)["routed"]
    assert (kept["operation_id"], kept["state"]) == (newer["operation_id"], "accepted")


@pytest.mark.usefixtures("routed")
def test_of_too_many_ended_operations_those_that_ended_first_are_listed(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ended half of `routed` is cut by the end, the order of its index (`device_state.ROUTED`), and listed by the
    decision: of three ended operations the two that ended first, the older decision first."""
    _task, session = ops.session()
    decided = [ops.request(session, "github.comment", dedupe=f"central-ended-{number}") for number in range(3)]
    for body in decided:
        ops.hub.clock.advance(1)
        assert ops.register(body).json()["executor_id"] == ops.scene.other_device.id
    first, second, third = (str(body["operation_id"]) for body in decided)
    for operation in (third, second, first):
        ops.hub.clock.advance(1)
        ops.step(operation, "expired", error_code="timeout")
    _platform(ops, ops.device.id)
    _executors(monkeypatch)
    now = ops.hub.clock()
    assert [item["operation_id"] for item in _section(ops, ops.device.id, now)["routed"]] == [first, second, third]
    monkeypatch.setattr(device_state, "PAGE", 2)
    assert [item["operation_id"] for item in _section(ops, ops.device.id, now)["routed"]] == [second, third]


def test_a_routed_operation_names_its_executor(
    ops: Ops, routed: list[dict[str, Any]], published: MemoryPublisher
) -> None:
    _task, session = ops.session()
    published.clear()
    body = ops.request(session, "github.comment", dedupe="central-1")
    response = ops.register(body)
    executor = ops.scene.other_device.id
    assert response.json() == {"state": "accepted", "executor_id": executor}, response.text
    contracts_registry().validate("api/device-operations.response.json", response.json())
    operation = body["operation_id"]
    assert ops.desk.rows("SELECT executor_id::text FROM hub.operation WHERE id = %s", operation) == [(executor,)]
    assert [str(entry.audience.id) for entry in published.items() if entry.frame == "reconcile"] == [executor]
    # the operation row names the executor, so a client accepts its `operation.result` event
    frames = [dict(entry.data) for entry in published.items() if entry.frame == "operation"]
    assert [frame["executor_id"] for frame in frames] == [executor]
    contracts_registry().validate("ws/sse/operation.json", frames[0])
    read = ops.scene.reader.browser.get(f"/v1/operations/{operation}")
    assert read.status_code == 200, read.text
    assert read.json()["operation"]["executor_id"] == executor
    assert (routed[-1]["device"], routed[-1]["operation_type"]) == (UUID(ops.device.id), "github.comment")
    # a repetition answers the same decision
    assert ops.register(body).json() == {"state": "accepted", "executor_id": executor, "replayed": True}
    # the session's device does not execute it: it may only give it up
    refused = ops.step(operation, "executing")
    assert [status for _seq, status, _error in refused] != ["ok"], refused
    assert ops.state(operation) == "accepted"
    assert [status for _seq, status, _error in ops.step(operation, "expired", error_code="timeout")] == ["ok"]
    assert ops.state(operation) == "expired"


def test_an_operation_without_credential_and_a_refusal_stay_with_the_device(
    ops: Ops, routed: list[dict[str, Any]]
) -> None:
    _task, session = ops.session()
    local = ops.request(session, "task.set_title")
    assert ops.register(local).json() == {"state": "accepted"}
    assert ops.desk.rows("SELECT executor_id FROM hub.operation WHERE id = %s", local["operation_id"]) == [(None,)]
    # only an accepted operation is routed: a duplicate is not
    first = ops.request(session, "github.comment", dedupe="central-2")
    assert ops.register(first).json()["state"] == "accepted"
    calls = len(routed)
    duplicate = ops.request(session, "github.comment", dedupe="central-2")
    assert ops.register(duplicate).json()["state"] == "duplicate"
    assert len(routed) == calls
    assert ops.desk.rows("SELECT executor_id FROM hub.operation WHERE id = %s", duplicate["operation_id"]) == [(None,)]
