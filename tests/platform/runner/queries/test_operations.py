"""U-RUN-queries operations: `list_operations` and `get_operation` of the own task (03-api.md sections 8.1 and 9)
through the real operation pipeline of RUN-07 (`Pipeline.wait_answer`)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.operations import records as op_records
from agent_runner.pings import note
from agent_runner.queries import elsewhere
from agent_runner.queries.tools import get_operation as get_operation_module
from agent_runner.queries.tools.list_operations import ERROR_CODES
from agent_runner.subagents import guest_features

from ..reconcile.rig import Rig
from ..sync.fakehub import SCHEMAS
from .kit import ORG, TASK, TASK_B, WG, WG_ONE, RKit, run, task_row

ROOT = Path(__file__).resolve().parents[4]


def test_the_error_codes_are_the_contract_ones() -> None:
    found = json.loads((ROOT / "contracts" / "enums" / "operation-error-codes.json").read_text())
    assert set(found["codes"]) == ERROR_CODES


async def _received(
    k: RKit, sid: str, op_type: str, *, error_code: str | None = None, params: dict[str, Any] | None = None
) -> str:
    op_id = uuid7()
    vm = await k.skit.ops.vm()
    async with k.env.pool.connection() as conn, conn.transaction():
        await op_records.insert(
            conn,
            operation_id=op_id,
            session_id=sid,
            task_id=TASK,
            wg_id=WG,
            org_id=ORG,
            vm_id=vm.id,
            pending_id=uuid7(),
            op_type=op_type,
            params=params or {},
            requested_at="2026-11-21T12:00:01.000Z",
            idempotency_key=None,
            local_error=None,
            actor_id=None,
        )
        if error_code is not None:
            await op_records.update(conn, op_id, state="failed", error_code=error_code)
    return op_id


def test_operations_of_the_own_task(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        sid = await k.session(1)
        other = await k.session(2, task=TASK_B)
        op = await k.skit.ops.run(sid, "task.set_title", {"title": "Renamed"})
        assert op.state == "succeeded"
        found = await k.ok(sid, "get_operation", {"operation_id": op.id})
        assert found == {"operation_id": op.id, "status": "succeeded", "result": {}}
        listed = (await k.ok(sid, "list_operations"))["operations"]
        assert [(o["operation_id"], o["type"], o["state"], o["error_code"]) for o in listed] == [
            (op.id, "task.set_title", "succeeded", None)
        ]
        # another task of the workgroup, and an unknown operation: not found
        assert await k.error(other, "get_operation", {"operation_id": op.id}) == "not_found"
        assert await k.error(sid, "get_operation", {"operation_id": uuid7()}) == "not_found"
        assert (await k.ok(other, "list_operations"))["operations"] == []
        for wrong in ({}, {"operation_id": "x"}, {"operation_id": op.id, "wait_seconds": 31}):
            assert await k.error(sid, "get_operation", wrong) == "params_invalid"
        assert await k.error(sid, "list_operations", {"limit": 101}) == "params_invalid"

    run(rig, body)


def test_a_running_operation_is_pending_after_the_wait(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = await _received(k, sid, "task.set_title")
        before = k.env.clock.now
        assert await k.ok(sid, "get_operation", {"operation_id": op_id, "wait_seconds": 3}) == {
            "operation_id": op_id,
            "status": "pending",
        }
        assert k.env.clock.now - before >= 3

    run(rig, body)


def _at_hub(k: RKit, op_id: str, state: str, *, code: str | None = None, event: str | None = None) -> None:
    """The hub's registration of the operation of `TASK`."""
    k.hub.tasks = [task_row(TASK)]
    row = {"id": op_id, "type": "github.comment", "state": state, "error_code": code, "result_event_id": event}
    k.hub.operations[TASK] = [row]


def _result(k: RKit, op_id: str, body: dict[str, Any], *, task: str = TASK) -> str:
    """The `operation.result` event another device wrote for the operation."""
    return k.events.add("rdev", "operation.result", {"operation_id": op_id, **body}, ref=op_id, task=task)


def test_a_step_of_an_earlier_session_on_another_device_is_read_from_the_hub(rig: Rig) -> None:
    """ADR-4685: the hub wakes the newest main session for the step of an earlier one, also on another device; the
    result is the signed event the hub registered for the operation, and only for the own task."""

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        await k.pull()  # the device began the workgroup's scope: before that a named event waits for the begin
        op_id, result = uuid7(), {"url": "https://github.example/octo-org/hello/pull/1#issuecomment-1", "comment_id": 1}
        good = _result(k, op_id, {"status": "succeeded", "result": result})
        _at_hub(k, op_id, "succeeded", event=good)
        found = await k.ok(sid, "get_operation", {"operation_id": op_id})
        assert found == {"operation_id": op_id, "status": "succeeded", "result": result}
        other = await k.session(2, task=TASK_B)
        assert await k.error(other, "get_operation", {"operation_id": op_id}) == "not_found"

        # an operation of its own each: a device keeps one result per operation and author
        op_id, failure = uuid7(), {"code": "upstream_error", "message": "GitHub did not answer.", "retryable": True}
        failed = _result(k, op_id, {"status": "failed", "error": failure})
        _at_hub(k, op_id, "failed", code="upstream_error", event=failed)
        found = await k.ok(sid, "get_operation", {"operation_id": op_id})
        assert found == {"operation_id": op_id, "status": "failed", "error": failure}

        # an event of another task, and no event: never taken for the result
        op_id = uuid7()
        foreign = _result(k, op_id, {"status": "succeeded", "result": result}, task=TASK_B)
        for event in (foreign, None):
            _at_hub(k, op_id, "succeeded", event=event)
            assert await k.error(sid, "get_operation", {"operation_id": op_id}) == "unavailable"

        # a failure whose named event is not there, as after its 14 days (ADR-3022): the code and that details miss
        op_id = uuid7()
        _at_hub(k, op_id, "failed", code="upstream_error", event=uuid7())
        found = await k.ok(sid, "get_operation", {"operation_id": op_id})
        error = {"code": "upstream_error", "message": elsewhere.NO_DETAILS}
        assert found == {"operation_id": op_id, "status": "failed", "error": error}

    run(rig, body)


def test_a_step_that_ended_without_a_result_names_the_reason_of_the_hub(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = uuid7()
        _at_hub(k, op_id, "expired", code="timeout")
        error = {"code": "timeout", "message": elsewhere.UNREPORTED}
        found = await k.ok(sid, "get_operation", {"operation_id": op_id})
        assert found == {"operation_id": op_id, "status": "failed", "error": error}
        _at_hub(k, op_id, "failed", code="device_failed")
        found = await k.ok(sid, "get_operation", {"operation_id": op_id})
        assert (found["status"], found["error"]["code"]) == ("failed", "device_failed")
        _at_hub(k, op_id, "denied", code="rights_denied")
        found = await k.ok(sid, "get_operation", {"operation_id": op_id})
        assert (found["status"], found["error"]["code"]) == ("denied", "rights_denied")
        k.hub.unreachable = True
        assert await k.error(sid, "get_operation", {"operation_id": op_id}) == "unavailable"

    run(rig, body)


def test_a_repeated_step_of_another_device_is_refused_for_good(rig: Rig) -> None:
    """A duplicate did nothing and never gets a result: the answer says so and where to look, not to try again."""

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = uuid7()
        _at_hub(k, op_id, "duplicate")
        answer = await k.read(sid, "get_operation", {"operation_id": op_id, "wait_seconds": 25})
        assert answer["error"] == {"error": "not_found", "message": elsewhere.DUPLICATE.message}
        assert len(k.hub.queries) == 1  # final: no wait for a change
        assert "again" not in elsewhere.DUPLICATE.message

    run(rig, body)


def test_a_step_that_runs_on_another_device_is_pending_after_the_wait(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = uuid7()
        _at_hub(k, op_id, "executing")
        before = k.env.clock.now
        pending = {"operation_id": op_id, "status": "pending"}
        assert await k.ok(sid, "get_operation", {"operation_id": op_id, "wait_seconds": 25}) == pending
        assert k.env.clock.now - before >= 25
        assert len(k.hub.queries) == 4  # at once and every ten seconds, the last time at the end of the wait

    run(rig, body)


def test_an_end_the_hub_set_replaces_the_running_operation_of_this_device(rig: Rig) -> None:
    """ADR-4685: the hub ended the operation for want of a report. The session reads that end at once instead of
    `pending`, for its own operation and for one of another session of its task; what the hub decided at the
    registration is no end, since this device hears it itself."""

    async def body(k: RKit) -> None:
        first = await k.session(1)
        second = await k.session(2, depth=1, parent=first)
        op_id = await _received(k, first, "github.comment")
        pending = {"operation_id": op_id, "status": "pending"}
        _at_hub(k, op_id, "executing")
        assert await k.ok(second, "get_operation", {"operation_id": op_id}) == pending
        for state, code in (("duplicate", None), ("denied", "rights_denied"), ("rejected", "params_invalid")):
            _at_hub(k, op_id, state, code=code)
            assert await k.ok(first, "get_operation", {"operation_id": op_id}) == pending
        _at_hub(k, op_id, "expired", code="timeout")
        ended = {
            "operation_id": op_id,
            "status": "failed",
            "error": {"code": "timeout", "message": elsewhere.UNREPORTED},
        }
        for session in (second, first):
            assert await k.ok(session, "get_operation", {"operation_id": op_id}) == ended
        k.hub.unreachable = True
        assert await k.ok(first, "get_operation", {"operation_id": op_id}) == pending

    run(rig, body)


@pytest.mark.parametrize("at_hub", ["executing", "expired", "succeeded"])
def test_an_operation_that_ends_while_the_hub_is_asked_is_answered_from_this_device(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, at_hub: str
) -> None:
    """The operation runs when this device looks first and ends here before the hub has answered: the session reads the
    whole result of this device, whatever the hub said, and reads the same again."""

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        await k.pull()  # the device began the workgroup's scope, so the hub's named event is read without a wait for it
        op_id = await _received(k, sid, "github.comment")
        result = {"comment_id": 1, "url": "https://x.example/1"}
        final = {"operation_id": op_id, "status": "succeeded", "result": result}
        hub_answer = elsewhere.ended

        async def ended(call: Any, op: Any) -> dict[str, Any] | None:
            found = await hub_answer(call, op)
            async with k.env.pool.connection() as conn:
                await op_records.update(conn, op.id, state="succeeded", answer=final)
            return found

        monkeypatch.setattr(elsewhere, "ended", ended)
        other = {"status": "succeeded", "result": {**result, "comment_id": 2}}
        event = _result(k, op_id, other) if at_hub == "succeeded" else None
        _at_hub(k, op_id, at_hub, code="timeout" if at_hub == "expired" else None, event=event)
        for _ in range(2):
            assert await k.ok(sid, "get_operation", {"operation_id": op_id}) == final

    run(rig, body)


def test_a_repeated_step_of_this_device_is_answered_by_its_first_one(rig: Rig) -> None:
    """A duplicate this device holds is never `not_found`: it is `pending` while the first operation runs and has its
    outcome afterwards, and the hub is not asked."""

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        first = await _received(k, sid, "github.comment")
        again = await _received(k, sid, "github.comment")
        async with k.env.pool.connection() as conn:
            await op_records.update(conn, first, dedupe_tag="the same request")
            await op_records.update(conn, again, state="duplicate", duplicate_of=first, dedupe_tag="the same request")
        _at_hub(k, again, "duplicate")
        found = await k.ok(sid, "get_operation", {"operation_id": again})
        assert found == {"operation_id": again, "status": "pending", "duplicate_of": first}
        result = {"comment_id": 1, "url": "https://x.example/1"}
        async with k.env.pool.connection() as conn:
            answer = {"operation_id": first, "status": "succeeded", "result": result}
            await op_records.update(conn, first, state="succeeded", answer=answer, result=result)
        found = await k.ok(sid, "get_operation", {"operation_id": again})
        assert (found["operation_id"], found["status"], found["duplicate_of"]) == (again, "duplicate", first)
        assert found["result"]["comment_id"] == 1
        assert k.hub.queries == []

    run(rig, body)


def test_a_hub_that_answers_no_task_or_another_workgroup_gives_no_operation(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = uuid7()
        _at_hub(k, op_id, "expired", code="timeout")
        k.hub.tasks = [task_row(TASK, WG_ONE)]
        assert await k.error(sid, "get_operation", {"operation_id": op_id}) == "not_found"
        k.hub.raw[f"/v1/device/tasks/{TASK}"] = (200, {"task": task_row(TASK_B), "operations": []})
        assert await k.error(sid, "get_operation", {"operation_id": op_id}) == "unavailable"

    run(rig, body)


def test_a_pending_answer_tells_a_main_session_that_it_is_woken(rig: Rig) -> None:
    """`pings.note`: a main session that asks for its own pending operation learns that it gets a prompt when the
    operation is final; not for an operation of another session of its task (that session gets the notice), not for a
    duplicate whose original still runs (no notice of its own), not for an operation of the class `ask`, not for a
    subagent (never woken), not for a guest without the change WAKE-NOTE, and never on a final answer."""

    async def body(k: RKit) -> None:
        main = await k.session(1)
        child = await k.session(2, depth=1, parent=main)
        op_id = await _received(k, main, "task.set_title")
        asked = await _received(k, main, "human.question")
        own = await _received(k, child, "task.set_title")
        done = await _received(k, main, "task.set_title")
        duplicate = await _received(k, main, "task.set_title")
        async with k.env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.golden SET guest_version = '0.33.0', guest_changes = %s", (["WAKE-NOTE"],)
            )
            await op_records.update(conn, done, answer={"operation_id": done, "status": "succeeded", "result": {}})
            await op_records.update(conn, duplicate, state="duplicate", duplicate_of=op_id)
        assert await k.ok(main, "get_operation", {"operation_id": own}) == {"operation_id": own, "status": "pending"}
        assert await k.ok(main, "get_operation", {"operation_id": duplicate}) == {
            "operation_id": duplicate,
            "status": "pending",
            "duplicate_of": op_id,
        }
        woken = {"operation_id": op_id, "status": "pending", "wake": note.NOTES[note.OPERATION]}
        assert await k.ok(main, "get_operation", {"operation_id": op_id}) == woken
        assert not SCHEMAS.errors("mcp/tools/get_operation.output.json", woken)
        assert await k.ok(main, "get_operation", {"operation_id": asked}) == {
            "operation_id": asked,
            "status": "pending",
        }
        assert await k.ok(child, "get_operation", {"operation_id": own}) == {"operation_id": own, "status": "pending"}
        assert "wake" not in await k.ok(main, "get_operation", {"operation_id": done})
        async with k.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.golden SET guest_changes = %s", ([],))
        assert await k.ok(main, "get_operation", {"operation_id": op_id}) == {
            "operation_id": op_id,
            "status": "pending",
        }

    run(rig, body)


def test_a_pending_instruction_names_what_its_subagent_waits_for(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-4686, KONZEPT E-106: `pending` alone read as work while the subagent stood still. The answer about the
    subagent itself (`controller.Subagents.view`) is scripted here; its own tests are in `runner/subagents`."""

    async def body(k: RKit) -> None:
        main = await k.session(1)
        child = await k.session(2, depth=1, parent=main)
        op_id = await _received(k, main, "subagent.instruct", params={"session_id": child, "prompt": "Go on."})
        renamed = await _received(k, main, "task.set_title", params={"title": "Renamed"})
        stands: dict[str, Any] = {}
        asked: list[tuple[str, str]] = []

        async def view(caller: Any, child_id: str) -> dict[str, Any] | None:
            asked.append((caller.id, child_id))
            return dict(stands) or None

        monkeypatch.setattr(k.skit.controller, "view", view)

        async def knows(*changes: str) -> None:
            async with k.env.pool.connection() as conn:
                await conn.execute("UPDATE runner.golden SET guest_changes = %s", (list(changes),))

        bare = {"operation_id": op_id, "status": "pending"}
        waits = {**bare, "waiting": {"reason": "subagent_waits", "message": "It waits."}}
        waiting, reason = guest_features.WAITING.name, guest_features.SUBAGENT_WAITS.name
        await knows(waiting, reason)
        for state, cause, expected in (
            ("idle", "It waits.", waits),
            ("requested", "It waits.", waits),
            ("idle", None, bare),  # it rests, or this guest reads no cause
            ("working", None, bare),
            ("unknown", "Nothing is known.", bare),  # claims neither work nor a wait
        ):
            stands.clear()
            stands.update({"session_id": child, "state": state}, **({} if cause is None else {"cause": cause}))
            assert await k.ok(main, "get_operation", {"operation_id": op_id}) == expected
        assert set(asked) == {(main, child)}
        stands.clear()  # no subagent of the caller
        assert await k.ok(main, "get_operation", {"operation_id": op_id}) == bare
        stands.update({"session_id": child, "state": "idle", "cause": "It waits."})
        asked.clear()
        assert await k.ok(main, "get_operation", {"operation_id": renamed}) == {**bare, "operation_id": renamed}
        assert await k.ok(child, "get_operation", {"operation_id": op_id}) == bare  # another session's instruction
        assert asked == []
        for changes in ((waiting,), ()):  # a guest that does not know the reason, or no `waiting` at all
            await knows(*changes)
            assert await k.ok(main, "get_operation", {"operation_id": op_id}) == bare

    run(rig, body)


def test_list_operations_newest_first_with_contract_values_only(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        sid = await k.session(1)
        first = await _received(k, sid, "task.set_title", error_code="weird_code")
        await _received(k, sid, "Not A Type")
        second = await _received(k, sid, "github.comment", error_code="timeout")
        listed = (await k.ok(sid, "list_operations", {"limit": 10}))["operations"]
        assert [(o["operation_id"], o["error_code"]) for o in listed] == [(second, "timeout"), (first, None)]
        assert (await k.ok(sid, "list_operations", {"limit": 1}))["operations"][0]["operation_id"] == second

    run(rig, body)


def test_a_guest_before_hot_33_reads_repo_read_only_as_repo_not_accessible(rig: Rig) -> None:
    """HOT-33 (`subagents.guest_features.FORKS`): the guest's contracts of 0.7.0 know no `repo_read_only`."""

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = await _received(k, sid, "github.create_branch", error_code="repo_read_only")
        error = {"code": "repo_read_only", "message": "The GitHub account may only read the repository."}
        async with k.env.pool.connection() as conn:
            answer = {"operation_id": op_id, "status": "rejected", "error": error}
            await op_records.update(conn, op_id, answer=answer)
        assert (await k.ok(sid, "get_operation", {"operation_id": op_id}))["error"] == error
        assert (await k.ok(sid, "list_operations"))["operations"][0]["error_code"] == "repo_read_only"
        async with k.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.golden SET guest_version = '0.7.0'")
        older = {**error, "code": "repo_not_accessible"}
        assert (await k.ok(sid, "get_operation", {"operation_id": op_id}))["error"] == older
        assert (await k.ok(sid, "list_operations"))["operations"][0]["error_code"] == "repo_not_accessible"

    run(rig, body)


def test_a_guest_without_adr_631_reads_device_short_as_upstream_error(rig: Rig) -> None:
    """ADR-631 (`subagents.guest_features.MOVES`): the start a cut withdrew ends `device_short`, which a guest without
    the change refuses; it reads `upstream_error` with the same message, a guest with the change the code itself."""

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = await _received(k, sid, "workvm.request", error_code="device_short")
        error = {"code": "device_short", "message": "The task moves to an execution device with room."}
        async with k.env.pool.connection() as conn:
            answer = {"operation_id": op_id, "status": "failed", "error": error}
            await op_records.update(conn, op_id, answer=answer)
        found: list[object] = []
        for version, changes in (("0.33.0", []), ("0.33.0", ["ADR-631", "HOST-BRIDGE"]), ("0.7.0", [])):
            async with k.env.pool.connection() as conn:
                await conn.execute(
                    "UPDATE runner.golden SET guest_version = %s, guest_changes = %s", (version, changes)
                )
            found.append((await k.ok(sid, "get_operation", {"operation_id": op_id}))["error"])
            found.append((await k.ok(sid, "list_operations"))["operations"][0]["error_code"])
        older = {**error, "code": "upstream_error"}
        assert found == [older, "upstream_error", error, "device_short", older, "upstream_error"]

    run(rig, body)


def test_the_older_forms_of_device_short() -> None:
    """`without_move_codes`, `older_answer` and `code_for` name `device_short` `upstream_error` and leave the rest."""
    failed = {"operation_id": "x", "status": "failed", "error": {"code": "device_short", "message": "m"}}
    older = {**failed, "error": {"code": "upstream_error", "message": "m"}}
    assert guest_features.without_move_codes(failed) == older
    assert guest_features.older_answer(failed) == older
    other = {"operation_id": "x", "status": "failed", "error": {"code": "timeout"}}
    assert guest_features.without_move_codes(other) == other
    assert guest_features.without_move_codes({"status": "pending"}) == {"status": "pending"}
    assert [
        guest_features.code_for(code, forks=forks, moves=moves)
        for code, forks, moves in (
            ("device_short", True, True),
            ("device_short", True, False),
            ("repo_read_only", False, True),
            ("repo_read_only", True, False),
            (None, False, False),
        )
    ] == ["device_short", "upstream_error", "repo_not_accessible", "repo_read_only", None]


def test_get_operation_without_a_pipeline_is_unavailable(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_operation_module, "pipeline_for", lambda _context: None)

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        answer = await k.read(sid, "get_operation", {"operation_id": uuid7()})
        assert answer["error"] == {
            "error": "unavailable",
            "message": "Operations are not available on this device right now.",
        }

    run(rig, body)


def test_a_guest_without_the_host_bridge_reads_host_offline_as_upstream_error(rig: Rig) -> None:
    """ADR-904 stage S4a (`subagents.guest_features.HOSTS`): a guest without the change knows no `host_offline`; it
    reads `upstream_error` with the same message, a guest with the change the code itself."""

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = await _received(k, sid, "host.exec", error_code="host_offline")
        error = {"code": "host_offline", "message": "The owner's laptop bridge is not connected (last seen never)."}
        async with k.env.pool.connection() as conn:
            answer = {"operation_id": op_id, "status": "failed", "error": error}
            await op_records.update(conn, op_id, answer=answer)
        found: list[object] = []
        for changes in (["ADR-631"], ["ADR-631", "HOST-BRIDGE"]):
            async with k.env.pool.connection() as conn:
                await conn.execute("UPDATE runner.golden SET guest_version = '0.70.0', guest_changes = %s", (changes,))
            found.append((await k.ok(sid, "get_operation", {"operation_id": op_id}))["error"])
            found.append((await k.ok(sid, "list_operations"))["operations"][0]["error_code"])
        older = {**error, "code": "upstream_error"}
        assert found == [older, "upstream_error", error, "host_offline"]

    run(rig, body)


def test_a_guest_without_adr_983_reads_label_forbidden_as_params_invalid(rig: Rig) -> None:
    """ADR-983 (`subagents.guest_features.LABELS`): a guest without the change knows no `label_forbidden`; it reads
    `params_invalid` in `get_operation` and `list_operations`, a guest with the change the code itself."""

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = await _received(k, sid, "github.update_pull_request", error_code="label_forbidden")
        error = {"code": "label_forbidden", "message": "Leave ci out of the labels."}
        async with k.env.pool.connection() as conn:
            answer = {"operation_id": op_id, "status": "failed", "error": error}
            await op_records.update(conn, op_id, answer=answer)
        found: list[object] = []
        for changes in (["ADR-631", "HOST-BRIDGE"], ["ADR-631", "HOST-BRIDGE", "ADR-983"]):
            async with k.env.pool.connection() as conn:
                await conn.execute("UPDATE runner.golden SET guest_version = '0.70.0', guest_changes = %s", (changes,))
            found.append((await k.ok(sid, "get_operation", {"operation_id": op_id}))["error"])
            found.append((await k.ok(sid, "list_operations"))["operations"][0]["error_code"])
        older = {**error, "code": "params_invalid"}
        assert found == [older, "params_invalid", error, "label_forbidden"]

    run(rig, body)


def test_a_guest_without_runner_outdated_reads_it_as_params_invalid(rig: Rig) -> None:
    """RUNNER-OUTDATED (`subagents.guest_features.OUTDATED`): a guest with every other change but without this one
    knows no `runner_outdated`; it reads `params_invalid` with the same message in `get_operation` and
    `list_operations`, a guest with the change the code itself."""

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = await _received(k, sid, "github.update_pull_request", error_code="runner_outdated")
        error = {"code": "runner_outdated", "message": "The hub refused this github.update_pull_request."}
        async with k.env.pool.connection() as conn:
            answer = {"operation_id": op_id, "status": "rejected", "error": error}
            await op_records.update(conn, op_id, answer=answer)
        others = ["ADR-631", "HOST-BRIDGE", "ADR-983", "ADR-1145", "MERGE-RELEASE-BASE"]
        found: list[object] = []
        for changes in (others, [*others, "RUNNER-OUTDATED"]):
            async with k.env.pool.connection() as conn:
                await conn.execute("UPDATE runner.golden SET guest_version = '0.70.0', guest_changes = %s", (changes,))
            found.append((await k.ok(sid, "get_operation", {"operation_id": op_id}))["error"])
            found.append((await k.ok(sid, "list_operations"))["operations"][0]["error_code"])
        older = {**error, "code": "params_invalid"}
        assert found == [older, "params_invalid", error, "runner_outdated"]

    run(rig, body)


def test_a_guest_without_runner_outdated_reads_a_merge_refusal_as_rights_denied(rig: Rig) -> None:
    """A `github.merge` the hub refused `runner_outdated` (no `merge_release`): a guest without RUNNER-OUTDATED reads
    `rights_denied`, the code of the same refusal before (`guest_features.OUTDATED_FALLBACKS`), in `get_operation` and
    `list_operations`; a guest with the change the code itself."""

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = await _received(k, sid, "github.merge", error_code="runner_outdated")
        error = {"code": "runner_outdated", "message": "The hub refused this github.merge."}
        async with k.env.pool.connection() as conn:
            answer = {"operation_id": op_id, "status": "rejected", "error": error}
            await op_records.update(conn, op_id, answer=answer)
        others = ["ADR-631", "HOST-BRIDGE", "ADR-983", "ADR-1145", "MERGE-RELEASE-BASE"]
        found: list[object] = []
        for changes in (others, [*others, "RUNNER-OUTDATED"]):
            async with k.env.pool.connection() as conn:
                await conn.execute("UPDATE runner.golden SET guest_version = '0.70.0', guest_changes = %s", (changes,))
            found.append((await k.ok(sid, "get_operation", {"operation_id": op_id}))["error"])
            found.append((await k.ok(sid, "list_operations"))["operations"][0]["error_code"])
        older = {**error, "code": "rights_denied"}
        assert found == [older, "rights_denied", error, "runner_outdated"]

    run(rig, body)


def test_the_older_forms_of_runner_outdated_follow_the_operation_type() -> None:
    refused = {"operation_id": "x", "status": "rejected", "error": {"code": "runner_outdated", "message": "m"}}
    merge = guest_features.without_outdated_codes(refused, "github.merge")
    assert merge["error"] == {"code": "rights_denied", "message": "m"}
    comment = guest_features.without_outdated_codes(refused, "github.comment")
    assert comment["error"] == {"code": "params_invalid", "message": "m"}
    assert guest_features.without_outdated_codes(refused)["error"]["code"] == "params_invalid"
    assert guest_features.outdated_code("timeout", "github.merge") == "timeout"
    assert [
        guest_features.code_for("runner_outdated", forks=True, moves=True, outdated=False, op_type=op_type)
        for op_type in ("github.merge", "github.update_issue", None)
    ] == ["rights_denied", "params_invalid", "params_invalid"]


def test_an_answer_names_runner_outdated_only_to_a_guest_with_the_change(monkeypatch: pytest.MonkeyPatch) -> None:
    """`answer_for` maps `runner_outdated` exactly when the guest lacks `OUTDATED`, whatever its other gates."""
    refused = {"operation_id": "x", "status": "rejected", "error": {"code": "runner_outdated", "message": "m"}}

    def guest(outdated: bool) -> Any:
        async def current_guest(db_or_conn: Any, vm_id: str | None, version: Any = None) -> bool:
            return outdated or version is not guest_features.OUTDATED

        return current_guest

    monkeypatch.setattr(guest_features, "current_guest", guest(True))
    assert asyncio.run(guest_features.answer_for(None, "vm", refused)) == refused
    monkeypatch.setattr(guest_features, "current_guest", guest(False))
    older = asyncio.run(guest_features.answer_for(None, "vm", refused))
    assert older == {**refused, "error": {"code": "params_invalid", "message": "m"}}
    merge = asyncio.run(guest_features.answer_for(None, "vm", refused, "github.merge"))
    assert merge == {**refused, "error": {"code": "rights_denied", "message": "m"}}
    assert guest_features.without_outdated_codes({"status": "pending"}) == {"status": "pending"}
    assert guest_features.outdated_code(None) is None


def test_a_guest_without_merge_release_base_reads_it_as_rights_denied(rig: Rig) -> None:
    """`subagents.guest_features.RELEASES`: a guest without the change MERGE-RELEASE-BASE knows no
    `merge_release_base`; it reads `rights_denied` with the same message in `get_operation` and `list_operations`, a
    guest with the change the code itself."""

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = await _received(k, sid, "github.merge", error_code="merge_release_base")
        error = {"code": "merge_release_base", "message": "A person merges releases."}
        async with k.env.pool.connection() as conn:
            answer = {"operation_id": op_id, "status": "failed", "error": error}
            await op_records.update(conn, op_id, answer=answer)
        found: list[object] = []
        known = ["ADR-631", "HOST-BRIDGE", "ADR-983"]
        for changes in (known, [*known, "MERGE-RELEASE-BASE"]):
            async with k.env.pool.connection() as conn:
                await conn.execute("UPDATE runner.golden SET guest_version = '0.70.0', guest_changes = %s", (changes,))
            found.append((await k.ok(sid, "get_operation", {"operation_id": op_id}))["error"])
            found.append((await k.ok(sid, "list_operations"))["operations"][0]["error_code"])
        older = {**error, "code": "rights_denied"}
        assert found == [older, "rights_denied", error, "merge_release_base"]

    run(rig, body)


def test_the_older_forms_of_merge_release_base() -> None:
    """`without_release_codes`, `release_code` and `code_for` name `merge_release_base` `rights_denied` for a guest
    without `RELEASES` and leave everything else."""
    failed = {"operation_id": "x", "status": "failed", "error": {"code": "merge_release_base", "message": "m"}}
    assert guest_features.without_release_codes(failed) == {
        **failed,
        "error": {"code": "rights_denied", "message": "m"},
    }
    assert guest_features.without_release_codes({"status": "pending"}) == {"status": "pending"}
    assert guest_features.release_code(None) is None
    assert guest_features.release_code("merge_outdated") == "merge_outdated"
    assert [
        guest_features.code_for("merge_release_base", forks=True, moves=True, releases=releases)
        for releases in (True, False)
    ] == ["merge_release_base", "rights_denied"]
    assert guest_features.RELEASES.name == "MERGE-RELEASE-BASE"


def test_a_guest_without_params_lost_reads_it_as_upstream_error(rig: Rig) -> None:
    """`subagents.guest_features.LOST`: a guest without the change PARAMS-LOST knows no `params_lost` (a hand-over the
    hub could not route, ADR-538 section 4b); it reads `upstream_error` with the same message in `get_operation` and
    `list_operations`, a guest with the change the code itself."""

    async def body(k: RKit) -> None:
        sid = await k.session(1)
        op_id = await _received(k, sid, "github.commit", error_code="params_lost")
        error = {"code": "params_lost", "message": "Nothing was done; ask again."}
        async with k.env.pool.connection() as conn:
            answer = {"operation_id": op_id, "status": "rejected", "error": error}
            await op_records.update(conn, op_id, answer=answer)
        found: list[object] = []
        others = ["ADR-631", "HOST-BRIDGE", "ADR-983", "ADR-1145", "MERGE-RELEASE-BASE", "RUNNER-OUTDATED"]
        for changes in (others, [*others, "PARAMS-LOST"]):
            async with k.env.pool.connection() as conn:
                await conn.execute("UPDATE runner.golden SET guest_version = '0.70.0', guest_changes = %s", (changes,))
            found.append((await k.ok(sid, "get_operation", {"operation_id": op_id}))["error"])
            found.append((await k.ok(sid, "list_operations"))["operations"][0]["error_code"])
        older = {**error, "code": "upstream_error"}
        assert found == [older, "upstream_error", error, "params_lost"]

    run(rig, body)


def test_the_older_forms_of_params_lost() -> None:
    """`without_lost_codes`, `lost_code` and `code_for` name `params_lost` `upstream_error` for a guest without `LOST`
    and leave everything else."""
    refused = {"operation_id": "x", "status": "rejected", "error": {"code": "params_lost", "message": "m"}}
    older = {**refused, "error": {"code": "upstream_error", "message": "m"}}
    assert guest_features.without_lost_codes(refused) == older
    assert guest_features.without_lost_codes({"status": "pending"}) == {"status": "pending"}
    assert guest_features.lost_code(None) is None
    assert guest_features.lost_code("timeout") == "timeout"
    assert [guest_features.code_for("params_lost", forks=True, moves=True, lost=lost) for lost in (True, False)] == [
        "params_lost",
        "upstream_error",
    ]
    assert guest_features.LOST.name == "PARAMS-LOST"


def test_the_older_forms_of_host_offline() -> None:
    """`without_host_codes` and `code_for` name `host_offline` `upstream_error` and leave the rest."""
    failed = {"operation_id": "x", "status": "failed", "error": {"code": "host_offline", "message": "m"}}
    assert guest_features.without_host_codes(failed) == {**failed, "error": {"code": "upstream_error", "message": "m"}}
    assert guest_features.without_host_codes({"status": "pending"}) == {"status": "pending"}
    assert guest_features.host_code(None) is None
    assert [
        guest_features.code_for("host_offline", forks=True, moves=True, hosts=hosts) for hosts in (True, False)
    ] == ["host_offline", "upstream_error"]


def test_an_answer_takes_every_older_form_its_guest_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    """`answer_for` applies each older form exactly when the guest lacks its gate: a guest with every gate gets the
    answer as it is, one without any gets every older form (here: `host_offline` as `upstream_error`)."""
    failed = {"operation_id": "x", "status": "failed", "error": {"code": "host_offline", "message": "m"}}

    def guest(current: bool) -> Any:
        async def current_guest(db_or_conn: Any, vm_id: str | None, version: Any = None) -> bool:
            return current

        return current_guest

    monkeypatch.setattr(guest_features, "current_guest", guest(True))
    assert asyncio.run(guest_features.answer_for(None, "vm", failed)) == failed
    monkeypatch.setattr(guest_features, "current_guest", guest(False))
    older = asyncio.run(guest_features.answer_for(None, "vm", failed))
    assert older == {**failed, "error": {"code": "upstream_error", "message": "m"}}
