"""Operations of a task that moves off this device (ADR-631, `sessions.moving`): an operation that arrives while a cut
decision has closed the task's gate, or of a session that leaves with a released main session, ends `expired` before
any check or registration - the hub never knows it, the session gets a retryable answer that the task is moving. The
`workvm.request` whose start a cut withdrew ends `failed` with `device_short`."""

from __future__ import annotations

from agent_runner.operations.extensions import OperationContext, OperationFailed, known_code
from agent_runner.sessions.moving import ATTRIBUTE, MOVING, mark, moves_of

from ..reconcile.rig import Env, Rig
from ..sessions.kit import TASK
from .kit import run, setup


def test_an_operation_that_arrives_while_the_gate_is_closed_ends_unregistered_and_retryable(rig: Rig) -> None:
    async def body(env: Env) -> None:
        k = await setup(env)
        sid = await k.session()
        moves = moves_of(env.context)
        moves.gated.add(TASK)
        op = await k.run(sid, "task.set_title", {"title": "x"})
        moves.gated.clear()
        assert op.id in moves.refused
        assert (op.state, op.error_code, op.retryable, op.registration) == ("expired", "upstream_error", True, None)
        assert op.answer == {
            "operation_id": op.id,
            "status": "failed",
            "error": {"code": "upstream_error", "message": MOVING, "retryable": True},
        }
        kinds = [kind for kind, _body in await k.outbox()]
        assert "operation_transition" not in kinds
        assert "event" not in kinds
        assert k.hub.requests == []

    run(rig, body)


def test_an_operation_of_a_leaving_session_ends_unregistered_and_one_of_another_session_goes_on(rig: Rig) -> None:
    async def body(env: Env) -> None:
        k = await setup(env, executors={"task.set_title": lambda _ctx: _ok()})
        leaving, other = await k.session(1), await k.session(2)
        moves_of(env.context).leaving[leaving] = TASK
        refused = await k.run(leaving, "task.set_title", {"title": "x"})
        allowed = await k.run(other, "task.set_title", {"title": "y"})
        assert (refused.state, allowed.state) == ("expired", "succeeded")

    run(rig, body)


def test_an_operation_recorded_before_the_gate_closed_is_refused_when_the_pipeline_takes_it_up(rig: Rig) -> None:
    """Review of d7cb9950, finding 3: an operation recorded while the task was open but taken up by the pipeline after
    a cut decision closed the gate (or its session leaves) ends unregistered as well, and a cut does not count it; once
    the gate is open again, the next one goes on."""

    async def body(env: Env) -> None:
        k = await setup(env, executors={"task.set_title": lambda _ctx: _ok()})
        sid = await k.session()
        moves = moves_of(env.context)
        op_id = await k.request(sid, "task.set_title", {"title": "x"})
        assert op_id not in moves.refused  # recorded while the task was open
        moves.gated.add(TASK)
        await k.pipeline.process(op_id)
        moves.gated.clear()
        op = await k.op(op_id)
        assert (op.state, op.registration, op_id in moves.refused) == ("expired", None, True)
        moves.leaving[sid] = TASK
        left = await k.request(sid, "task.set_title", {"title": "y"})
        moves.leaving.clear()  # refused when recorded already; the pipeline ends it the same way
        await k.pipeline.process(left)
        assert (await k.op(left)).state == "expired"
        assert (await k.run(sid, "task.set_title", {"title": "z"})).state == "succeeded"

    run(rig, body)


def test_after_a_restart_an_operation_of_a_session_released_here_is_still_not_registered(rig: Rig) -> None:
    """Review 1 of 2c620db0: the journal's refusal lives in memory only. The operation of a main session released here
    (`stopping` with its mark) is recorded, the daemon restarts (`Moves` empty), then the pipeline takes it up: it
    reads the mark from the store and ends it unregistered. A session stopping for another reason (no mark) is
    registered and runs as before."""

    async def body(env: Env) -> None:
        k = await setup(env, executors={"task.set_title": lambda _ctx: _ok()})
        released, stopped = await k.session(1), await k.session(2)
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.session SET state = 'stopping' WHERE id = ANY(%s::uuid[])", ([released, stopped],)
            )
            await mark(conn, released, TASK)
        refused = await k.request(released, "task.set_title", {"title": "x"})
        other = await k.request(stopped, "task.set_title", {"title": "y"})
        delattr(env.context, ATTRIBUTE)  # the daemon restarts: memory is gone, the store stays
        await k.pipeline.process(refused)
        await k.pipeline.process(other)
        op = await k.op(refused)
        assert (op.state, op.registration, op.answer is not None) == ("expired", None, True)
        assert op.id in moves_of(env.context).refused
        assert (await k.op(other)).state == "succeeded"
        assert k.hub.requests != []  # only the other one was registered

    run(rig, body)


def test_a_withdrawn_start_fails_its_workvm_request_with_device_short(rig: Rig) -> None:
    async def body(env: Env) -> None:
        async def withdrawn(_ctx: OperationContext) -> dict[str, object]:
            raise OperationFailed("device_short", message="moved")

        k = await setup(env, executors={"workvm.request": withdrawn})
        sid = await k.session()
        op = await k.run(sid, "workvm.request", {})
        assert (op.state, op.error_code, op.retryable) == ("failed", "device_short", False)
        assert known_code("device_short") == "device_short"

    run(rig, body)


async def _ok() -> dict[str, object]:
    return {}
