"""U-RUN-subagents (the owner's order of 2026-12-15): the parent's device follows the hub's next attempt of a subagent
a device refused for lack of capacity (`agent_runner.subagents.retries`), and the parent learns why it waits or failed.
"""

from __future__ import annotations

import asyncio
from typing import Any

from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.operations.extensions import OperationContext
from agent_runner.sessions import events
from agent_runner.subagents import remote, retries

from ..reconcile.rig import Rig
from ..sessions.kit import desired as main_desired
from ..settle import until
from .kit import Book, SKit, knows_retry, run
from .test_remote import CHILD_ORDER, _instruct, listed, routed, setup, state

REFUSED = {"code": "capacity_exhausted", "detail": "disk"}
"""The reason of a child this device refused for lack of disk space (`_refused_child`)."""


async def _refused_child(found: SKit) -> tuple[str, str, str]:
    """A parent of this device whose child this device refused for capacity at its start: `(parent, child, request)`."""
    parent = await found.parent()
    child = uuid7()
    vms = found.ops.kit.vms  # the session service's fake VMs (`FakeVms`, also `session_env.vms`)

    def refuse_the_child() -> None:
        # only the child's own placement is refused: the journal of the parent's request finds the parent's VM through
        # the same fake (`ops.vm`, a placement without a session), which must still answer
        refused = vms.calls[-1]["session_id"] == child
        vms.error = RunnerError("capacity_exhausted", "disk") if refused else None

    vms.on_ensure = refuse_the_child
    op = await found.subagent(parent, child=child)
    vms.on_ensure = None
    vms.error = None
    assert any(call["session_id"] == child for call in vms.calls)  # the child's placement was asked for, and refused
    stored = await found.stored(child)
    assert (stored.state, stored.failure_reason, stored.ready_at) == ("failed", "capacity_exhausted", None)
    # its end within `store.RECENT_S` on the store's clock: `store.children`, the children the controller's tick
    # watches, compares `ended_at` with the database's `now()`, not with the controller's wall clock
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET ended_at = now() WHERE id = %s", (child,))
    return parent, child, op.id


async def _answer(found: SKit, parent: str, child: str) -> dict[str, Any]:
    """The result of the parent's `get_subagent_result` of `child`: `found.read` returns the whole answer the guest
    received (`{"status": "ok", "result": ...}`), as the other subagent tests read it."""
    answer = await found.read(parent, {"session_id": child})
    assert answer["status"] == "ok", answer
    result: dict[str, Any] = answer["result"]
    return result


def _attempt(child: str, first: str, parent: str, request: str, attempt_state: str = "requested") -> dict[str, Any]:
    item = listed(child, parent, attempt_state)
    return {**item, "retry_of": first, "operation_id": request, "reason": "capacity_exhausted"}


def test_the_runner_announces_that_it_follows_the_attempts() -> None:
    from agent_runner.sync.ws import FEATURES  # noqa: PLC0415 - the announcement of the live channel

    assert retries.FEATURE in FEATURES


def test_a_refused_child_waits_for_the_hubs_decision_and_fails_when_no_attempt_follows(rig: Rig) -> None:
    """No clock of the device: the refused child waits while the hub has not listed its decision; listed without an
    attempt (no other device can take it) its end counts, pinged once, answered with the reason."""

    async def body(env: Any) -> None:
        found = await setup(env)
        await knows_retry(found)
        parent, child, _request = await _refused_child(found)
        state(found, refused_children=[])  # a hub that decides, which has not received the refusal yet
        found.advance(3600)
        await found.tick()
        assert found.pinged == []  # no end ping while the hub's decision is not here
        waiting = await _answer(found, parent, child)
        # the refusal's detail (`disk`, `runner.session.failure_detail`) is part of the reason (`retries.reason_of`)
        assert (waiting["state"], waiting["reason"]) == ("requested", REFUSED)
        # undecided: the cause promises no retry (Review 2 of #1310)
        assert waiting["cause"] == retries.CAUSE_UNDECIDED.format(what="disk space", code="capacity_exhausted, disk")
        assert "tries it again" not in waiting["cause"]
        state(found, refused_children=[{"session_id": child}])  # no attempt follows
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child]
        failed = await _answer(found, parent, child)
        assert (failed["state"], failed["reason"]) == ("failed", REFUSED)
        assert failed["cause"].startswith("The subagent could not start")
        assert failed["cause"].endswith(retries.CAUSE_ALONE)

    run(rig, body)


def test_the_hubs_decision_is_kept_after_it_is_no_longer_listed_and_a_restart(rig: Rig) -> None:
    """The hub lists a decision while the parent lives: kept with the session once first seen, so after the entry
    disappeared and after a restart of the daemon (its memory of pings gone) the child stays failed with its reason -
    never `requested` again."""

    async def body(env: Any) -> None:
        found = await setup(env)
        await knows_retry(found)
        parent, child, _request = await _refused_child(found)
        state(found, refused_children=[{"session_id": child}])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        assert (await found.stored(child)).retry_decided == retries.NONE
        state(found, refused_children=[])  # the hub lists it no more
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child]
        failed = await _answer(found, parent, child)
        assert failed["state"] == "failed"
        assert failed["cause"].endswith(retries.CAUSE_ALONE)
        found.controller.notified.clear()  # a restart: the daemon's memory is gone, the store keeps the decision
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child, child]  # the same stable ping, once more
        assert (await _answer(found, parent, child))["state"] == "failed"

    run(rig, body)


def test_an_older_hub_decides_nothing_so_the_end_counts_at_once(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        await knows_retry(found)
        parent, child, _request = await _refused_child(found)
        state(found)  # no `refused_children`
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child]
        failed = await _answer(found, parent, child)
        assert failed["state"] == "failed"
        assert not failed["cause"].endswith(retries.CAUSE_ALONE)

    run(rig, body)


def test_an_older_guest_gets_its_answer_without_the_new_fields(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _request = await _refused_child(found)
        state(found)
        answer = await _answer(found, parent, child)
        assert answer["state"] == "failed"
        assert "reason" not in answer
        assert "cause" not in answer

    run(rig, body)


def test_the_parent_follows_the_attempt_with_the_first_childs_id(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        await knows_retry(found)
        parent, child, request = await _refused_child(found)
        attempt = uuid7()
        wanted = [main_desired(1, session_id=parent, state="working")]
        decided = [{"session_id": child, "attempt_id": attempt}]
        # listed, not recorded yet: the refused child waits and is not pinged
        state(found, remote_children=[_attempt(attempt, child, parent, request)], refused_children=decided)
        await found.tick()
        assert found.pinged == []
        assert (await _answer(found, parent, child))["state"] == "requested"
        await found.controller.reconcile(wanted, Book())
        async with env.pool.connection() as conn:
            row = await remote.get(conn, attempt)
            assert await retries.current(conn, child) == attempt
        assert row is not None
        assert (await found.stored(child)).retry_decided == retries.ATTEMPT  # kept once first seen
        assert (row.parent_id, row.operation_id) == (parent, request)
        # the attempt waits for a device: the parent learns why, under the ID it holds
        waiting = await _answer(found, parent, child)
        assert (waiting["session_id"], waiting["state"]) == (child, "requested")
        assert waiting["reason"] == {"code": "capacity_exhausted"}
        # the refused child's end is never pinged once an attempt is listed
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == []
        # an instruction with the first child's ID goes to the attempt through the hub
        state(found, remote_children=[_attempt(attempt, child, parent, request, "working")], refused_children=decided)
        await found.controller.reconcile(wanted, Book())
        op_id, task = await _instruct(found, parent, child)

        async def routed_once() -> bool:
            return any(item["operation_id"] == op_id for item in await routed(found))

        await until(routed_once, "the routed instruction")
        (item,) = [item for item in await routed(found) if item["operation_id"] == op_id]
        assert item["session_id"] == attempt
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(rig, body)


def test_a_stop_with_the_first_childs_id_goes_to_the_attempt(rig: Rig) -> None:
    """`Turns.stop` and its pre-check (`target_checks`): a stop that names the refused child acts on the hub's newest
    attempt, routed through the hub, and is not refused because the refused child itself has ended."""

    async def body(env: Any) -> None:
        found = await setup(env)
        await knows_retry(found)
        parent, child, request = await _refused_child(found)
        attempt = uuid7()
        wanted = [main_desired(1, session_id=parent, state="working")]
        decided = [{"session_id": child, "attempt_id": attempt}]
        state(found, remote_children=[_attempt(attempt, child, parent, request, "working")], refused_children=decided)
        await found.controller.reconcile(wanted, Book())
        op_id, task = await _instruct(found, parent, child, "subagent.stop")

        async def stop_routed() -> bool:
            return any(item["operation_id"] == op_id for item in await routed(found))

        await until(stop_routed, "the routed stop")
        (item,) = [item for item in await routed(found) if item["operation_id"] == op_id]
        assert item["session_id"] == attempt
        state(found, remote_children=[_attempt(attempt, child, parent, request, "stopping")], refused_children=decided)
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        await task
        op = await found.ops.op(op_id)
        assert op.state == "succeeded"
        assert op.result is not None
        assert op.result["state"] == "stopping"
        assert (await found.stored(child)).state == "failed"  # the refused child itself is not touched

    run(rig, body)


def test_a_request_placed_elsewhere_follows_the_attempt_of_its_refused_child(rig: Rig) -> None:
    """`Remote.start`: the hub placed the child on another device, which refused it; the hub lists the refused child
    `failed` and its attempt. While the attempt is listed but not recorded the request waits; once recorded it follows
    the attempt and answers the first child's ID when the attempt started."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        first, attempt = uuid7(), uuid7()
        sleeps: list[float] = []

        async def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if len(sleeps) == 1:
                # the next reconcile records the attempt, whose device started it meanwhile
                started = _attempt(attempt, first, parent, op_ids[0], "agent_starting")
                state(found, remote_children=[listed(first, parent, "failed"), started])
                await found.controller.remote.reconcile(found.ops.kit.session_env.desired)

        op_ids: list[str] = []
        original = found.controller.remote.start

        async def start(ctx: OperationContext, child: remote.RemoteChild) -> dict[str, Any]:  # as `Remote.start`
            op_ids.append(ctx.operation.id)
            # its device refused it: the hub lists it failed and its attempt, not recorded here yet
            waiting = _attempt(attempt, first, parent, ctx.operation.id)
            state(found, remote_children=[listed(first, parent, "failed"), waiting])
            return await original(ctx, child)

        found.controller.remote.start = start  # type: ignore[method-assign]
        found.controller.sleep = sleep
        decision = {
            "state": "accepted",
            "child_session_id": first,
            "child_elsewhere": True,
            "child_access": CHILD_ORDER,
            "child_model": {"model_id": None, "required": False},
        }
        state(found, remote_children=[listed(first, parent, "requested")])
        op = await found.subagent(parent, child=first, decision=decision)
        assert (op.state, op.result) == ("succeeded", {"session_id": first})
        assert len(sleeps) == 1  # waited once: listed, not recorded yet
        assert any(f"start_retried child_session_id={first} attempt={attempt}" in line for line in found.lines)

    run(rig, body)


def test_the_attempts_device_takes_an_instruction_that_names_the_first_child() -> None:
    desired = {
        "sessions": [{"session_id": "a", "parent_elsewhere": True, "retry_of": "first"}, {"session_id": "b"}],
    }
    assert remote.chains(desired) == {"a": "first"}
    assert remote.chains(None) == {}


def test_the_failure_reason_and_detail_are_kept_with_the_session(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        session_env = found.ops.kit.session_env
        async with session_env.transaction() as conn:
            await events.fail(
                conn,
                session_env.outbox,
                parent,
                "capacity_exhausted",
                at=session_env.at(),
                details={"step": "vm", "capacity": "disk", "cause": "The device had no disk space for its VM."},
            )
        stored = await found.stored(parent)
        assert (stored.failure_reason, stored.failure_detail) == ("capacity_exhausted", "disk")
        assert retries.cause_of("capacity_exhausted", "disk", waiting=True).startswith(
            "The device had no disk space for this subagent (capacity_exhausted, disk)"
        )
        assert retries.cause_of("agent_exited", None, waiting=False) == "The subagent failed (agent_exited)."
        # a first child that waits since its registration for another reason (rule E-92): that reason, no device room
        assert retries.cause_of("device_offline", None, waiting=True) == (
            "No eligible device can take this subagent now (device_offline); the platform starts it on another device"
            " as soon as one has room."
        )
        # a child that has its device: it waits for the hub's access decision, for no device
        assert retries.cause_of(retries.UNDECIDED, None, waiting=True) == (
            "The subagent has its device; the hub has not decided its model access yet (access_pending). It starts by"
            " itself once that is decided."
        )
        assert retries.cause_of("capacity_exhausted", "disk", waiting=True, undecided=True) == (
            "The device had no disk space for this subagent (capacity_exhausted, disk); the hub has not decided yet"
            " whether another device takes it."
        )

    run(rig, body)


def test_the_reason_of_a_waiting_child_is_passed_on_as_the_hub_named_it() -> None:
    """The device keeps no list of the hub's reasons (`retries.listed_reason`): a known text code and an unknown one
    are passed on unchanged without a log line, and the cause sentence follows only the code; an absent field is no
    decision and logs nothing; a field that is present but no text - an integer, and an explicit `null` - is logged as
    a missing decision and passed on as none."""
    lines: list[str] = []
    assert retries.listed_reason({"reason": "capacity_exhausted"}, "child", lines.append) == "capacity_exhausted"
    assert retries.cause_of("capacity_exhausted", None, waiting=True) == retries.CAUSE_WAITING.format(
        what="room", code="capacity_exhausted"
    )
    assert retries.listed_reason({"reason": "never_heard_of"}, "child", lines.append) == "never_heard_of"
    assert retries.cause_of("never_heard_of", None, waiting=True) == retries.CAUSE_WAITING_DEVICE.format(
        code="never_heard_of"
    )
    assert lines == []
    assert retries.listed_reason({}, "child", lines.append) is None
    assert lines == []
    assert retries.listed_reason({"reason": 42}, "child", lines.append) is None
    assert lines == ["decision_missing field=reason child_session_id=child cause=not_text"]
    assert retries.listed_reason({"reason": None}, "other", lines.append) is None
    assert lines[1:] == ["decision_missing field=reason child_session_id=other cause=not_text"]


SHUTDOWN = {"code": "device_shutdown"}
"""The reason of a child whose start a restart of the daemon cut off (`_cut_off_child`)."""
NAMED = ["capacity_exhausted", "stalled", "device_shutdown"]
"""`retry_reasons` of a hub that also decides about a start a restart cut off."""


async def _cut_off_child(found: SKit) -> tuple[str, str, str]:
    """A parent of this device whose child ended `device_shutdown` before it started, as the reconcile of a restarted
    daemon leaves a child it finds in a start state without a start task (`controller.Subagents._interrupted`):
    `(parent, child, request)`. The row is the one of `_refused_child` with that reason; the restart itself is not
    played here."""
    parent, child, request = await _refused_child(found)
    async with found.env.pool.connection() as conn:
        await conn.execute(
            "UPDATE runner.session SET failure_reason = 'device_shutdown', failure_detail = NULL WHERE id = %s",
            (child,),
        )
    stored = await found.stored(child)
    assert (stored.state, stored.failure_reason, stored.ready_at) == ("failed", "device_shutdown", None)
    return parent, child, request


def test_the_runner_announces_that_it_takes_the_reasons_from_the_hub() -> None:
    from agent_runner.sync.ws import FEATURES  # noqa: PLC0415 - the announcement of the live channel

    assert retries.REASONS_FEATURE == "subagent.retry_reasons"
    assert retries.REASONS_FEATURE in FEATURES


def test_the_reasons_the_hub_decides_about_are_those_it_names_beside_the_two_known_before() -> None:
    """`retries.reasons`: without the field, and with one that is no list, the two reasons of a hub before the field;
    a list adds its texts - also a reason this runner has never heard of - and leaves out what is no text."""
    assert retries.reasons(None) == retries.RETRIED == {"capacity_exhausted", "stalled"}
    assert retries.reasons({}) == retries.RETRIED
    assert retries.reasons({"retry_reasons": "device_shutdown"}) == retries.RETRIED
    assert retries.reasons({"retry_reasons": None}) == retries.RETRIED
    assert retries.reasons({"retry_reasons": []}) == retries.RETRIED
    assert retries.reasons({"retry_reasons": ["device_shutdown", 7, None, "of_a_later_hub"]}) == {
        "capacity_exhausted",
        "stalled",
        "device_shutdown",
        "of_a_later_hub",
    }


def test_a_child_a_restart_cut_off_waits_for_the_hubs_decision_and_is_started_again(rig: Rig) -> None:
    """A hub that names `device_shutdown` decides about the child: its end is not pinged while the decision is not
    listed, the answer says `requested` with a cause that promises nothing, and once the hub lists its attempt the end
    is never pinged and the cause says that the platform starts it again."""

    async def body(env: Any) -> None:
        found = await setup(env)
        await knows_retry(found)
        parent, child, _request = await _cut_off_child(found)
        state(found, refused_children=[], retry_reasons=NAMED)  # the hub has not received the end yet
        found.advance(3600)
        await found.tick()
        assert found.pinged == []
        waiting = await _answer(found, parent, child)
        assert (waiting["state"], waiting["reason"]) == ("requested", SHUTDOWN)
        assert waiting["cause"] == retries.CAUSE_UNDECIDED_SHUTDOWN.format(code="device_shutdown")
        assert "starts it again as soon" not in waiting["cause"]
        state(found, refused_children=[{"session_id": child, "attempt_id": uuid7()}], retry_reasons=NAMED)
        await found.tick()
        assert found.pinged == []  # the attempt pings on its own
        again = await _answer(found, parent, child)
        assert (again["state"], again["reason"]) == ("requested", SHUTDOWN)
        assert again["cause"] == retries.CAUSE_WAITING_SHUTDOWN.format(code="device_shutdown")

    run(rig, body)


def test_a_child_a_restart_cut_off_fails_when_the_hub_decides_no_attempt(rig: Rig) -> None:
    """Listed without an attempt - its parent's device aside, the hub wanted it stopped, or it had worked - its end
    counts: pinged once, answered `failed` with the reason and a second sentence that names no device."""

    async def body(env: Any) -> None:
        found = await setup(env)
        await knows_retry(found)
        parent, child, _request = await _cut_off_child(found)
        state(found, refused_children=[{"session_id": child}], retry_reasons=NAMED)
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child]
        failed = await _answer(found, parent, child)
        assert (failed["state"], failed["reason"]) == ("failed", SHUTDOWN)
        assert failed["cause"] == "The subagent failed (device_shutdown)." + retries.CAUSE_ENDED
        assert retries.CAUSE_ALONE not in failed["cause"]

    run(rig, body)


def test_a_hub_that_names_no_reason_decides_nothing_about_a_start_a_restart_cut_off(rig: Rig) -> None:
    """Mixed versions: a hub before `retry_reasons` lists its decisions of refused children (`refused_children`) and
    never one of a child that ended `device_shutdown`. This runner does not wait for one: the end counts at once, as
    before, although the field of the decisions is there."""

    async def body(env: Any) -> None:
        found = await setup(env)
        await knows_retry(found)
        parent, child, _request = await _cut_off_child(found)
        state(found, refused_children=[])  # no `retry_reasons`
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child]
        failed = await _answer(found, parent, child)
        assert (failed["state"], failed["reason"]) == ("failed", SHUTDOWN)
        assert failed["cause"] == "The subagent failed (device_shutdown)."

    run(rig, body)


def test_the_causes_of_a_reason_only_the_hub_names() -> None:
    """`retries.cause_of` for the reasons beyond capacity: a start a restart cut off has its own two sentences; a
    reason of a later hub this runner has no sentence for names only the code while the hub has not decided, and never
    a device without room; the second sentence of a child the hub does not try again names another device only after
    a refusal for capacity or a withdrawn start."""
    assert retries.cause_of("device_shutdown", None, waiting=True, undecided=True) == (
        "A restart of the device's runner cut the start of this subagent off (device_shutdown); the hub has not decided"
        " yet whether the platform starts it again."
    )
    assert retries.cause_of("device_shutdown", None, waiting=True) == (
        "A restart of the device's runner cut the start of this subagent off (device_shutdown); the platform starts it"
        " again as soon as a device has room."
    )
    assert retries.cause_of("of_a_later_hub", None, waiting=True, undecided=True) == (
        "The subagent ended before it started to work (of_a_later_hub); the hub has not decided yet whether the"
        " platform starts it again."
    )
    assert retries.cause_of("device_shutdown", None, waiting=False) == "The subagent failed (device_shutdown)."
    assert retries.cause_of("device_shutdown", None, waiting=False, single=True) == (
        "The subagent failed (device_shutdown). The platform does not start it again."
    )
    assert retries.cause_of("stalled", None, waiting=False, single=True) == (
        "The subagent failed (stalled)." + retries.CAUSE_ALONE
    )
    assert retries.cause_of("capacity_exhausted", "disk", waiting=False, single=True).endswith(retries.CAUSE_ALONE)


def test_a_list_of_reasons_the_device_cannot_read_is_logged_as_a_missing_decision() -> None:
    """`retries.check_reasons` (E-76, ADR-820): an absent field and a list of texts log nothing; a field that is no
    list, and an item that is no text, are logged, and `reasons` then names what it could read."""
    lines: list[str] = []
    retries.check_reasons(None, lines.append)
    retries.check_reasons({}, lines.append)
    retries.check_reasons({"retry_reasons": []}, lines.append)
    retries.check_reasons({"retry_reasons": NAMED}, lines.append)
    assert lines == []
    retries.check_reasons({"retry_reasons": None}, lines.append)
    retries.check_reasons({"retry_reasons": "device_shutdown"}, lines.append)
    assert lines == ["decision_missing field=retry_reasons cause=not_list"] * 2
    retries.check_reasons({"retry_reasons": ["device_shutdown", 7]}, lines.append)
    assert lines[2:] == ["decision_missing field=retry_reasons cause=not_text"]
    assert retries.reasons({"retry_reasons": ["device_shutdown", 7]}) == retries.RETRIED | {"device_shutdown"}
