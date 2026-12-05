"""U-RUN-operations (ADR-631 section 8): a `test.run` of a device short of room runs on a device with room.

The session's device registers it with the copy of its workspace (`workspace_copy`) and, when the hub answers
`handed_to`, never runs it: its result is the target's `operation.result`, pulled by the real inbox like every remote
result. The target records each run of `handed_runs` once and executes it through its own pipeline for the source's
session. Restarts never repeat a run. The copy itself (files, modes, the workgroup key) is tested in
`tests/platform/runner/contexts/test_handover.py` and `tests/platform/runner/workvm/test_testrun.py`.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from agent_runner.crypto.ids import uuid7
from agent_runner.handover import runs
from agent_runner.handover.reconcile import handover_for, take_runs
from agent_runner.operations.extensions import OperationContext
from agent_runner.operations.pipeline import Pipeline

from ..reconcile.rig import DEVICE, Rig, pid
from ..sessions.kit import ORG, TASK, WG
from .kit import OKit, run, setup
from .test_duplicates import remote_result
from .test_wiring import configure

PARAMS = {"kind": "unit", "command": "pytest -q", "timeout_seconds": 600}
TARGET = pid(DEVICE)
"""The device the hub hands the runs to: the author of the results the rig's hub serves."""
FORGER = "01930015-0000-7000-8000-000000000015"
COPY = {"object_id": "01930050-0000-7000-8000-000000000050", "memory_mib": 8192}
RESULT = {"run_id": "tr-0123456789ab", "state": "passed", "exit_code": 0}


async def handed_kit(env: Any, copy: dict[str, Any] | None = COPY) -> tuple[OKit, list[OperationContext]]:
    ran: list[OperationContext] = []

    async def test_run(ctx: OperationContext) -> dict[str, Any]:
        ran.append(ctx)
        return RESULT

    found = await setup(env, executors={"test.run": test_run})

    async def copy_for(_op: Any, _session: Any, _params: Any) -> dict[str, Any] | None:
        return copy

    found.pipeline.copy_for = copy_for
    return found, ran


async def outbox_of(found: OKit, operation: str) -> list[tuple[str, Any]]:
    return [
        (kind, body)
        for kind, body in await found.outbox()
        if body.get("operation_id") == operation or body.get("header", {}).get("ref") == operation
    ]


def test_a_handed_run_never_runs_here_and_answers_the_targets_result(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, ran = await handed_kit(env)
        sid = await found.session()
        found.hub.decisions.append({"state": "accepted", "handed_to": TARGET})
        op = await found.run(sid, "test.run", PARAMS)
        assert found.hub.requests[-1]["workspace_copy"] == COPY
        assert (op.state, runs.handed_to(op), op.answer) == ("accepted", TARGET, None)
        assert ran == []
        assert await found.pipeline.answer(op.id) == {"operation_id": op.id, "status": "pending"}
        await found.pipeline.process(op.id)  # still waiting: the inbox is pulled once per `REMOTE_PULL_S`
        assert (await found.op(op.id)).state == "accepted"
        assert len(found.refreshed) == 1

        async def unreachable() -> object:
            raise RuntimeError("hub")

        original = found.pipeline.refresh
        found.pipeline.refresh = unreachable
        found.pipeline._remote_refreshed.clear()
        await found.pipeline.process(op.id)  # a pull that fails is logged; the run keeps waiting
        assert any(line.startswith("runner.operations refresh_failed") for line in found.lines)
        found.pipeline.refresh = original
        remote_result(found, op.id, {"operation_id": op.id, "status": "succeeded", "result": RESULT}, label="r1")
        found.pipeline._remote_refreshed.clear()
        await found.pipeline.process(op.id)
        done = await found.op(op.id)
        assert (done.state, done.result) == ("succeeded", RESULT)
        assert found.answers()[-1] == {"operation_id": op.id, "status": "succeeded", "result": RESULT}
        assert ran == []
        assert await outbox_of(found, op.id) == []  # the target reports the run, this device nothing

    run(rig, body)


def test_only_the_device_the_run_was_handed_to_answers_for_it(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, ran = await handed_kit(env)
        sid = await found.session()
        found.hub.decisions.append({"state": "accepted", "handed_to": FORGER})
        op = await found.run(sid, "test.run", PARAMS)
        # another device of the workgroup writes a result for the run: it is not the device the hub handed it to
        remote_result(found, op.id, {"operation_id": op.id, "status": "succeeded", "result": RESULT}, label="r3")
        found.pipeline._remote_refreshed.clear()
        await found.pipeline.process(op.id)
        waiting = await found.op(op.id)
        assert (waiting.state, waiting.result, waiting.answer) == ("accepted", None, None)
        assert ran == []

    run(rig, body)


def test_a_failed_remote_result_is_the_runs_failure(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, _ran = await handed_kit(env)
        sid = await found.session()
        found.hub.decisions.append({"state": "accepted", "handed_to": TARGET})
        op = await found.run(sid, "test.run", PARAMS)
        error = {"code": "timeout", "retryable": True}
        remote_result(found, op.id, {"operation_id": op.id, "status": "failed", "error": error}, label="r2")
        found.pipeline._remote_refreshed.clear()
        await found.pipeline.process(op.id)
        done = await found.op(op.id)
        assert (done.state, done.error_code, done.retryable) == ("failed", "timeout", True)

    run(rig, body)


def test_without_handed_to_the_run_stays_local(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, ran = await handed_kit(env)
        sid = await found.session()
        op = await found.run(sid, "test.run", PARAMS)  # the hub kept it: no device with room, or the gate is off
        assert found.hub.requests[-1]["workspace_copy"] == COPY
        assert (op.state, op.result) == ("succeeded", RESULT)
        assert [ctx.operation.id for ctx in ran] == [op.id]
        kept, ran_kept = await handed_kit(env, copy=None)
        kept_op = await kept.run(sid, "test.run", PARAMS)  # this device would start the VM now: no copy at all
        assert "workspace_copy" not in kept.hub.requests[-1]
        assert [ctx.operation.id for ctx in ran_kept] == [kept_op.id]
        other = await kept.run(sid, "task.set_title", {"title": "t"})  # only a test run has a copy
        assert "workspace_copy" not in kept.hub.requests[-1]
        assert other.id

    run(rig, body)


def test_a_restart_of_the_source_keeps_waiting_and_a_lost_run_ends_failed_with_the_reason(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, ran = await handed_kit(env)
        sid = await found.session()
        found.hub.decisions.append({"state": "accepted", "handed_to": TARGET})
        op = await found.run(sid, "test.run", PARAMS)
        restarted = Pipeline(
            found.kit.session_env,
            client=env.sync.client,
            sealer=env.sync.pusher.sealer,
            executors=found.pipeline.executors,
            refresh=found.pipeline.refresh,
            sleep=env.clock.sleep,
        )
        await restarted.process(op.id)  # a restart of this runner: the run is not repeated here, it waits
        assert (await found.op(op.id)).state == "accepted"
        await found.age(op.id, runs.wait_limit(op) + 1)
        await restarted.process(op.id)
        lost = await found.op(op.id)
        assert (lost.state, lost.error_code) == ("failed", "timeout")
        assert lost.answer is not None
        assert lost.answer["error"]["message"] == runs.LOST
        assert ran == []
        kinds = [kind for kind, _body in await outbox_of(found, op.id)]
        assert kinds == ["event", "operation_transition"]  # the hub learns the end with its reason

    run(rig, body)


def test_the_target_takes_a_listed_run_once_and_runs_it_for_the_source_session(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, ran = await handed_kit(env, copy=None)
        operation, source_session = uuid7(), uuid7()
        item = {
            "operation_id": operation,
            "session_id": source_session,
            "task_id": TASK,
            "wg_id": WG,
            "object_id": COPY["object_id"],
        }
        assert await runs.take(found.kit.session_env, item)
        assert not await runs.take(found.kit.session_env, item)  # listed twice: taken once
        assert not await runs.take(found.kit.session_env, {**item, "wg_id": uuid7()})  # not this device's workgroup
        assert not await runs.take(found.kit.session_env, {**item, "task_id": 5})
        await found.pipeline.process(operation)
        await found.pipeline.process(operation)  # a second scan: nothing more
        [ctx] = ran
        assert (ctx.session.id, ctx.session.task_id, ctx.session.org_id) == (source_session, TASK, ORG)
        assert ctx.operation.checked == {runs.HANDED_IN: {"object_id": COPY["object_id"]}}
        done = await found.op(operation)
        assert (done.state, done.result) == ("succeeded", RESULT)
        assert done.answered_at is not None  # no guest waits here: the source's session reads the hub's result
        kinds = [kind for kind, _body in await outbox_of(found, operation)]
        assert kinds == ["operation_transition", "event", "operation_transition"]

    run(rig, body)


def test_a_restart_of_the_target_ends_the_run_failed_and_never_repeats_it(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, ran = await handed_kit(env, copy=None)
        operation = uuid7()
        item = {"operation_id": operation, "session_id": uuid7(), "task_id": TASK, "wg_id": WG, "object_id": uuid7()}
        assert await runs.take(found.kit.session_env, item)
        async with env.pool.connection() as conn:  # the runner stopped while the run executed
            await conn.execute("UPDATE runner.operation SET state = 'executing' WHERE id = %s", (operation,))
        await found.pipeline.process(operation)
        done = await found.op(operation)
        assert (done.state, done.error_code) == ("failed", "timeout")
        assert ran == []
        assert not await runs.take(found.kit.session_env, item)  # the hub may list it once more: never again

    run(rig, body)


def test_the_reconcile_step_takes_handed_runs_and_builds_one_handover(rig: Rig, tmp_path: Path) -> None:
    async def body(env: Any) -> None:
        await setup(env)
        context = env.context
        assert handover_for(SimpleNamespace(identity=None)) is None  # no context environment, no session service
        configure(context, tmp_path)
        (tmp_path / "contexts").mkdir()
        (tmp_path / "tmp").mkdir()
        settings = {
            "contexts_dir": tmp_path / "contexts",
            "tmp_dir": tmp_path / "tmp",
            "context_interval_seconds": 600,
            "context_cache_mib": 64,
            "context_workspace_mib": 64,
            "context_transcript_mib": 64,
            "context_wait_seconds": 180,
        }
        for name, value in settings.items():
            setattr(context.config, name, value)
        built = handover_for(context)
        assert built is not None
        assert handover_for(context) is built
        operation = uuid7()
        item = {"operation_id": operation, "session_id": uuid7(), "task_id": TASK, "wg_id": WG, "object_id": uuid7()}
        await take_runs(cast(Any, SimpleNamespace)(context=context, desired={"handed_runs": [item, "odd"]}))
        await take_runs(cast(Any, SimpleNamespace)(context=context, desired={"handed_runs": [item]}))  # known
        await take_runs(cast(Any, SimpleNamespace)(context=context, desired={"handed_runs": []}))
        async with env.pool.connection() as conn:
            row = await (
                await conn.execute("SELECT state FROM runner.operation WHERE id = %s", (operation,))
            ).fetchone()
        assert row == ("accepted",)

    run(rig, body)
