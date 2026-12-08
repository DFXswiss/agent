"""U-HUB-operations (rule E-62, ADR-538 step P1): an accepted credential operation the hub routes to a central
executor - the stored `executor_id`, the answer (also on a repetition), the hint to the executor and who may report
the steps (03-api.md section 8.3; the routing rule itself is tested in `tests/platform/hub/central`)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.central import store as central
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
