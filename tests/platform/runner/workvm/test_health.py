"""HOT-45: the health of the running work VMs (`WorkVms.health_pass`, `heard`, `unheard`): a VM whose control channel
has not answered for two minutes raises the alarm once (log line, `Deps.alert`, metric), an answer ends it, and the
teardown of a silent VM does not wait for calls that time out."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_runner.store.migrate import migrate
from agent_runner.workvm import manager
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import UNRESPONSIVE_SECONDS, WorkVms
from agent_runner.workvm.records import WorkVm

from .kit import World, session


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path) -> World:
    assert migrate(runner_dsn).status == "applied"
    return World(dsn=runner_dsn, tmp=tmp_path)


def test_a_silent_vm_raises_the_alarm_once_and_an_answer_ends_it(world: World) -> None:
    alerts: list[tuple[str, int]] = []

    async def body(vms: WorkVms) -> list[Any]:
        async def alert(vm: WorkVm, seconds: int) -> None:
            alerts.append((vm.id, seconds))

        vms.deps.alert = alert
        vm = await vms.obtain(session(), scope="task", size="standard")
        states: list[Any] = []
        await vms.health_pass()  # it answers
        states.append((vms.unresponsive(), (await vms.slot_state()).unresponsive))
        world.helper_fail["list"] = ShellResult(124, b"", False)
        for _ in range(5):  # silent for 0, 30, ..., 120 seconds
            await vms.health_pass()
            states.append(vms.unresponsive())
            world.now += timedelta(seconds=30)
        states.append((await vms.slot_state()).unresponsive)
        del world.helper_fail["list"]
        await vms.health_pass()
        states.append(vms.unresponsive())
        states.append(vm.id)
        return states

    *states, vm_id = world.run(body)
    assert states == [(0, 0), 0, 0, 0, 0, 1, 1, 0]
    assert alerts == [(vm_id, UNRESPONSIVE_SECONDS)]
    (alarm,) = [line for line in world.logs if line.startswith("runner.alert")]
    assert alarm == f"runner.alert workvm_unresponsive workvm_id={vm_id} slot=0 scope=task silent_s=120"
    assert f"runner.workvm answers_again workvm_id={vm_id} silent_s=150" in world.logs


def test_a_failing_alarm_keeps_the_log_line_and_a_gone_vm_is_forgotten(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[int, int, bool, int]:
        async def broken(vm: WorkVm, seconds: int) -> None:
            raise RuntimeError("outbox down")

        vms.deps.alert = broken
        vm = await vms.obtain(session(), scope="task", size="standard")
        world.helper_fail["list"] = ShellResult(255, b"", False)
        await vms.health_pass()
        world.now += timedelta(seconds=UNRESPONSIVE_SECONDS)
        await vms.health_pass()
        raised = vms.unresponsive()
        vms.silent["wvm-0000dead"] = world.now  # a VM that no longer runs
        vms.alerted.add("wvm-0000dead")
        await vms.health_pass()
        kept = vms.unresponsive()
        forgotten = "wvm-0000dead" not in vms.silent
        await vms.delete(vm, reason="released")
        return raised, kept, forgotten, len(vms.silent) + vms.unresponsive()

    assert world.run(body) == (1, 1, True, 0)
    assert sum(line.startswith("runner.alert workvm_unresponsive") for line in world.logs) == 1


def test_without_an_alarm_sink_the_log_line_is_the_alarm(world: World) -> None:
    """A manager built without `Deps.alert` (a runner area that sends no audit rows) still raises the alarm once, as
    its log line."""

    async def body(vms: WorkVms) -> int:
        vm = await vms.obtain(session(), scope="task", size="standard")
        world.helper_fail["list"] = ShellResult(124, b"", False)
        await vms.health_pass()
        world.now += timedelta(seconds=UNRESPONSIVE_SECONDS)
        assert await vms.unheard(vm) == UNRESPONSIVE_SECONDS
        return vms.unresponsive()

    assert world.run(body) == 1
    assert sum(line.startswith("runner.alert workvm_unresponsive") for line in world.logs) == 1


def test_an_answer_without_an_alarm_logs_nothing(world: World) -> None:
    async def body(vms: WorkVms) -> int:
        vm = await vms.obtain(session(), scope="task", size="standard")
        vms.silent[vm.id] = world.now
        vms.heard(vm)
        vms.alerted.add(vm.id)  # an alarm whose silence is not known any more (a restart of the pass)
        vms.heard(vm)
        return len(vms.silent)

    assert world.run(body) == 0
    (line,) = [line for line in world.logs if "answers_again" in line]
    assert line.endswith("silent_s=0")


def test_the_teardown_of_a_silent_vm_does_not_ask_it(world: World) -> None:
    async def body(vms: WorkVms) -> list[str]:
        vm = await vms.obtain(session(), scope="task", size="standard")
        vms._started(vm, session(), "j-00000000000a", "exec", "sleep 1000")
        vms.alerted.add(vm.id)
        world.shell_calls.clear()
        await vms.delete(vm, reason="released")
        return [command for _vm, command in world.shell_calls]

    assert world.run(body) == []  # the open run is recorded `lost` without a call
    (run,) = [body for _identity, kind, body in world.events if kind == "workvm.run"]
    assert run["state"] == "lost"


def test_the_unresponsive_count_is_a_device_metric() -> None:
    from agent_runner.metrics import textfile  # noqa: PLC0415

    state = manager.SlotState(total=7, held=7, free=0, stopped=0, waiting=2, unresponsive=1, image_outdated=1)
    found = {metric.name: metric for metric in textfile._workvm_slots(_Snapshot(state))}  # type: ignore[arg-type]
    assert found["agent_runner_workvm_unresponsive"].samples == [((), 1)]
    assert found["agent_runner_workvm_image_outdated"].samples == [((), 1)]  # HOT-60
    assert found["agent_runner_workvm_boundary_ok"].samples == [((), 1)]


def test_the_boundary_is_a_device_metric(world: World) -> None:
    """HOT-57: `agent_runner_workvm_boundary_ok` is 0 while the boundary does not hold (the alert rule
    `agent-runner-workvm-boundary` fires on it); a device without slots reports 1 (nothing to hold)."""
    from agent_runner.metrics import textfile  # noqa: PLC0415

    world.boundary = False
    state = world.run(lambda vms: vms.slot_state())
    assert state.boundary_ok is False
    found = {metric.name: metric for metric in textfile._workvm_slots(_Snapshot(state))}  # type: ignore[arg-type]
    assert found["agent_runner_workvm_boundary_ok"].samples == [((), 0)]
    world.settings = manager.Settings(**{**world.settings.__dict__, "slots": 0})
    assert world.run(lambda vms: vms.slot_state()).boundary_ok is True


def test_the_volume_is_a_device_metric(world: World) -> None:
    """HOT-25 (2026-12-04): `agent_runner_workvm_volume_ok` is 0 while the volume of the slot homes is away (the alert
    rule `agent-runner-workvm-volume` fires on it); a device without slots reports 1 (no volume to look at)."""
    from agent_runner.metrics import textfile  # noqa: PLC0415

    world.volume = False
    state = world.run(lambda vms: vms.slot_state())
    assert state.volume_ok is False
    found = {metric.name: metric for metric in textfile._workvm_slots(_Snapshot(state))}  # type: ignore[arg-type]
    assert found["agent_runner_workvm_volume_ok"].samples == [((), 0)]
    world.volume = True
    assert world.run(lambda vms: vms.slot_state()).volume_ok is True
    world.settings = manager.Settings(**{**world.settings.__dict__, "slots": 0})
    world.volume = False
    assert world.run(lambda vms: vms.slot_state()).volume_ok is True


class _Snapshot:
    def __init__(self, slots: manager.SlotState) -> None:
        self.workvm_slots = slots
