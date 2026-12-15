"""Test runs, end to end from a typed turn (KONZEPT E-72, ADR-636): a turn typed into a session's pane starts a test
run through the real path - the guest's journal (`prompt_accepted` of a typed turn while bob's window is paired with
`write`, then `operation.request`), the pipeline with the real pre-check of `test.run`, the hub's registration and the
real `test.run` executor (`workvm.testrun.TestRuns` on the fake Lima, job helper and guest of `kit.World`) - like a
prompt of the task; the registration and the run VM name bob."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import snapshot
from agent_runner.store.migrate import migrate
from agent_runner.terminal import attached
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.op_prechecks import PRECHECKS
from tests.platform.runner.credentials.kit import BOB

from ..operations.kit import setup
from ..operations.test_typed_turn import Typed
from ..reconcile.rig import Rig, standard_world
from .kit import World
from .test_testrun import runs_for, vm_rows

PYTEST_PASS = b"collected 1 item\n.\n==== 1 passed in 0.10s ====\n"


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    created.workspace = {"repos/o/r/test_calc.py": b"assert 1 + 1 == 2\n"}

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def test_a_typed_turn_runs_a_test_run_through_the_real_executor(world: World, runner_dsn: str) -> None:
    world.scripts["pytest -q"] = (PYTEST_PASS, "exited", 0)

    async def body(vms: WorkVms) -> tuple[Any, list[dict[str, Any]], str]:
        runs = runs_for(vms)
        async with Rig(runner_dsn).env(standard_world()) as env:
            kit = await setup(env, executors={"test.run": runs.execute}, prechecks=PRECHECKS)
            typed = Typed(kit, await kit.session(actor=None))
            with attached.writing(typed.sid, BOB):  # bob's window, paired with `write` by the hub
                await typed.typed()
                op = await typed.run(
                    "test.run", {"cpus": 4, "kind": "unit", "command": "pytest -q", "cwd": "/workspace/repos/o/r"}
                )
            return op, kit.hub.requests, typed.sid

    op, requests, sid = world.run(body)
    assert (op.state, op.actor_id) == ("succeeded", BOB), op.answer
    assert op.result is not None
    assert (op.result["state"], op.result["exit_code"]) == ("passed", 0)
    assert requests[-1]["triggered_by"] == BOB
    (vm,) = vm_rows(world)
    assert (vm["scope"], vm["state"], vm["s"], vm["t"]) == ("run", "deleted", sid, BOB)  # the run VM names bob
    assert world.started[0]["command"] == "pytest -q"
