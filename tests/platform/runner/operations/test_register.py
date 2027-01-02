"""U-RUN-operations: registration at the hub - retries with backoff while the hub is unreachable, 10 min expiry,
final refusals, decisions outside the contract, the stored body and the wait for a workgroup key (03-api.md section
8.3, 05-runner.md section 12 step 5, 03-api.md section 12)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from agent_runner.operations import register
from agent_runner.operations.register import Decision, parse_decision, plain_type
from agent_runner.sessions.desired import Program
from agent_runner.vm.named import NamedVm, NewVm

from ..reconcile.rig import Rig
from .kit import ok, run, setup

OP = "01930009-0000-7000-8000-000000000001"
NAMED = {
    "agent_program": "codex-app-server",
    "program": {
        "model_id": "second-model",
        "models_allowed": [{"model_id": "second-model", "context_window": 272_000}],
        "permitted_kinds": [],
        "disabled_tools": ["shell"],
    },
}
"""`child_program` of a registration answer (ADR-1027)."""


async def ready(env: Any) -> Any:
    found = await setup(env, executors={"task.set_title": ok})
    return found, await found.session()


def test_an_unreachable_hub_is_retried_with_backoff_and_the_same_body(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, sid = await ready(env)
        kit_.hub.unreachable = 2
        kit_.hub.refusals[:] = [(503, {"error": "unavailable"}), (429, {"error": "rate_limited"})]
        start = len(env.clock.sleeps)
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        assert op.state == "succeeded"
        assert env.clock.sleeps[start : start + 4] == [1.0, 2.0, 4.0, 8.0]
        # the hub saw three attempts (two refusals, one decision) with byte-identical bodies
        assert len(kit_.hub.requests) == 3
        assert kit_.hub.requests[0] == kit_.hub.requests[1] == kit_.hub.requests[2] == op.registration
        assert sum("register_retry" in line for line in kit_.lines) == 4

    run(rig, body)


def test_a_replayed_decision_is_accepted(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, sid = await ready(env)
        kit_.hub.decisions.append({"state": "accepted", "replayed": True})
        assert (await kit_.run(sid, "task.set_title", {"title": "x"})).state == "succeeded"

    run(rig, body)


def test_decisions_outside_the_contract_are_retried(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, sid = await ready(env)
        kit_.hub.raw[:] = [{"state": "maybe"}, {"state": "accepted", "child_session_id": "x"}]
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        assert op.state == "succeeded"
        assert sum("reason=decision_invalid" in line for line in kit_.lines) == 2

    run(rig, body)


def test_a_refusal_with_a_code_of_a_newer_hub_ends_the_operation_at_once(rig: Rig) -> None:
    """The incident of 2026-12-14: a hub with ADR-983 refused the runners without it with `label_forbidden`, a code
    their parser did not know; they retried the answer as invalid until every `github.update_pull_request` expired as
    `hub_unreachable` ten minutes later. The refusal is the hub's decision: it ends the operation with the first
    answer."""

    async def body(env: Any) -> None:
        kit_, sid = await ready(env)
        kit_.hub.raw[:] = [{"state": "rejected", "error_code": "code_of_a_newer_hub"}]
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        assert (op.state, op.error_code) == ("rejected", "upstream_error")
        assert len(kit_.hub.requests) == 1
        assert not any("decision_invalid" in line for line in kit_.lines)

    run(rig, body)


def test_ten_minutes_without_a_decision_expire_the_operation(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, sid = await ready(env)
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        await kit_.age(op_id, 590)
        kit_.hub.unreachable = 1000
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert (op.state, op.error_code, op.retryable) == ("expired", "hub_unreachable", True)
        error = {"code": "hub_unreachable", "message": "The hub could not be reached.", "retryable": True}
        assert op.answer == {"operation_id": op_id, "status": "failed", "error": error}
        assert kit_.answers() == [op.answer]
        assert kit_.notified == [op_id]  # the MCP call had returned `pending` long ago
        # the registration was sent (the hub may know it): the error event and the `expired` transition
        items = await kit_.outbox()
        assert [kind for kind, _ in items] == ["event", "operation_transition"]
        assert items[0][1]["body"] == {"operation_id": op_id, "status": "expired", "error": error}
        assert items[1][1]["state"] == "expired"
        assert items[1][1]["error_code"] == "hub_unreachable"
        assert items[1][1]["result_event_id"] == items[0][1]["header"]["id"]
        assert kit_.hub.requests == []
        assert 9.0 <= sum(env.clock.sleeps) <= 11.0

    run(rig, body)


def test_an_operation_older_than_the_expiry_gets_one_attempt(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, sid = await ready(env)
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        await kit_.age(op_id, 700)
        kit_.hub.unreachable = 1
        await kit_.pipeline.process(op_id)
        assert (await kit_.op(op_id)).state == "expired"
        assert env.clock.sleeps == []

    run(rig, body)


VM_TO_MAKE = {
    "id": "vm-0000abcd",
    "create": {"cpus": 8, "memory_mib": 16384, "disk_gib": 120, "image": "session"},
}


@pytest.mark.parametrize(
    ("status", "error", "code"), [(403, "forbidden", "rights_denied"), (400, "request_invalid", "upstream_error")]
)
def test_a_final_refusal_fails_the_operation(rig: Rig, status: int, error: str, code: str) -> None:
    async def body(env: Any) -> None:
        kit_, sid = await ready(env)
        kit_.hub.refusals.append((status, {"error": error}))
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        assert (op.state, op.error_code, op.retryable) == ("failed", code, False)
        assert op.answer == {
            "operation_id": op.id,
            "status": "failed",
            "error": {"code": code, "message": "The hub refused the registration."},
        }
        assert await kit_.outbox() == []

    run(rig, body)


class LateKey:
    """A sealer without a workgroup key for the first `misses` attempts."""

    def __init__(self, sealer: Any, misses: int) -> None:
        self.sealer = sealer
        self.misses = misses

    async def seal(self, conn: Any, draft: Mapping[str, Any], *, min_epoch: int = 1) -> dict[str, object] | None:
        if self.misses:
            self.misses -= 1
            return None
        found: dict[str, object] | None = await self.sealer.seal(conn, draft, min_epoch=min_epoch)
        return found


def test_registration_waits_for_the_workgroup_key(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, sid = await ready(env)
        kit_.pipeline.sealer = LateKey(env.sync.pusher.sealer, 2)
        start = len(env.clock.sleeps)
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        assert op.state == "succeeded"
        assert env.clock.sleeps[start : start + 2] == [2.0, 2.0]
        assert sum("waiting_for_key" in line for line in kit_.lines) == 2

    run(rig, body)


def test_without_a_workgroup_key_the_operation_expires(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, sid = await ready(env)
        kit_.pipeline.sealer = LateKey(env.sync.pusher.sealer, 1000)
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        await kit_.age(op_id, 597)
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert (op.state, op.registration) == ("expired", None)
        assert kit_.hub.requests == []

    run(rig, body)


def test_an_unknown_type_with_a_well_formed_name_is_sent_as_is() -> None:
    assert plain_type("github.delete_repo") == "github.delete_repo"
    assert plain_type("Bad Type") == "invalid.type"
    assert plain_type("a." + "b" * 70) == "invalid.type"
    assert plain_type("nodot") == "invalid.type"


UUID = "01930005-0000-7000-8000-000000000001"
BOOKED = {"booking_id": UUID, "ends_at": "2026-12-15T10:00:00.000Z", "minimum_hours": 24, "holder_seq": 1}


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"state": "accepted"}, Decision("accepted")),
        (
            {"state": "accepted", "child_session_id": UUID, "replayed": False},
            Decision("accepted", child_session_id=UUID),
        ),
        (
            {"state": "duplicate", "duplicate_of": UUID, "original": {"state": "executing"}},
            Decision("duplicate", duplicate_of=UUID, original_state="executing"),
        ),
        (
            {"state": "duplicate", "duplicate_of": UUID, "original": {"state": "succeeded", "result_event_id": UUID}},
            Decision("duplicate", duplicate_of=UUID, original_state="succeeded", original_result_event_id=UUID),
        ),
        ({"state": "denied", "error_code": "limit_exceeded"}, Decision("denied", error_code="limit_exceeded")),
        ({"state": "rejected", "error_code": "params_invalid"}, Decision("rejected", error_code="params_invalid")),
        # a code of a newer hub this runner does not know: still the hub's refusal (the incident of 2026-12-14)
        ({"state": "rejected", "error_code": "code_of_a_newer_hub"}, Decision("rejected", error_code="upstream_error")),
        ({"state": "denied", "error_code": "code_of_a_newer_hub"}, Decision("denied", error_code="upstream_error")),
        # ADR-1106: the booking order of mac.request and of the holder's mac.release
        (
            {"state": "accepted", "mac_booking": BOOKED},
            Decision("accepted", mac_booking=BOOKED),
        ),
        (
            {"state": "accepted", "mac_booking": {"booking_id": UUID}},
            Decision("accepted", mac_booking={"booking_id": UUID}),
        ),
        # rule E-110: the VM of the child, one that exists and one to make; the former size beside it is read past
        (
            {"state": "accepted", "child_session_id": UUID, "child_vm": {"id": "vm-0000abcd", "create": None}},
            Decision("accepted", child_session_id=UUID, child_vm=NamedVm("vm-0000abcd")),
        ),
        (
            {"state": "accepted", "child_session_id": UUID, "child_vm": VM_TO_MAKE, "child_vm_cpus": 16},
            Decision("accepted", child_session_id=UUID, child_vm=NamedVm("vm-0000abcd", NewVm(8, 16384, 120))),
        ),
        (
            {"state": "accepted", "child_session_id": UUID, "child_vm": None, "child_vm_cpus": 8},
            Decision("accepted", child_session_id=UUID),
        ),
        # ADR-1027: the agent program of a child this device starts, with the hub's decision for it
        (
            {"state": "accepted", "child_session_id": UUID, "child_program": NAMED},
            Decision(
                "accepted",
                child_session_id=UUID,
                child_program=(
                    "codex-app-server",
                    Program("second-model", (("second-model", 272_000),), (), ("shell",)),
                ),
            ),
        ),
    ],
)
def test_decisions_are_parsed(data: dict[str, Any], expected: Decision) -> None:
    assert parse_decision(data) == expected


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"state": "maybe"},
        {"state": "accepted", "replayed": "yes"},
        {"state": "accepted", "extra": 1},
        {"state": "accepted", "error_code": "x"},
        {"state": "accepted", "child_session_id": "nope"},
        {"state": "duplicate", "duplicate_of": UUID},
        {"state": "duplicate", "duplicate_of": UUID, "original": {"state": "executing"}, "error_code": "x"},
        {"state": "duplicate", "duplicate_of": UUID, "original": {"state": "gone"}},
        {"state": "duplicate", "duplicate_of": UUID, "original": {"state": "executing", "x": 1}},
        {"state": "duplicate", "duplicate_of": 7, "original": {"state": "executing"}},
        {"state": "duplicate", "duplicate_of": UUID, "original": {"state": "succeeded", "result_event_id": 1}},
        {"state": "denied"},
        {"state": "denied", "error_code": "Bad"},
        {"state": "denied", "error_code": 7},
        {"state": "rejected", "error_code": "x" * 65},
        {"state": "rejected", "error_code": "x", "duplicate_of": UUID},
        {"state": "accepted", "mac_booking": "x"},
        {"state": "accepted", "mac_booking": {"booking_id": 1}},
        {"state": "accepted", "mac_booking": {"booking_id": "nope"}},
        {"state": "accepted", "mac_booking": {**BOOKED, "more": 1}},
        {"state": "accepted", "mac_booking": {**BOOKED, "ends_at": 1}},
        {"state": "accepted", "mac_booking": {**BOOKED, "ends_at": "tomorrow"}},
        {"state": "accepted", "mac_booking": {**BOOKED, "minimum_hours": 23}},
        {"state": "accepted", "mac_booking": {**BOOKED, "minimum_hours": True}},
        {"state": "accepted", "mac_booking": {key: value for key, value in BOOKED.items() if key != "holder_seq"}},
        {"state": "accepted", "mac_booking": {**BOOKED, "holder_seq": 0}},
        {"state": "accepted", "mac_booking": {**BOOKED, "holder_seq": True}},
        {"state": "accepted", "child_vm_cpus": 4},  # only with the child
        {"state": "accepted", "child_session_id": UUID, "child_vm_cpus": 3},  # no size of any class
        {"state": "accepted", "child_session_id": UUID, "child_vm_cpus": True},
        {"state": "accepted", "child_session_id": UUID, "child_vm_cpus": "4"},
        {"state": "accepted", "child_vm": VM_TO_MAKE},  # only with the child
        {"state": "accepted", "child_session_id": UUID, "child_elsewhere": True, "child_vm": VM_TO_MAKE},  # not here
        {"state": "accepted", "child_session_id": UUID, "child_vm": "vm-0000abcd"},
        {"state": "accepted", "child_session_id": UUID, "child_vm": {**VM_TO_MAKE, "more": 1}},
        {"state": "accepted", "child_program": NAMED},  # only with the child
        {"state": "accepted", "child_session_id": UUID, "child_elsewhere": True, "child_program": NAMED},  # not here
        {"state": "accepted", "child_session_id": UUID, "child_program": "codex-app-server"},
        {"state": "accepted", "child_session_id": UUID, "child_program": {**NAMED, "program": None}},
        {"state": "accepted", "child_session_id": UUID, "child_program": {**NAMED, "agent_program": "other"}},
        {"state": "accepted", "child_session_id": UUID, "child_program": {**NAMED, "more": 1}},
    ],
)
def test_decisions_outside_the_contract_are_refused(data: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"uuid|decision|sessions|vm"):
        parse_decision(data)


def test_refused_is_its_own_decision_state() -> None:
    assert register.REFUSED not in register.STATES


def test_the_hub_books_macs_only_with_its_section() -> None:
    """ADR-1106: the runner names the duration of a mac.request only towards a hub whose desired state carries
    `mac_bookings` (the switch `mac_booking` is on there)."""
    assert register.hub_books_macs({"mac_bookings": []})
    assert not register.hub_books_macs({"mac_bookings": None})
    assert not register.hub_books_macs({})
    assert not register.hub_books_macs(None)


def test_a_stored_registration_is_sent_again_after_a_restart(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, sid = await ready(env)
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        found = await kit_.pipeline._checks(await kit_.op(op_id))
        assert found is not None
        op, error, checked = found
        prepared = await kit_.pipeline._prepare(op, env.clock() + 600, error, checked)
        assert prepared is not None
        assert prepared.registration is not None
        assert prepared.state == "received"
        await kit_.pipeline.process(op_id)  # the daemon restarted between storing and sending
        (sent,) = kit_.hub.requests
        assert sent == prepared.registration
        assert (await kit_.op(op_id)).state == "succeeded"

    run(rig, body)
