"""HOT-45: the health of the running work VMs (`WorkVms.health_pass`, `heard`, `unheard`): a VM whose control channel
has not answered for two minutes raises the alarm once (log line, `Deps.alert`, metric), an answer ends it, and the
teardown of a silent VM does not wait for calls that time out."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_runner.store.migrate import migrate
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.workvm import jobs, manager, service, tasks
from agent_runner.workvm.jobs import NO_GUEST_LINK, ShellResult
from agent_runner.workvm.manager import UNRESPONSIVE_SECONDS, GuestGrant, GuestState, WorkVms
from agent_runner.workvm.records import WorkVm

from .kit import START, TASK_B, World, session

SECOND_SESSION = "0193000a-0000-7000-8000-0000000000b2"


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
        vm = await vms.obtain(session(), scope="task", cpus=4)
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
        vm = await vms.obtain(session(), scope="task", cpus=4)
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
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.helper_fail["list"] = ShellResult(124, b"", False)
        await vms.health_pass()
        world.now += timedelta(seconds=UNRESPONSIVE_SECONDS)
        assert await vms.unheard(vm) == UNRESPONSIVE_SECONDS
        return vms.unresponsive()

    assert world.run(body) == 1
    assert sum(line.startswith("runner.alert workvm_unresponsive") for line in world.logs) == 1


def test_an_answer_without_an_alarm_logs_nothing(world: World) -> None:
    async def body(vms: WorkVms) -> int:
        vm = await vms.obtain(session(), scope="task", cpus=4)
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
        vm = await vms.obtain(session(), scope="task", cpus=4)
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


# --- the guest's own link to the hub (ML-06, first part) ---------------------------------------------------------


STDIN = b'{"hub":"https://agent.example.org","code":"AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"}'
"""The stdin of the ask that carries the hub's code: the code and the hub's address."""
CODE_LIFE = timedelta(minutes=10)
"""The lifetime the hub names for a code in these tests' answers (`expires_at`; the hub's `store.ENROLL_TTL`); the
runner has no such figure of its own."""
GRANT = GuestGrant(stdin=STDIN, expires_at=START + CODE_LIFE)
"""A code the hub gave at the tests' start (`kit.START`)."""
OWN_ASK = 600
"""The `own_ask_max_s` the hub names in these tests' answers (the hub's `store.OWN_ASK_MAX_S`); the runner has no such
figure of its own."""


def _asks(world: World, vm_id: str) -> list[str]:
    return [command for found, command in world.shell_calls if found == vm_id and command in ("list", "guestlink.link")]


def _linking(world: World, vms: WorkVms, states: dict[str, GuestState], grants: list[str] | None = None) -> None:
    """The hub's device state names `guest_links`; the hub answers `states` and a code for every link asked for, which
    lives `CODE_LIFE` from the time it is given, and, as the hub does, names the link of a VM whose guest signed in with
    a code enrolled (`World.enrolled`), unless `states` names that VM itself."""

    async def guest_states() -> dict[str, GuestState]:
        signed = {vm_id: GuestState(state="pending", enrolled=True, own_ask_max_s=OWN_ASK) for vm_id in world.enrolled}
        return {**signed, **states}

    async def guest_link(vm: WorkVm) -> GuestGrant | None:
        if grants is None:
            return None
        grants.append(vm.id)
        return GuestGrant(stdin=STDIN, expires_at=world.now + CODE_LIFE)

    vms.deps.guest_links = lambda: True
    vms.deps.guest_states, vms.deps.guest_link = guest_states, guest_link


def test_the_first_ask_hands_the_hubs_code_to_the_vm_once(world: World) -> None:
    asked: list[str] = []

    async def body(vms: WorkVms) -> str:
        _linking(world, vms, {}, asked)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        for _ in range(3):
            await vms.health_pass()
        return vm.id

    vm_id = world.run(body)
    assert asked == [vm_id]
    assert _asks(world, vm_id) == ["guestlink.link", "list", "list"]
    assert world.guest_codes == [(vm_id, STDIN)]
    assert f"runner.workvm guest_link workvm_id={vm_id}" in world.logs


def test_a_live_vm_is_asked_itself_every_ten_minutes_and_a_failed_ask_counts_as_before(world: World) -> None:
    """Decision 6 of Review 1: the hub's `live` spares the asks between two own asks the hub's `own_ask_max_s` apart; a
    failed own ask counts as before: no alarm at the first one (the alarm after two minutes of failed asks is
    `test_a_live_vm_that_failed_its_own_ask_is_asked_at_every_pass_until_the_alarm`)."""
    states: dict[str, GuestState] = {}

    async def body(vms: WorkVms) -> tuple[str, list[int], list[int]]:
        _linking(world, vms, states)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        states[vm.id] = GuestState(state="live", enrolled=True, own_ask_max_s=OWN_ASK)
        counts, alarms = [], []
        for second in range(0, 2 * OWN_ASK + 1, 30):
            if second == OWN_ASK + 30:
                world.helper_fail["list"] = ShellResult(124, b"", False)  # it hangs, its guest still reports
            await vms.health_pass()
            counts.append(len(_asks(world, vm.id)))
            alarms.append(vms.unresponsive())
            world.now += timedelta(seconds=30)
        return vm.id, counts, alarms

    vm_id, counts, alarms = world.run(body)
    passes = OWN_ASK // 30
    assert counts[0] == 1  # no own answer yet: asked
    assert counts[passes - 1] == 1  # live and asked less than ten minutes ago: not asked
    assert counts[passes] == 2  # ten minutes after its last answer: asked again
    assert counts[2 * passes] == 3  # ten minutes later again: asked, and it does not answer
    assert alarms[2 * passes] == 0
    assert sum(line.startswith(f"runner.alert workvm_unresponsive workvm_id={vm_id}") for line in world.logs) == 0


def test_a_live_vm_that_failed_its_own_ask_is_asked_at_every_pass_until_the_alarm(world: World) -> None:
    states: dict[str, GuestState] = {}

    async def body(vms: WorkVms) -> tuple[str, list[int]]:
        _linking(world, vms, states)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        states[vm.id] = GuestState(state="live", enrolled=True, own_ask_max_s=OWN_ASK)
        world.helper_fail["list"] = ShellResult(124, b"", False)
        found = []
        for _ in range(5):  # 0, 30, ..., 120 seconds
            await vms.health_pass()
            found.append(vms.unresponsive())
            world.now += timedelta(seconds=30)
        return vm.id, found

    vm_id, found = world.run(body)
    assert found == [0, 0, 0, 0, 1]
    assert _asks(world, vm_id) == ["list"] * 5
    assert sum(line.startswith(f"runner.alert workvm_unresponsive workvm_id={vm_id}") for line in world.logs) == 1


def test_a_restarted_runner_asks_no_new_link_for_a_vm_that_holds_one(world: World) -> None:
    """Decision 4 of Review 1: the runner's memory of its links is gone after a restart, the VM's guest keeps its link
    and reports; the hub names that enrolled link, so no new code is asked for, and the VM is asked itself once before
    the hub's `live` spares its asks again."""
    states: dict[str, GuestState] = {}
    asked: list[str] = []

    async def body(vms: WorkVms) -> str:
        _linking(world, vms, states, asked)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        await vms.health_pass()  # the first ask hands the code
        states[vm.id] = GuestState(state="live", enrolled=True, own_ask_max_s=OWN_ASK)
        vms.linked.clear()  # a restart of the runner: what it held in memory is gone
        vms.asked.clear()
        world.shell_calls.clear()
        for _ in range(3):
            await vms.health_pass()
            world.now += timedelta(seconds=30)
        return vm.id

    vm_id = world.run(body)
    assert asked == [vm_id]  # the one link of the VM's start, none after the restart
    assert _asks(world, vm_id) == ["list"]  # asked itself once, then answered through the hub


@pytest.mark.parametrize("own_ask", [120, 300], ids=["two-minutes", "five-minutes"])
def test_a_live_vm_is_asked_itself_as_often_as_the_hub_names(world: World, own_ask: int) -> None:
    """Review 2 of #2235, C2 (E-76): the device takes exactly the `own_ask_max_s` of the hub's answer of the pass; two
    different figures give two different cadences of the VM's own asks over the same ten minutes."""
    states: dict[str, GuestState] = {}

    async def body(vms: WorkVms) -> str:
        _linking(world, vms, states)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        states[vm.id] = GuestState(state="live", enrolled=True, own_ask_max_s=own_ask)
        for _ in range(20):  # 0, 30, ..., 570 seconds
            await vms.health_pass()
            world.now += timedelta(seconds=30)
        return vm.id

    vm_id = world.run(body)
    # asked at 0 s (no own answer yet) and again each time `own_ask` seconds have passed since its last own answer
    assert _asks(world, vm_id) == ["list"] * (20 // (own_ask // 30))


@pytest.mark.parametrize("fault", ["missing", "unreadable"])
def test_without_the_hubs_bound_a_live_vm_is_asked_at_every_pass_and_the_device_says_so(
    world: World, fault: str
) -> None:
    """Review 2 of #2235, C2, and at fb6ceffa (ADR-820 §4 and §5): an answer that names no `own_ask_max_s` it can apply
    (none, or a value outside the contract, `service.own_ask_fault`) spares no VM: a `live` VM is asked itself at every
    pass, as before the feature, and the device reports the missing decision once, not at every pass."""
    states: dict[str, GuestState] = {}

    async def body(vms: WorkVms) -> str:
        _linking(world, vms, states)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        states[vm.id] = GuestState(state="live", enrolled=True, own_ask_fault=fault)  # no figure of the hub
        for _ in range(5):
            await vms.health_pass()
            world.now += timedelta(seconds=30)
        return vm.id

    vm_id = world.run(body)
    assert _asks(world, vm_id) == ["list"] * 5
    reported = f"runner.workvm own_ask_max_s state={fault} cause=decision_missing"
    assert world.logs.count(reported) == 1


def test_the_hubs_bound_is_reported_once_per_change(world: World) -> None:
    """Review 2 of #2235 at fb6ceffa: the device logs each change of how the hub names `own_ask_max_s` once - named,
    then missing, then named again - and a read without links changes nothing."""
    states: dict[str, GuestState] = {}

    async def body(vms: WorkVms) -> None:
        _linking(world, vms, states)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        await vms.health_pass()  # no links in the hub's answer: nothing to report
        for fault in (None, None, "missing", "missing", None):
            figure = OWN_ASK if fault is None else None
            states[vm.id] = GuestState(state="live", enrolled=True, own_ask_max_s=figure, own_ask_fault=fault)
            await vms.health_pass()
            world.now += timedelta(seconds=30)

    world.run(body)
    found = [line for line in world.logs if line.startswith("runner.workvm own_ask_max_s")]
    assert found == [
        "runner.workvm own_ask_max_s state=named",
        "runner.workvm own_ask_max_s state=missing cause=decision_missing",
        "runner.workvm own_ask_max_s state=named",
    ]


def test_without_the_hubs_state_every_vm_is_asked_as_before_and_no_link_is_asked_for(world: World) -> None:
    async def body(vms: WorkVms) -> str:
        async def unread() -> dict[str, GuestState]:
            raise RuntimeError("hub unreachable")

        _linking(world, vms, {}, [])
        vms.deps.guest_states = unread
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        await vms.health_pass()
        await vms.health_pass()
        return vm.id

    vm_id = world.run(body)
    assert _asks(world, vm_id) == ["list", "list"]
    assert world.guest_codes == []  # a pass whose read failed asks for no link
    assert sum("runner.workvm guest_states_unread" in line for line in world.logs) == 2


def test_a_refused_link_is_asked_for_again_in_the_next_pass(world: World) -> None:
    """Fix 1 of Review 1, fourth pass: a `429` while the hub makes another link of the device (or any other refusal
    or failure) leaves the VM unlinked, and the next pass asks again - once per pass - and then hands the code."""
    answers: list[GuestGrant | Exception] = [
        HubRefusal(429, "rate_limited"),
        HubTransportError("hub_unreachable"),
        GRANT,
    ]
    asked: list[str] = []

    async def body(vms: WorkVms) -> str:
        async def guest_link(vm: WorkVm) -> GuestGrant | None:
            asked.append(vm.id)
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        _linking(world, vms, {})
        vms.deps.guest_link = guest_link
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        for _ in range(4):
            await vms.health_pass()
        return vm.id

    vm_id = world.run(body)
    assert asked == [vm_id] * 3  # once per pass until the hub gave the link, then never again
    assert _asks(world, vm_id) == ["list", "list", "guestlink.link", "list"]
    assert world.guest_codes == [(vm_id, STDIN)]
    assert sum("runner.workvm guest_link_unread" in line for line in world.logs) == 2


def test_the_links_of_one_pass_are_asked_for_one_after_the_other(world: World) -> None:
    """Fix 1 of Review 1, fourth pass: the hub makes a device's links in turn, so the runner never asks for two at
    once - two new VMs of one pass each get their link in the same pass."""
    in_flight: list[int] = [0]
    widest: list[int] = [0]
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, str]:
        async def guest_link(vm: WorkVm) -> GuestGrant | None:
            in_flight[0] += 1
            widest[0] = max(widest[0], in_flight[0])
            await asyncio.sleep(0.01)  # really yields, so a concurrent ask would overlap
            asked.append(vm.id)
            in_flight[0] -= 1
            return GRANT

        _linking(world, vms, {})
        vms.deps.guest_link = guest_link
        first = await vms.obtain(session(), scope="task", cpus=4)
        second = await vms.obtain(session(SECOND_SESSION, task_id=TASK_B), scope="task", cpus=4)
        world.shell_calls.clear()
        await vms.health_pass()
        return first.id, second.id

    first, second = world.run(body)
    assert widest == [1]
    assert sorted(asked) == sorted([first, second])
    assert sorted(vm for vm, _code in world.guest_codes) == sorted([first, second])


def test_the_link_phase_ends_well_within_the_pass_interval() -> None:
    """Fix 1 of Review 1, fifth pass: one fixed deadline of the link phase, well below the pass interval, so a pass
    whose phase runs to its end still asks every VM within `HEALTH_TIMEOUT` of its own and stays within its 30 s."""
    assert manager.LINK_PHASE_SECONDS + manager.HEALTH_TIMEOUT < tasks.HEALTH_INTERVAL


def test_a_hanging_hub_holds_up_no_vm_and_the_alarm_of_a_silent_vm_still_fires(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix 1 of Review 1, fifth pass: the hub never answers the ask for a link. A VM that needs no link is asked at
    once, beside the link phase; the VM whose link hangs is asked the ordinary way when the phase reaches its deadline,
    the hanging ask is cancelled, and when that VM stops answering its alarm fires after two minutes as before."""
    monkeypatch.setattr(manager, "LINK_PHASE_SECONDS", 0.2)
    states: dict[str, GuestState] = {}
    events: list[tuple[str, str]] = []

    def ask(world: World) -> None:
        vm_id, command = world.shell_calls[-1]
        if command == "list":
            events.append(("ask", vm_id))

    async def body(vms: WorkVms) -> tuple[str, str, float, list[int]]:
        async def guest_link(vm: WorkVm) -> GuestGrant | None:
            events.append(("link", vm.id))
            try:
                await asyncio.sleep(3600)  # the hub never answers
            except asyncio.CancelledError:
                events.append(("cancelled", vm.id))
                raise
            return GRANT

        _linking(world, vms, states)
        vms.deps.guest_link = guest_link
        hanging = await vms.obtain(session(), scope="task", cpus=4)
        other = await vms.obtain(session(SECOND_SESSION, task_id=TASK_B), scope="task", cpus=4)
        states[other.id] = GuestState(state="pending", enrolled=True)  # it holds its link: no ask for one
        world.shell_calls.clear()
        world.on_shell = ask
        loop = asyncio.get_running_loop()
        started = loop.time()
        await vms.health_pass()
        took = loop.time() - started
        world.helper_fail["list"] = ShellResult(124, b"", False)
        found = []
        for _ in range(5):  # silent for 0, 30, ..., 120 seconds
            await vms.health_pass()
            found.append(vms.unresponsive())
            world.now += timedelta(seconds=30)
        return hanging.id, other.id, took, found

    hanging, other, took, found = world.run(body)
    first = events[: events.index(("ask", hanging)) + 1]
    assert first.index(("ask", other)) < first.index(("cancelled", hanging))  # asked without waiting for the hub
    assert first[-2:] == [("cancelled", hanging), ("ask", hanging)]  # asked the ordinary way at the phase's end
    assert took < 5  # the phase's deadline, not the hub, ended the pass
    assert found == [0, 0, 0, 0, 2]
    assert sum(line.startswith(f"runner.alert workvm_unresponsive workvm_id={hanging}") for line in world.logs) == 1
    assert sum("runner.workvm guest_link_phase_ended" in line for line in world.logs) == 6  # once per pass
    assert world.guest_codes == []


def test_a_state_read_that_never_returns_holds_up_no_vm_and_the_alarm_of_a_silent_vm_still_fires(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix 3 of Review 2, second pass: the hub never answers the read of its state. The read runs inside the link
    phase, so every VM is asked the ordinary way within the pass's usual time - also a live VM asked lately, which a
    state read in time would spare - no link is asked for, and a VM that stops answering raises its alarm as before."""
    monkeypatch.setattr(manager, "LINK_PHASE_SECONDS", 0.2)
    reads: list[str] = []
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, str, float, list[int]]:
        async def hanging() -> dict[str, GuestState]:
            reads.append("read")
            await asyncio.sleep(3600)  # the hub never answers
            return {}

        _linking(world, vms, {}, asked)
        vms.deps.guest_states = hanging
        first = await vms.obtain(session(), scope="task", cpus=4)
        second = await vms.obtain(session(SECOND_SESSION, task_id=TASK_B), scope="task", cpus=4)
        vms.linked.add(second.id)  # it holds a link and answered an own ask lately: only a state read could spare it
        vms.asked[second.id] = world.now
        world.shell_calls.clear()
        loop = asyncio.get_running_loop()
        started = loop.time()
        await vms.health_pass()
        took = loop.time() - started
        world.helper_fail["list"] = ShellResult(124, b"", False)
        found = []
        for _ in range(5):  # silent for 0, 30, ..., 120 seconds
            await vms.health_pass()
            found.append(vms.unresponsive())
            world.now += timedelta(seconds=30)
        return first.id, second.id, took, found

    first, second, took, found = world.run(body)
    assert took < 5  # the phase's deadline, not the hub, ended the pass
    assert _asks(world, first) == ["list"] * 6
    assert _asks(world, second) == ["list"] * 6
    assert asked == []  # no link in a pass without the hub's state
    assert len(reads) == 6
    assert found == [0, 0, 0, 0, 2]
    assert sum(line.startswith(f"runner.alert workvm_unresponsive workvm_id={first}") for line in world.logs) == 1
    assert sum("runner.workvm guest_link_phase_ended" in line for line in world.logs) == 6


def test_a_link_that_misses_the_phases_deadline_is_asked_for_again_in_the_next_pass(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix 1 of Review 1, fifth pass: the hub answers after the phase's deadline in one pass: the VM is asked the
    ordinary way in that pass, and the next pass asks for its link again and hands the code."""
    monkeypatch.setattr(manager, "LINK_PHASE_SECONDS", 0.2)
    delays = [3600.0, 0.0]
    asked: list[str] = []

    async def body(vms: WorkVms) -> str:
        async def guest_link(vm: WorkVm) -> GuestGrant | None:
            asked.append(vm.id)
            await asyncio.sleep(delays.pop(0))
            return GRANT

        _linking(world, vms, {})
        vms.deps.guest_link = guest_link
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        for _ in range(3):
            await vms.health_pass()
        return vm.id

    vm_id = world.run(body)
    assert asked == [vm_id, vm_id]  # the late one, then the one that came in time; none once linked
    assert _asks(world, vm_id) == ["list", "guestlink.link", "list"]
    assert world.guest_codes == [(vm_id, STDIN)]
    assert sum("runner.workvm guest_link_phase_ended" in line for line in world.logs) == 1


def test_the_link_phase_stops_at_the_first_refusal(world: World) -> None:
    """Fix 1 of Review 1, fifth pass: a refusal (here the `429` of a link the hub is still making) ends the link phase
    of the pass; the other new VM waits for the next pass, and both are asked the ordinary way meanwhile."""
    answers: list[GuestGrant | Exception] = [HubRefusal(429, "rate_limited"), GRANT, GRANT]
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, str, list[int]]:
        async def guest_link(vm: WorkVm) -> GuestGrant | None:
            asked.append(vm.id)
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        _linking(world, vms, {})
        vms.deps.guest_link = guest_link
        first = await vms.obtain(session(), scope="task", cpus=4)
        second = await vms.obtain(session(SECOND_SESSION, task_id=TASK_B), scope="task", cpus=4)
        world.shell_calls.clear()
        counts = []
        for _ in range(2):
            await vms.health_pass()
            counts.append(len(asked))
        return first.id, second.id, counts

    first, second, counts = world.run(body)
    assert counts == [1, 3]  # the first pass stopped at its refusal, the next one made both links
    assert sorted(asked[1:]) == sorted([first, second])
    assert _asks(world, first) == ["list", "guestlink.link"]
    assert _asks(world, second) == ["list", "guestlink.link"]
    assert sum("runner.workvm guest_link_unread" in line for line in world.logs) == 1


def test_a_refused_link_with_the_hubs_delay_holds_every_new_link_until_the_delay_has_passed(world: World) -> None:
    """Review 2 of #2235 at fb6ceffa (E-76): the hub refuses a link at the device's bound of links with a `429` and its
    `Retry-After` (`HubRefusal.retry_after`, read by `manager.hub_delay` as for the end of a link). The runner asks
    for no new link before that delay has passed - the VM is asked the ordinary way meanwhile - and then asks again."""
    answers: list[GuestGrant | Exception] = [HubRefusal(429, "rate_limited", retry_after=120), GRANT]
    asked: list[str] = []

    async def body(vms: WorkVms) -> str:
        async def guest_link(vm: WorkVm) -> GuestGrant | None:
            asked.append(vm.id)
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        _linking(world, vms, {})
        vms.deps.guest_link = guest_link
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        for _ in range(5):  # 0, 30, ..., 120 seconds
            await vms.health_pass()
            world.now += timedelta(seconds=30)
        return vm.id

    vm_id = world.run(body)
    assert asked == [vm_id] * 2  # refused at 0 s, asked again only at 120 s
    assert _asks(world, vm_id) == ["list", "list", "list", "list", "guestlink.link"]
    assert world.guest_codes == [(vm_id, STDIN)]
    assert world.logs.count(f"runner.workvm guest_link_deferred workvm_id={vm_id} retry_after_s=120") == 1
    assert not any("runner.workvm guest_link_unread" in line for line in world.logs)


def test_a_probe_that_cannot_run_counts_as_a_failed_ask_and_a_later_live_spares_nothing(world: World) -> None:
    """Review 2 of #2235 at 94bde651: an exception while the probe starts or reads (here the shell cannot be started)
    is logged by the pass's step as before and counts as a failed ask: the VM's last own answer no longer spares an
    ask and its silence goes on, so the hub's `live` of the next pass does not spare it on that older answer."""
    states: dict[str, GuestState] = {}

    async def body(vms: WorkVms) -> tuple[str, bool, bool, bool]:
        _linking(world, vms, states)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        states[vm.id] = GuestState(state="live", enrolled=True, own_ask_max_s=OWN_ASK)
        await vms.health_pass()  # no own answer yet: asked, it answers
        plain = vms.deps.shell_for

        def broken(_vm: WorkVm) -> Any:
            raise OSError("the shell cannot be started")

        vms.deps.shell_for = broken
        states[vm.id] = GuestState(state="silent", enrolled=True, own_ask_max_s=OWN_ASK)  # nothing spares the ask
        world.now += timedelta(seconds=30)
        await vms.health_pass()
        forgotten, silent = vm.id not in vms.asked, vm.id in vms.silent
        vms.deps.shell_for = plain
        states[vm.id] = GuestState(state="live", enrolled=True, own_ask_max_s=OWN_ASK)
        world.now += timedelta(seconds=30)
        await vms.health_pass()  # its last own answer is 60 s old, but the ask after it failed: asked itself
        return vm.id, forgotten, silent, vm.id in vms.silent

    vm_id, forgotten, silent, still_silent = world.run(body)
    assert forgotten
    assert silent
    assert not still_silent
    assert _asks(world, vm_id) == ["list", "list"]
    assert sum(line.startswith(f"runner.workvm step_failed step=health_pass workvm_id={vm_id}") for line in world.logs)


def test_a_probe_that_raised_with_the_links_off_starts_no_silence_and_spares_no_later_ask(world: World) -> None:
    """Review 1 of #2336, passes 1 and 2: with the switch `guest_hub_link` off a probe that raised is logged by the
    pass's step and its silence does not start, as on develop; it drops the VM's last own answer, so when the switch
    is turned on before that answer is `own_ask_max_s` old and the hub reads the VM `live`, the VM is asked itself."""
    states: dict[str, GuestState] = {}

    async def body(vms: WorkVms) -> tuple[str, bool, bool, bool]:
        vm = await vms.obtain(session(), scope="task", cpus=4)
        await vms.health_pass()  # links off: asked, it answers
        plain = vms.deps.shell_for

        def broken(_vm: WorkVm) -> Any:
            raise OSError("the shell cannot be started")

        vms.deps.shell_for = broken
        world.now += timedelta(seconds=30)
        await vms.health_pass()  # links off: the probe raises
        forgotten, silent = vm.id not in vms.asked, vm.id in vms.silent
        vms.deps.shell_for = plain
        _linking(world, vms, states)
        states[vm.id] = GuestState(state="live", enrolled=True, own_ask_max_s=OWN_ASK)
        world.now += timedelta(seconds=30)
        world.shell_calls.clear()
        await vms.health_pass()  # links on, 60 s after the last own answer: not spared on it
        return vm.id, forgotten, silent, vm.id in vms.asked

    vm_id, forgotten, silent, asked_again = world.run(body)
    assert forgotten
    assert not silent
    assert sum(line.startswith(f"runner.workvm step_failed step=health_pass workvm_id={vm_id}") for line in world.logs)
    assert _asks(world, vm_id) == ["list"]
    assert asked_again


def test_a_code_whose_ask_failed_is_not_handed_over_and_a_new_one_follows_after_its_lifetime(world: World) -> None:
    """Review 2 of #2235 at 94bde651 and Review 1 of #2336 at aa314625: the ask that carries the hub's code fails, so
    the VM does not count as linked; as the code may still have reached the guest, no further code is asked for the VM
    within the lifetime the hub named for it, and the first pass after it asks the hub for a link again (the hub names
    no enrolled link of the VM) and hands that code."""
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, bool]:
        _linking(world, vms, {}, asked)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        world.helper_fail["guestlink.link"] = ShellResult(124, b"", False)
        await vms.health_pass()
        held = vm.id in vms.linked
        del world.helper_fail["guestlink.link"]
        world.now += CODE_LIFE - timedelta(seconds=1)
        await vms.health_pass()  # within the code's lifetime: asked with `list`, no code
        world.now += timedelta(seconds=1)
        await vms.health_pass()  # the lifetime ended: a new code
        await vms.health_pass()
        return vm.id, held

    vm_id, held = world.run(body)
    assert not held
    assert asked == [vm_id] * 2
    assert _asks(world, vm_id) == ["guestlink.link", "list", "guestlink.link", "list"]


def test_a_cancelled_pass_cancels_its_link_phase_during_the_state_read(world: World) -> None:
    """Review 2 of #2235 at 94bde651: the pass is cancelled while the link phase reads the hub's state; the phase is
    cancelled and reaped with it at once (not at its deadline), and no link is asked for."""
    events: list[str] = []
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, float]:
        entered = asyncio.Event()

        async def hanging() -> dict[str, GuestState]:
            entered.set()
            try:
                await asyncio.sleep(3600)  # the hub has not answered yet
            except asyncio.CancelledError:
                events.append("read cancelled")
                raise
            return {}

        _linking(world, vms, {}, asked)
        vms.deps.guest_states = hanging
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        loop = asyncio.get_running_loop()
        started = loop.time()
        running = asyncio.create_task(vms.health_pass())
        await entered.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        events.append("pass ended")
        return vm.id, loop.time() - started

    vm_id, took = world.run(body)
    assert events == ["read cancelled", "pass ended"]  # reaped before the cancellation went on
    assert took < manager.LINK_PHASE_SECONDS / 2
    assert not any("runner.workvm guest_link_phase_ended" in line for line in world.logs)
    assert asked == []
    assert _asks(world, vm_id) == []


def test_a_cancelled_pass_cancels_its_link_phase_during_issuance_and_hands_over_nothing(world: World) -> None:
    """Review 2 of #2235 at 94bde651: the pass is cancelled while the hub makes the first of two links; the phase is
    cancelled with it, asks for no further link and marks no VM as linked, so the next pass asks for both links and
    hands both codes."""
    events: list[str] = []
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, str, bool, float]:
        entered = asyncio.Event()

        async def hanging(_vm: WorkVm) -> GuestGrant | None:
            events.append("link")
            entered.set()
            try:
                await asyncio.sleep(3600)  # the hub is still making it
            except asyncio.CancelledError:
                events.append("link cancelled")
                raise
            return GRANT

        _linking(world, vms, {})
        vms.deps.guest_link = hanging
        first = await vms.obtain(session(), scope="task", cpus=4)
        second = await vms.obtain(session(SECOND_SESSION, task_id=TASK_B), scope="task", cpus=4)
        world.shell_calls.clear()
        loop = asyncio.get_running_loop()
        started = loop.time()
        running = asyncio.create_task(vms.health_pass())
        await entered.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        events.append("pass ended")
        took = loop.time() - started
        held = bool(vms.linked)
        _linking(world, vms, {}, asked)  # the next pass, with a hub that answers
        await vms.health_pass()
        return first.id, second.id, held, took

    first, second, held, took = world.run(body)
    assert events == ["link", "link cancelled", "pass ended"]  # one link asked for, none after the cancellation
    assert took < manager.LINK_PHASE_SECONDS / 2  # cancelled with the pass, not ended by its own deadline
    assert not any("runner.workvm guest_link_phase_ended" in line for line in world.logs)
    assert not held
    assert sorted(asked) == sorted([first, second])
    assert sorted(vm for vm, _code in world.guest_codes) == sorted([first, second])


def _waits_for_its_word(task: asyncio.Task[Any]) -> bool:
    """Whether `task` is a probe of the pass suspended on its word (Review 1 of #2336 at aa314625, defect 2: `cr_await`
    never names the word itself, as `await` on a future goes through its iterator). The pass runs each probe in a task
    of `asyncio.gather` around `WorkVms._step`, which awaits the probe's coroutine; that one has started and is
    suspended (`CORO_SUSPENDED`; one the loop has not stepped yet is `CORO_CREATED`), and its frame holds `word` but
    not yet `grant`, which only the word's value assigns: it is suspended on the word, not on a later ask."""
    step = task.get_coro()
    if not inspect.iscoroutine(step) or step.__qualname__ != "WorkVms._step":
        return False
    probe = step.cr_await
    if not inspect.iscoroutine(probe) or inspect.getcoroutinestate(probe) != inspect.CORO_SUSPENDED:
        return False
    frame = probe.cr_frame
    assert frame is not None  # a suspended coroutine keeps its frame
    names = frame.f_locals
    return probe.__qualname__.endswith(".probe") and "word" in names and "grant" not in names


async def _until_the_probes_wait(probes: int) -> None:
    """Yield until `probes` probes of the pass are suspended on their words (`_waits_for_its_word`), so the hub's answer
    comes, as a real one does, after the probes went to wait for them (Review 2 of #2336 at 96e306d8, defect 3)."""
    for _ in range(100):
        if sum(_waits_for_its_word(task) for task in asyncio.all_tasks()) == probes:
            return
        await asyncio.sleep(0)
    pytest.fail("the probes never waited for their words")


def test_a_code_no_probe_took_is_not_handed_over(world: World) -> None:
    """Review 2 of #2235 at 94bde651: the VM's probe stops waiting for its word while the hub makes the code; the phase
    does not count the link as handed over, so the next pass asks for it again."""
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, bool]:
        _linking(world, vms, {}, asked)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        word: asyncio.Future[manager.GuestWord] = asyncio.get_running_loop().create_future()
        plain = vms.deps.guest_link

        async def giving(given: WorkVm) -> GuestGrant | None:
            word.cancel()  # its probe was cancelled while the hub made the code
            return await plain(given)

        vms.deps.guest_link = giving
        await vms._link_phase([vm], {vm.id: word})
        return vm.id, vm.id in vms.linked

    vm_id, held = world.run(body)
    assert asked == [vm_id]
    assert not held


def test_a_pass_cancelled_after_the_hub_gave_the_code_hands_nothing_over(world: World) -> None:
    """Review 2 of #2336 at 5bf70206, defect 2, and at 96e306d8, defect 3: the hub answers once the VM's probe waits
    for its word, and the pass is cancelled after the phase set that word with the code and before the probe resumes
    (the cancellation is queued ahead of the probe's wake-up, which setting the word queues). The code counts as handed
    over only after the probe's ask answered, so the VM is not linked, and the next pass asks the hub for its link
    again and hands that code."""
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, bool, list[str]]:
        _linking(world, vms, {}, asked)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        passes: list[asyncio.Task[None]] = []

        async def giving(given: WorkVm) -> GuestGrant | None:
            asked.append(given.id)
            await _until_the_probes_wait(1)
            asyncio.get_running_loop().call_soon(passes[0].cancel)
            return GRANT

        vms.deps.guest_link = giving
        passes.append(asyncio.create_task(vms.health_pass()))
        with pytest.raises(asyncio.CancelledError):
            await passes[0]
        held = vm.id in vms.linked
        first = _asks(world, vm.id)
        _linking(world, vms, {}, asked)  # the next pass, with a hub that answers
        await vms.health_pass()
        return vm.id, held, first

    vm_id, held, first = world.run(body)
    assert not held
    assert first == []  # the cancelled probe never asked the VM
    assert asked == [vm_id, vm_id]
    assert world.guest_codes == [(vm_id, STDIN)]  # the code of the second pass alone reached the VM


def test_an_issuance_that_completes_while_the_pass_is_cancelled_asks_for_no_further_code(world: World) -> None:
    """Review 2 of #2336 at 96e306d8, defect 4: the pass is cancelled while the hub makes the first of two links, and
    that issuance completes after the cancellation reached the probes and before it reached the link phase. The phase
    asks the hub for no further code, hands none over, and no VM counts as linked."""
    asked: list[str] = []

    async def body(vms: WorkVms) -> bool:
        _linking(world, vms, {})
        await vms.obtain(session(), scope="task", cpus=4)
        await vms.obtain(session(SECOND_SESSION, task_id=TASK_B), scope="task", cpus=4)
        world.shell_calls.clear()
        passes: list[asyncio.Task[None]] = []

        async def giving(given: WorkVm) -> GuestGrant | None:
            asked.append(given.id)
            await _until_the_probes_wait(2)
            passes[0].cancel()  # it reaches the probes' words at once, the link phase only after the probes ended
            return GRANT

        vms.deps.guest_link = giving
        passes.append(asyncio.create_task(vms.health_pass()))
        with pytest.raises(asyncio.CancelledError):
            await passes[0]
        return bool(vms.linked)

    held = world.run(body)
    assert len(asked) == 1  # the issuance that was under way, none after the cancellation
    assert not held
    assert world.guest_codes == []


def test_an_image_without_the_guest_program_is_asked_with_list_and_raises_no_alarm(world: World) -> None:
    """Review 2 of #2336 at 96e306d8, defect 1: a VM of a work image of before ML-06 has no `workvm-guestlink`; the
    ask with the hub's code answers `NO_GUEST_LINK`, the VM is asked with `list` in the same pass and handed no code
    while it runs, so it stays healthy beyond the alarm's two minutes and uses one link of the device's bound."""
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, list[int]]:
        _linking(world, vms, {}, asked)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        world.helper_fail["guestlink.link"] = ShellResult(NO_GUEST_LINK, b"", False)  # an image without the program
        alarms: list[int] = []
        for _ in range(8):  # 0 to 210 seconds
            await vms.health_pass()
            alarms.append(vms.unresponsive())
            world.now += timedelta(seconds=30)
        return vm.id, alarms

    vm_id, alarms = world.run(body)
    assert alarms == [0] * 8  # the last pass is 210 s after the first, beyond `UNRESPONSIVE_SECONDS`
    assert asked == [vm_id]  # the code of the first pass, none after it
    assert _asks(world, vm_id) == ["guestlink.link"] + ["list"] * 8
    assert world.logs.count(f"runner.workvm guest_link_missing workvm_id={vm_id}") == 1


def test_a_running_vm_the_hub_names_no_enrolled_link_of_any_more_signs_in_again_once(world: World) -> None:
    """Review 2 of #2336 at 96e306d8, defect 2, and Review 1 of #2336 at aa314625, defect 1: the VM keeps its link, but
    the hub names no enrolled link of it any more (the link ended, or no report came for 10 minutes). Neither the runner
    nor the VM restarts: the next pass asks the hub for a new code on the hub's word and hands it to the VM, whose guest
    signs in with it although it keeps a link (`workvm-guestlink`); from then on the hub names the new enrolled link
    again, and over the following passes no further code is asked for."""
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, list[str]]:
        _linking(world, vms, {}, asked)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        for _ in range(3):  # the first code, then the hub names the enrolled link
            await vms.health_pass()
            world.now += timedelta(seconds=30)
        before = list(asked)
        world.enrolled.discard(vm.id)  # the hub names no link of the VM any more; the VM still keeps its old one
        for _ in range(4):  # the new code, its sign-in, then the hub names the new link
            await vms.health_pass()
            world.now += timedelta(seconds=30)
        return vm.id, before

    vm_id, before = world.run(body)
    assert before == [vm_id]
    assert asked == [vm_id, vm_id]
    assert _asks(world, vm_id) == ["guestlink.link", "list", "list", "guestlink.link", "list", "list", "list"]
    assert world.guest_codes == [(vm_id, STDIN), (vm_id, STDIN)]
    assert vm_id in world.enrolled  # signed in again with the second code


def test_a_vm_whose_guest_cannot_sign_in_costs_one_code_per_lifetime_and_starves_no_other_vm(world: World) -> None:
    """Review 1 of #2336 at aa314625, defect 1: the guest of one VM cannot reach the hub (it keeps a link the hub no
    longer names, or none), so the hub never names an enrolled link of it. The device asks the hub for at most one code
    of that VM per code lifetime the hub named, whatever the passes in between, so the hub's bound of codes per device
    (here 4 per 10 minutes, refused with its delay beyond it) is never reached and a VM started later gets its code in
    its first pass. A code asked for at every pass would reach the bound within two minutes and hold every new link."""
    bound = 4
    given: list[tuple[str, datetime]] = []

    async def body(vms: WorkVms) -> tuple[str, str, str, list[str]]:
        async def guest_link(vm: WorkVm) -> GuestGrant | None:
            recent = [at for _vm, at in given if at > world.now - CODE_LIFE]
            if len(recent) >= bound:  # the hub's bound of codes per device (`store.LINKS_MAX` per `RECENT`)
                raise HubRefusal(429, "rate_limited", retry_after=int(CODE_LIFE.total_seconds()))
            given.append((vm.id, world.now))
            return GuestGrant(stdin=STDIN, expires_at=world.now + CODE_LIFE)

        async def passes(count: int) -> None:
            for _ in range(count):
                await vms.health_pass()
                world.now += timedelta(seconds=30)

        _linking(world, vms, {})
        vms.deps.guest_link = guest_link
        stuck = await vms.obtain(session(), scope="task", cpus=4)
        world.unsigned.add(stuck.id)  # its `link` answers like `list`, but its guest signs in no link
        other = await vms.obtain(session(SECOND_SESSION, task_id=TASK_B), scope="task", cpus=4)
        await passes(10)  # 0 to 270 seconds
        await vms.delete(other, reason="released")  # the other VM ends, and a new one starts
        late = await vms.obtain(session(SECOND_SESSION, task_id=TASK_B), scope="task", cpus=4)
        before = len(given)
        await passes(1)  # the new VM's first pass
        first = [vm for vm, _at in given[before:]]
        await passes(39)  # to 1470 seconds
        return stuck.id, other.id, late.id, first

    stuck, other, late, first = world.run(body)
    assert [vm for vm, _at in given].count(stuck) == 3  # one per code lifetime: at 0 s and once 600 s had passed twice
    assert [vm for vm, _at in given].count(other) == 1
    assert [vm for vm, _at in given].count(late) == 1
    assert first == [late]  # the new VM's first pass handed it its code
    assert not any("runner.workvm guest_link_deferred" in line for line in world.logs)
    assert stuck not in world.enrolled
    assert late in world.enrolled


def test_a_pass_cancelled_during_the_ask_that_carries_the_code_hands_nothing_over(world: World) -> None:
    """Review 2 of #2336 at 5bf70206, defect 2, and Review 1 of #2336 at aa314625, defect 1: the pass is cancelled
    while the VM's ask with the hub's code runs. The cancellation is no failed ask, and the code was not handed over:
    the VM is not linked. As the code may have reached the guest, no further code is asked for the VM within its
    lifetime (the next pass asks the VM with `list`); the first pass after it asks the hub again and hands that code."""
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, bool, list[str]]:
        _linking(world, vms, {}, asked)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        entered = asyncio.Event()
        plain = vms.deps.shell_for

        def hanging(_vm: WorkVm) -> Any:
            async def shell(*_args: Any, **_kwargs: Any) -> ShellResult:
                entered.set()
                await asyncio.sleep(3600)  # the ask with the code has not answered yet
                return ShellResult(0, b"[]\n", False)

            return shell

        vms.deps.shell_for = hanging
        running = asyncio.create_task(vms.health_pass())
        await entered.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        held = vm.id in vms.linked
        vms.deps.shell_for = plain
        await vms.health_pass()  # within the code's lifetime: no code
        within = list(asked)
        world.now += CODE_LIFE
        await vms.health_pass()  # the lifetime ended: a new code
        return vm.id, held, within

    vm_id, held, within = world.run(body)
    assert not held
    assert within == [vm_id]
    assert asked == [vm_id, vm_id]
    assert _asks(world, vm_id) == ["list", "guestlink.link"]  # the hanging ask went through the replaced shell
    assert world.guest_codes == [(vm_id, STDIN)]


def test_a_hub_without_the_link_route_is_asked_for_no_link_again_over_many_passes(world: World) -> None:
    """Review 2 of #2336 at 245e78c6, defect 1: the hub answers the ask for a link `404` (the switch went off at the
    hub, or an older hub), and its state read names no enrolled link of the VM, as such a hub names none. The VM is
    asked for no link again while it runs (`no_link_route`), whatever the following passes read, and is asked with
    `list` at every pass; once it is deleted nothing of it is kept."""
    calls: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, bool]:
        async def no_route(vm: WorkVm) -> GuestGrant | None:
            calls.append(vm.id)
            return None  # `service.HubLink.guest_link` on a `404`

        _linking(world, vms, {})
        vms.deps.guest_link = no_route
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        for _ in range(5):  # 0 to 120 seconds
            await vms.health_pass()
            world.now += timedelta(seconds=30)
        await vms.delete(vm, reason="released")
        await asyncio.gather(*vms.guest_ends)
        return vm.id, vm.id in vms.no_link_route

    vm_id, kept = world.run(body)
    assert calls == [vm_id]  # the first pass alone asked the hub
    assert _asks(world, vm_id) == ["list"] * 5
    assert world.guest_codes == []
    assert not kept


def test_a_vm_whose_probe_does_not_wait_is_asked_for_no_code_in_that_pass(world: World) -> None:
    """Review 2 of #2336 at 245e78c6, defect 2: a VM signed in with its code, then its own ask failed, so its probe
    of the next pass asks it at once and waits for no word; in that pass the hub names no enrolled link of it any
    more. No ask of that pass could carry a code, so the hub is asked for none; the probe of the next pass waits for
    its word and gets the one new code."""
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, list[str]]:
        _linking(world, vms, {}, asked)
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        await vms.health_pass()  # the first code: its guest signs in, the hub names the enrolled link
        await vms.health_pass()  # the hub names the enrolled link: asked with `list`
        world.helper_fail["list"] = ShellResult(124, b"", False)
        await vms.health_pass()  # its own ask fails: no own answer on record
        del world.helper_fail["list"]
        world.enrolled.discard(vm.id)  # the hub names no enrolled link of it any more
        await vms.health_pass()  # its probe asks at once and waits for no word: no code
        before = list(asked)
        await vms.health_pass()  # its probe waits for its word: the new code
        return vm.id, before

    vm_id, before = world.run(body)
    assert before == [vm_id]
    assert asked == [vm_id, vm_id]
    assert _asks(world, vm_id) == ["guestlink.link", "list", "list", "list", "guestlink.link"]
    assert world.guest_codes == [(vm_id, STDIN), (vm_id, STDIN)]


def test_an_ask_that_cannot_start_binds_its_code_and_another_vm_still_gets_one(world: World) -> None:
    """Review 2 of #2336 at 245e78c6, defect 3: the shell of one VM cannot even be started (`Deps.shell_for` raises),
    also for the ask that would carry its code. The code's end is recorded before the ask is prepared, so that VM costs
    one code within the code's lifetime, however many passes fail, and a VM started later gets its code in its first
    pass."""
    asked: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, str]:
        _linking(world, vms, {}, asked)
        broken = await vms.obtain(session(), scope="task", cpus=4)
        plain = vms.deps.shell_for

        def shell_for(vm: WorkVm) -> Any:
            if vm.id == broken.id:
                raise OSError("the shell cannot be started")
            return plain(vm)

        vms.deps.shell_for = shell_for
        for _ in range(4):  # 0 to 90 seconds, within the code's lifetime
            await vms.health_pass()
            world.now += timedelta(seconds=30)
        other = await vms.obtain(session(SECOND_SESSION, task_id=TASK_B), scope="task", cpus=4)
        for _ in range(2):  # its first pass hands its code, the next one reads its enrolled link
            await vms.health_pass()
            world.now += timedelta(seconds=30)
        return broken.id, other.id

    broken, other = world.run(body)
    assert asked == [broken, other]
    assert world.guest_codes == [(other, STDIN)]  # no ask of the broken VM ever ran
    failed = f"runner.workvm step_failed step=health_pass workvm_id={broken}"
    assert sum(line.startswith(failed) for line in world.logs) == 6


def test_a_missing_program_found_late_leaves_the_list_only_the_rest_of_the_asks_time(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2336 at 245e78c6, defect 4: a slow VM of an image without the guest's program answers the ask with
    the code `NO_GUEST_LINK` late. Its `list` in the same pass gets only what that call left of the one
    `HEALTH_TIMEOUT` of the ask, so the ask stays within the pass's time."""
    monkeypatch.setattr(manager, "HEALTH_TIMEOUT", 2.0)
    timeouts: list[tuple[str, float]] = []

    async def body(vms: WorkVms) -> tuple[str, bool]:
        _linking(world, vms, {}, [])
        vm = await vms.obtain(session(), scope="task", cpus=4)
        plain = vms.deps.shell_for

        def timed(given: WorkVm) -> Any:
            shell = plain(given)

            async def call(argv: Sequence[str], **kwargs: Any) -> ShellResult:
                command = "guestlink.link" if list(argv) == jobs.link_argv() else argv[-1]
                timeouts.append((command, kwargs["timeout"]))
                if command == "guestlink.link":
                    await asyncio.sleep(0.5)  # the VM is slow, and its image has no program
                    return ShellResult(NO_GUEST_LINK, b"", False)
                result: ShellResult = await shell(argv, **kwargs)
                return result

            return call

        vms.deps.shell_for = timed
        world.shell_calls.clear()
        await vms.health_pass()
        return vm.id, vm.id in vms.no_guest_link

    vm_id, missing = world.run(body)
    (link, first), (listed, rest) = timeouts
    assert (link, first) == ("guestlink.link", 2.0)  # the whole time of the ask
    assert listed == "list"
    assert rest > 0
    assert rest < 1.6  # what the slow first call left of it (at most 1.5), not a fresh 2.0
    assert missing
    assert _asks(world, vm_id) == ["list"]  # the `list` went through the kit's helper and answered


def test_a_cancelled_pass_without_the_links_ends_with_its_probes(world: World) -> None:
    """Review 2 of #2235 at 94bde651: a pass without the guest links (no link phase) is cancelled during an ask; it
    ends at once, and a cancelled ask is no failed one: the VM's silence does not start."""

    async def body(vms: WorkVms) -> tuple[bool, float]:
        vm = await vms.obtain(session(), scope="task", cpus=4)
        entered = asyncio.Event()
        plain = vms.deps.shell_for

        def hanging(_vm: WorkVm) -> Any:
            async def shell(*_args: Any, **_kwargs: Any) -> ShellResult:
                entered.set()
                await asyncio.sleep(3600)
                return ShellResult(0, b"[]\n", False)

            return shell

        vms.deps.shell_for = hanging
        loop = asyncio.get_running_loop()
        started = loop.time()
        running = asyncio.create_task(vms.health_pass())
        await entered.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        vms.deps.shell_for = plain
        return vm.id in vms.silent, loop.time() - started

    silent, took = world.run(body)
    assert not silent
    assert took < 1


def test_a_guest_links_that_is_no_boolean_calls_no_route_and_is_reported_once_per_change(world: World) -> None:
    """Review 2 of #2235 at fb6ceffa (ADR-820 §4 and §5, as `warm_pool`): a `guest_links` of the device state that is
    no boolean calls no route, as when it is off, and the device says so once (`decision_missing`); each later change
    of the switch is logged once as well."""
    called: list[str] = []
    switch = ["unreadable"]

    async def body(vms: WorkVms) -> None:
        _linking(world, vms, {})

        async def guest_states() -> dict[str, GuestState]:
            called.append("states")
            return {}

        vms.deps.guest_states = guest_states
        vms.deps.guest_links = lambda: switch[0] == "on"
        vms.deps.guest_links_unreadable = lambda: switch[0] == "unreadable"
        await vms.obtain(session(), scope="task", cpus=4)
        for state in ("unreadable", "unreadable", "on", "on", "off"):
            switch[0] = state
            await vms.health_pass()
            called.append(f"pass {state}")

    world.run(body)
    assert called == ["pass unreadable", "pass unreadable", "states", "pass on", "states", "pass on", "pass off"]
    assert [line for line in world.logs if line.startswith("runner.workvm guest_links ")] == [
        "runner.workvm guest_links state=unreadable cause=decision_missing",
        "runner.workvm guest_links state=on",
        "runner.workvm guest_links state=off",
    ]


def test_no_route_is_called_unless_the_device_state_names_the_links(world: World) -> None:
    """Decision 2 of Review 1: the default, an absent or false `guest_links` (the switch off, an organization's own
    device, an older hub): the runner calls neither route, and the ask of HOT-45 is unchanged."""
    called: list[str] = []

    async def body(vms: WorkVms) -> str:
        async def guest_states() -> dict[str, GuestState]:
            called.append("states")
            return {}

        async def guest_link(vm: WorkVm) -> GuestGrant | None:
            called.append("link")
            return GRANT

        vms.deps.guest_states, vms.deps.guest_link = guest_states, guest_link
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.shell_calls.clear()
        await vms.health_pass()
        await vms.health_pass()
        return vm.id

    vm_id = world.run(body)
    assert called == []
    assert _asks(world, vm_id) == ["list", "list"]
    assert not any("guest_link" in line for line in world.logs)


@pytest.mark.parametrize(
    ("desired", "named"),
    [
        (None, False),
        ({}, False),
        ({"guest_links": False}, False),
        ({"guest_links": "true"}, False),
        ({"guest_links": True}, True),
    ],
    ids=["no-state", "older-hub", "off", "no-boolean", "on"],
)
def test_only_a_true_guest_links_of_the_device_state_names_the_links(desired: Any, named: bool) -> None:
    assert service.guest_links_named(desired) is named
