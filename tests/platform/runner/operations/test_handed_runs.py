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

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.handover import runs
from agent_runner.handover.reconcile import handover_for, take_runs
from agent_runner.operations import contentfree, results
from agent_runner.operations import pipeline as pipeline_module
from agent_runner.operations.extensions import OperationContext
from agent_runner.operations.pipeline import Pipeline
from agent_runner.workvm import service as workvm_service
from agent_runner.workvm import testrun as testruns_module

from ..reconcile.rig import DEVICE, Rig, pid, seal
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
ANSWERED = {**RESULT, "tail": contentfree.ELSEWHERE}
"""The answer from the target's stored result: the hub keeps no output (owner decision of 2026-12-12)."""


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
        assert (done.state, done.result) == ("succeeded", ANSWERED)
        assert found.answers()[-1] == {"operation_id": op.id, "status": "succeeded", "result": ANSWERED}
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


def test_pipeline_for_wires_the_workspace_copy(rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Any) -> None:
        from agent_runner.contexts import env as contexts_env  # noqa: PLC0415
        from agent_runner.operations.pipeline import pipeline_for  # noqa: PLC0415
        from agent_runner.sessions.service import service_for  # noqa: PLC0415

        await setup(env)
        configure(env.context, tmp_path)
        seen: list[Any] = []

        async def copy_for(runs: Any, contexts: Any, desired: Any, **kwargs: Any) -> dict[str, Any] | None:
            seen.append((runs, contexts, desired, kwargs["params"]))
            return None

        monkeypatch.setattr(runs, "copy_for", copy_for)
        monkeypatch.setattr(workvm_service, "testruns_for", lambda _context: "runs")
        monkeypatch.setattr(contexts_env, "contexts_for", lambda _context: "contexts")
        built = pipeline_for(env.context)
        assert built is not None
        assert built.copy_for is not None
        service = service_for(env.context)
        assert service is not None
        service.env.desired = {"capacity_move": {"api": 1}}
        assert await built.copy_for(cast(Any, None), cast(Any, None), PARAMS) is None
        assert seen == [("runs", "contexts", {"capacity_move": {"api": 1}}, PARAMS)]

    run(rig, body)


def test_the_reconcile_step_takes_handed_runs_and_builds_one_handover(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.operation SET state = 'executing' WHERE id = %s", (operation,))
        monkeypatch.setattr(workvm_service, "testruns_for", lambda _context: None)
        await take_runs(
            cast(Any, SimpleNamespace)(context=context, desired={"handed_runs": [{**item, "cancel": "task_closed"}]})
        )

    run(rig, body)


def test_a_handed_run_the_hub_ended_ends_here_with_its_reason(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, ran = await handed_kit(env)
        sid = await found.session()
        cases = (
            ("expired", None, "timeout"),
            ("failed", "device_failed", "device_failed"),
            ("failed", None, "upstream_error"),
        )
        for hub, hub_code, code in cases:
            found.hub.decisions.append({"state": "accepted", "handed_to": TARGET})
            op = await found.run(sid, "test.run", PARAMS)
            assert (await found.op(op.id)).state == "accepted"  # the hub lists nothing final yet
            ended = {"operation_id": op.id, "state": hub, "error_code": hub_code, "result_event_id": None}
            found.kit.session_env.desired = {"handed_runs_out": [ended, "odd"]}
            found.pipeline._remote_refreshed.clear()
            await found.pipeline.process(op.id)
            done = await found.op(op.id)
            assert (done.state, done.error_code) == ("failed", code)
            assert done.answer is not None
            assert done.answer["error"]["message"] == pipeline_module.HUB_ENDED[hub]
            assert await outbox_of(found, op.id) == []  # the hub ended it: nothing to report
        assert ran == []

    run(rig, body)


def test_the_source_takes_exactly_the_result_the_hub_attested(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, _ran = await handed_kit(env)
        sid = await found.session()
        found.hub.decisions.append({"state": "accepted", "handed_to": TARGET})
        op = await found.run(sid, "test.run", PARAMS)
        remote_result(found, op.id, {"operation_id": op.id, "status": "succeeded", "result": RESULT}, label="r9")
        attested = pid(f"event/{env.world.orgs[ORG].label}/r9")
        ended = {"operation_id": op.id, "state": "succeeded", "error_code": None, "result_event_id": uuid7()}
        found.kit.session_env.desired = {"handed_runs_out": [ended]}
        found.pipeline._remote_refreshed.clear()
        await found.pipeline.process(op.id)  # the hub names another event: it has not arrived, the run waits
        assert (await found.op(op.id)).state == "accepted"
        found.kit.session_env.desired = {"handed_runs_out": [{**ended, "result_event_id": attested}]}
        await found.pipeline.process(op.id)
        done = await found.op(op.id)
        assert (done.state, done.result) == ("succeeded", ANSWERED)

    run(rig, body)


def test_a_result_another_device_forged_first_withholds_nothing(rig: Rig) -> None:
    """Another device of the workgroup writes a result for the handed run before the target does: both are kept (one
    row per event, migration `0080_operation_result_per_event`), and the source takes the target's."""

    async def body(env: Any) -> None:
        found, ran = await handed_kit(env)
        sid = await found.session()
        found.hub.decisions.append({"state": "accepted", "handed_to": TARGET})
        op = await found.run(sid, "test.run", PARAMS)
        org = env.world.orgs[ORG]
        lie = {"operation_id": op.id, "status": "failed", "error": {"code": "device_failed"}}
        forged = seal(org, "fdev", "operation.result", label="f1", body=lie, ref=op.id, task=TASK)
        async with env.pool.connection() as conn:  # kept first, as the inbox keeps a verified event
            kept = await results.keep(
                conn,
                operation_id=op.id,
                event_id=forged["header"]["id"],
                org_id=org.org,
                wg_id=WG,
                author_sig="A" * 43,
                sealed=forged,
            )
        assert kept
        remote_result(found, op.id, {"operation_id": op.id, "status": "succeeded", "result": RESULT}, label="r9")
        attested = pid(f"event/{org.label}/r9")
        ended = {"operation_id": op.id, "state": "succeeded", "error_code": None, "result_event_id": attested}
        found.kit.session_env.desired = {"handed_runs_out": [ended]}
        found.pipeline._remote_refreshed.clear()
        await found.pipeline.process(op.id)  # pulls the target's event behind the forged one
        rows = await env.rows("SELECT event_id::text FROM runner.operation_result WHERE operation_id = %s", op.id)
        assert sorted(row[0] for row in rows) == sorted([forged["header"]["id"], attested])
        done = await found.op(op.id)
        assert (done.state, done.result) == ("succeeded", ANSWERED)  # the attested result, not the forged one
        assert ran == []
        key = env.sync.storage_key
        async with env.pool.connection() as conn:  # the stored lookup alone, without the local row
            await conn.execute("DELETE FROM runner.operation WHERE id = %s", (op.id,))
            mine = await results.authored_outcome(conn, key, op.id, wg_id=WG, author=TARGET)
            assert mine == results.Outcome("succeeded", result=RESULT)
            first = await results.original_outcome(conn, key, op.id, wg_id=WG, tag="T" * 43)
            assert first is None  # without an author the first one received counts: the forger's does not open

    run(rig, body)


class Active:
    """The target's test runs as `handover.runs.cancel` drives them."""

    def __init__(self) -> None:
        self.cancelled: list[tuple[str, str | None]] = []

    def cancel(
        self,
        *,
        reason: str,
        session_id: str | None = None,
        task_id: str | None = None,
        operation_id: str | None = None,
    ) -> list[str]:
        assert (session_id, task_id) == (None, None)  # never every run of the session: only this operation's
        self.cancelled.append((reason, operation_id))
        return []


def test_the_target_ends_a_handed_run_whose_task_closed_or_session_ended(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, ran = await handed_kit(env, copy=None)
        env_ = found.kit.session_env
        active = Active()
        waiting, started, ended, source = uuid7(), uuid7(), uuid7(), uuid7()
        for operation in (waiting, started, ended):
            item = {"operation_id": operation, "session_id": source, "task_id": TASK, "wg_id": WG, "object_id": uuid7()}
            assert await runs.take(env_, item)
        async with env.pool.connection() as conn:
            for operation in (started, ended):
                await conn.execute("UPDATE runner.operation SET state = 'executing' WHERE id = %s", (operation,))
        for operation, reason in (
            (waiting, "task_closed"),
            (started, "session_ended"),
            (ended, "operation_ended"),
            (uuid7(), "task_closed"),
        ):
            item = {"operation_id": operation, "session_id": source, "task_id": TASK, "wg_id": WG, "object_id": uuid7()}
            assert not await runs.take(env_, {**item, "cancel": reason}, runs=lambda: active)
        # each running one ends alone, by its operation (another run of the same session goes on)
        assert active.cancelled == [("session_ended", started), ("operation_ended", ended)]
        await runs.cancel(env_, None, started, "task_closed")  # without test runs on this device: only noted
        await runs.cancel(env_, lambda: None, started, "task_closed")  # no test runs built yet: only noted

        async def refused(ctx: OperationContext) -> dict[str, Any]:
            return await testruns_module.TestRuns.execute(cast(Any, SimpleNamespace(workvms=None)), ctx)

        found.pipeline.executors["test.run"] = refused
        await found.pipeline.process(waiting)  # it waited: it never starts
        done = await found.op(waiting)
        assert (done.state, done.error_code) == ("failed", "not_found")
        assert ran == []

    run(rig, body)


def test_the_target_skips_a_run_near_the_hubs_expiry(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, _ran = await handed_kit(env, copy=None)
        env_ = found.kit.session_env
        item = {"operation_id": uuid7(), "session_id": uuid7(), "task_id": TASK, "wg_id": WG, "object_id": uuid7()}
        decided = "2026-11-21T12:00:00.000Z"
        assert not await runs.take(env_, {**item, "decided_at": decided}, hub_time="2026-11-21T12:26:00.000Z")
        assert await runs.take(env_, {**item, "decided_at": decided}, hub_time="2026-11-21T12:10:00.000Z")
        assert not runs.near_expiry(decided, None)
        assert not runs.near_expiry("yesterday", "2026-11-21T12:26:00.000Z")

    run(rig, body)
