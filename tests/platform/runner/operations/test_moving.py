"""Operations of a task that moves off this device (ADR-631, `sessions.moving`): an operation that arrives while a cut
decision has closed the task's gate, or of a session that leaves with a released main session, ends `expired` before
any check or registration - the hub never knows it, the session gets a retryable answer that the task is moving. The
`workvm.request` whose start a cut withdrew ends `failed` with `device_short`."""

from __future__ import annotations

from agent_runner.operations.extensions import OperationContext, OperationFailed, known_code
from agent_runner.sessions.moving import MOVING, moves_of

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
