"""U-RUN-workvm tasks: daemon task `workvm` (13-work-vm.md section 7): reconciliation, then the idle pass every
`INTERVAL` seconds until the daemon stops; at once done on a device without work VMs."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.failplace import PassAlarm
from agent_runner.registry import TaskSpec
from agent_runner.workvm import checkkeep, proof, tasks

ROUND = [
    "volume_pass",
    "browser_idle_pass",
    "run_sessions_pass",
    "idle_pass",
    "give_back_pass",
    "pressure_pass",
    "slot_pass",
    "sweep",
    "space_pass",
    "pool_pass",
    "run_files_pass",
    "remains_pass",
]
"""The passes of one round of the task `workvm`, in their order."""


class FakeWorkVms:
    def __init__(self, stopping: asyncio.Event, passes: int) -> None:
        self.stopping = stopping
        self.passes = passes
        self.calls: list[str] = []
        self.pool_wanted = asyncio.Event()
        self.lines: list[str] = []
        self.deps = SimpleNamespace(log=self.lines.append, now=lambda: datetime.now(UTC))
        self.kept_checks: dict[str, datetime] = {}
        self.alarm = PassAlarm(self.lines.append, "workvm")
        self.runs_reconciled = False
        self.reconciled = False
        self.fail: set[str] = set()
        self.taken_up = asyncio.Event()

    async def check_volume(self) -> bool:
        self.calls.append("check_volume")
        return True

    async def left_over(self) -> list[str]:
        self.calls.append("left_over")
        return ["wvm-left"]

    async def reconcile(self, left: list[str]) -> None:
        assert left == ["wvm-left"]  # only what was live before the test runs were reconciled
        self.calls.append("reconcile")
        self.reconciled = True

    async def volume_pass(self) -> bool:
        self.calls.append("volume_pass")
        return True

    async def guard_pass(self) -> list[str]:
        self.calls.append("guard_pass")
        return []

    async def idle_pass(self) -> list[str]:
        self.calls.append("idle_pass")
        if "idle_pass" in self.fail:
            raise PermissionError(13, "Permission denied", "/secret/path")
        return []

    async def give_back_pass(self) -> list[str]:
        self.calls.append("give_back_pass")
        return []

    async def pressure_pass(self) -> int:
        self.calls.append("pressure_pass")
        return 0

    async def slot_pass(self) -> list[str]:
        self.calls.append("slot_pass")
        return []

    async def sweep(self) -> int:
        self.calls.append("sweep")
        return 0

    async def space_pass(self) -> int:
        self.calls.append("space_pass")
        return 0

    async def pool_pass(self) -> int:
        self.calls.append("pool_pass")
        if self.calls.count("pool_pass") == self.passes:
            self.stopping.set()
        return 0


class FakeRuns:
    keep = None

    def __init__(self, workvms: FakeWorkVms) -> None:
        self.workvms = workvms

    async def reconcile(self) -> int:
        self.workvms.calls.append("runs")
        return 0

    async def ended_pass(self) -> list[str]:
        self.workvms.calls.append("run_sessions_pass")
        return []

    async def files_pass(self) -> int:
        self.workvms.calls.append("run_files_pass")
        return 0

    async def remains_pass(self) -> None:
        self.workvms.calls.append("remains_pass")

    async def untaken_pass(self) -> None:
        self.workvms.calls.append("untaken_pass")


class FakeBrowsers:
    def __init__(self, workvms: FakeWorkVms) -> None:
        self.workvms = workvms

    async def idle_pass(self) -> list[str]:
        self.workvms.calls.append("browser_idle_pass")
        return []


@pytest.fixture(autouse=True)
def runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "runs_of", lambda context, workvms: FakeRuns(workvms))
    monkeypatch.setattr(tasks, "browsers_of", lambda context, workvms: FakeBrowsers(workvms))


def test_task_is_registered() -> None:
    assert [
        TaskSpec("workvm", tasks.run_workvm),
        TaskSpec("workvm_guard", tasks.run_workvm_guard),
        TaskSpec("workvm_health", tasks.run_workvm_health),
        TaskSpec("workvm_disk", tasks.run_workvm_disk),
        TaskSpec("workvm_placed", tasks.run_workvm_placed),
        TaskSpec("workvm_untaken", tasks.run_workvm_untaken),
        TaskSpec("workvm_proof", tasks.run_workvm_proof),
    ] == tasks.TASKS


def test_without_work_vms_the_task_ends_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "workvms_for", lambda context: None)
    context = SimpleNamespace(stopping=None)
    assert asyncio.run(tasks.run_workvm(context)) is None
    assert asyncio.run(tasks.run_workvm_guard(context)) is None
    assert asyncio.run(tasks.run_workvm_health(context)) is None
    assert asyncio.run(tasks.run_workvm_disk(context)) is None
    assert asyncio.run(tasks.run_workvm_placed(context)) is None
    assert asyncio.run(tasks.run_workvm_untaken(context)) is None
    assert asyncio.run(tasks.run_workvm_proof(context)) is None
    # work VMs without the hub's placements (a standalone harness): nothing to hold against its word
    monkeypatch.setattr(tasks, "workvms_for", lambda context: SimpleNamespace(deps=SimpleNamespace(placed=None)))
    assert asyncio.run(tasks.run_workvm_placed(context)) is None


def test_the_task_of_the_placed_vms_settles_them_every_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    """ML-18: a task of its own, so another device never delays the passes of this device's VMs; a failing round is
    logged and the next one runs."""
    monkeypatch.setattr(tasks, "INTERVAL", 0.01)
    lines: list[str] = []

    async def run() -> int:
        stopping = asyncio.Event()
        rounds: list[Any] = []

        class Placed:
            async def settle(self, workvms: Any) -> list[str]:
                rounds.append(workvms)
                if len(rounds) == 3:
                    stopping.set()
                if len(rounds) == 1:
                    raise OSError("the first round fails")
                return []

        workvms = SimpleNamespace(
            deps=SimpleNamespace(log=lines.append, placed=Placed()), alarm=PassAlarm(lines.append, "workvm")
        )
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        await asyncio.wait_for(tasks.run_workvm_placed(SimpleNamespace(stopping=stopping)), 5)
        assert rounds == [workvms] * 3
        return len(rounds)

    assert asyncio.run(run()) == 3
    assert any("placed_pass" in line for line in lines)


@pytest.mark.parametrize("hangs", ["left_over", "volume_pass", "idle_pass"])
def test_the_guard_looks_at_the_boundary_while_another_pass_hangs(monkeypatch: pytest.MonkeyPatch, hangs: str) -> None:
    """Review 1 of #3224: the guard shared one loop with the other passes, so one that hung on the store before the
    boundary failed kept every VM running. Also a start reconciliation that hangs holds it up only for one interval."""
    monkeypatch.setattr(tasks, "INTERVAL", 0.01)

    async def run() -> list[str]:
        stopping = asyncio.Event()
        workvms = FakeWorkVms(stopping, passes=99)
        never = asyncio.Event()

        async def hang() -> None:
            await never.wait()

        setattr(workvms, hangs, hang)
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        context = SimpleNamespace(stopping=stopping)
        running = [asyncio.create_task(run(context)) for run in (tasks.run_workvm, tasks.run_workvm_guard)]
        async with asyncio.timeout(5):
            while workvms.calls.count("guard_pass") < 3:
                await asyncio.sleep(0.01)
        stopping.set()
        never.set()
        await asyncio.wait(running, timeout=5)
        return workvms.calls

    assert asyncio.run(run()).count("guard_pass") >= 3


@pytest.mark.parametrize("hangs", ["left_over", "idle_pass", "files_pass"])
def test_the_vms_nobody_took_up_are_looked_at_while_another_pass_hangs(
    monkeypatch: pytest.MonkeyPatch, hangs: str
) -> None:
    """Red before: this look was the last step of the other task's round, so one that hung on a disk kept such a VM for
    as long, beyond its lifetime."""
    monkeypatch.setattr(tasks, "INTERVAL", 0.01)
    monkeypatch.setattr(tasks, "UNTAKEN_INTERVAL", 0.01)

    async def run() -> list[str]:
        stopping, never, hanging = asyncio.Event(), asyncio.Event(), asyncio.Event()
        workvms = FakeWorkVms(stopping, passes=99)
        runs = FakeRuns(workvms)

        async def hang() -> None:
            hanging.set()
            await never.wait()

        setattr(runs if hangs == "files_pass" else workvms, hangs, hang)
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        monkeypatch.setattr(tasks, "runs_of", lambda context, found: runs)
        context = SimpleNamespace(stopping=stopping)
        running = [asyncio.create_task(run(context)) for run in (tasks.run_workvm, tasks.run_workvm_untaken)]
        async with asyncio.timeout(5):
            await hanging.wait()
            seen = workvms.calls.count("untaken_pass")
            while workvms.calls.count("untaken_pass") < seen + 3:
                await asyncio.sleep(0.01)
        stopping.set()
        for task in running:
            task.cancel()
        await asyncio.wait(running, timeout=5)
        return workvms.calls

    assert asyncio.run(run()).count("untaken_pass") >= 3


def test_the_first_round_of_the_guard_follows_the_start_reconciliation(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test run left over from the old daemon keeps its log before the guard may delete its VM."""

    async def run() -> list[str]:
        stopping = asyncio.Event()
        workvms = FakeWorkVms(stopping, passes=1)
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        context = SimpleNamespace(stopping=stopping)
        guard = asyncio.create_task(tasks.run_workvm_guard(context))
        await asyncio.sleep(0.05)
        assert workvms.calls == []
        workvms.taken_up.set()
        while not workvms.calls:
            await asyncio.sleep(0.01)
        stopping.set()
        await asyncio.wait_for(guard, 5)
        return workvms.calls

    assert asyncio.run(run()) == ["guard_pass"]


def test_the_guard_does_not_wait_an_interval_for_a_reconciliation_that_is_over(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #3254: no test failed when the task `workvm` did not tell the guard that its first try is over."""

    async def run() -> list[str]:
        stopping = asyncio.Event()
        workvms = FakeWorkVms(stopping, passes=99)
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        context = SimpleNamespace(stopping=stopping)
        running = [asyncio.create_task(run(context)) for run in (tasks.run_workvm, tasks.run_workvm_guard)]
        async with asyncio.timeout(10):  # the interval is a minute
            while "guard_pass" not in workvms.calls:
                await asyncio.sleep(0.01)
        stopping.set()
        await asyncio.wait(running, timeout=5)
        return workvms.calls

    calls = asyncio.run(run())
    assert calls.index("reconcile") < calls.index("guard_pass")


def test_the_health_task_asks_every_interval_until_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    """HOT-45: its own task, so the alarm never waits behind the slower passes."""
    monkeypatch.setattr(tasks, "HEALTH_INTERVAL", 0.01)

    async def run() -> int:
        stopping = asyncio.Event()
        passes: list[int] = []

        class Health:
            deps = SimpleNamespace(log=print)
            alarm = PassAlarm(print, "workvm")

            async def health_pass(self) -> None:
                passes.append(1)
                if len(passes) == 3:
                    stopping.set()
                if len(passes) == 1:
                    raise OSError("the first pass fails; the task goes on")  # HOT-59

        monkeypatch.setattr(tasks, "workvms_for", lambda context: Health())
        await asyncio.wait_for(tasks.run_workvm_health(SimpleNamespace(stopping=stopping)), 5)
        return len(passes)

    assert asyncio.run(run()) == 3


def test_reconcile_then_idle_passes_until_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "INTERVAL", 0.01)

    async def run() -> list[str]:
        stopping = asyncio.Event()
        workvms = FakeWorkVms(stopping, passes=3)
        context: Any = SimpleNamespace(stopping=stopping)
        monkeypatch.setattr(tasks, "workvms_for", lambda found: workvms if found is context else None)
        await asyncio.wait_for(tasks.run_workvm(context), 5)
        return workvms.calls

    assert asyncio.run(run()) == [
        "check_volume",
        "left_over",
        "runs",
        "reconcile",
        *ROUND * 3,
    ]


def test_a_failing_pass_is_logged_with_its_place_and_the_round_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """HOT-59: a `PermissionError` of one pass ended the task, and with it every other pass of the round."""
    monkeypatch.setattr(tasks, "INTERVAL", 0.01)

    async def run() -> FakeWorkVms:
        stopping = asyncio.Event()
        workvms = FakeWorkVms(stopping, passes=2)
        workvms.fail.add("idle_pass")
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        await asyncio.wait_for(tasks.run_workvm(SimpleNamespace(stopping=stopping)), 5)
        return workvms

    workvms = asyncio.run(run())
    assert workvms.calls.count("pool_pass") == 2
    failed, alarm, again = workvms.lines  # the alarm once, the failure of every round in the log
    assert failed.startswith("runner.workvm pass_failed pass=idle_pass error=PermissionError errno=EACCES at=")
    assert "test_tasks.py" in failed
    assert "secret" not in failed
    assert alarm.startswith("runner.alert pass_failing area=workvm pass=idle_pass error=PermissionError errno=EACCES")
    assert again.startswith("runner.workvm pass_failed pass=idle_pass ")


def test_the_vms_of_the_kept_checks_are_named_before_the_look_at_what_is_left_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reconciliation deletes every CI VM nobody named, so a running check would go with the restart."""

    async def spare(workvms: Any, keep: Any) -> None:
        assert keep is None  # the folder of the test runs
        workvms.calls.append("spare")

    monkeypatch.setattr(checkkeep, "spare", spare)

    async def run() -> list[str]:
        stopping = asyncio.Event()
        stopping.set()
        workvms = FakeWorkVms(stopping, passes=0)
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        for _ in range(2):  # a restart of the task alone names nothing again
            await tasks.run_workvm(SimpleNamespace(stopping=stopping))
        return workvms.calls

    again = ["check_volume", "left_over"]
    assert asyncio.run(run()) == [*again, "runs", "spare", "reconcile", *again]


def test_a_restart_of_the_task_does_not_reconcile_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """HOT-59: the restarted task took the starts in flight for leftovers of the old daemon and deleted them."""

    async def run() -> list[str]:
        stopping = asyncio.Event()
        stopping.set()
        workvms = FakeWorkVms(stopping, passes=0)
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        await tasks.run_workvm(SimpleNamespace(stopping=stopping))
        await tasks.run_workvm(SimpleNamespace(stopping=stopping))
        return workvms.calls

    assert asyncio.run(run()) == ["check_volume", "left_over", "runs", "reconcile", "check_volume", "left_over"]


def test_a_reconciliation_left_unfinished_is_tried_again_each_round(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "INTERVAL", 0.01)

    async def run() -> list[str]:
        stopping = asyncio.Event()
        workvms = FakeWorkVms(stopping, passes=2)
        settled = iter([False, False, True])

        async def reconcile(left: list[str]) -> None:
            workvms.calls.append("reconcile")
            workvms.reconciled = next(settled)

        workvms.reconcile = reconcile  # type: ignore[method-assign]
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        await asyncio.wait_for(tasks.run_workvm(SimpleNamespace(stopping=stopping)), 5)
        return workvms.calls

    calls = asyncio.run(run())
    assert calls.count("reconcile") == 3
    tries = [index for index, call in enumerate(calls) if call == "reconcile"]
    # the round's look at the volume comes first, then the retry (it reads that look)
    assert calls[tries[1] - 2 : tries[1] + 2] == ["volume_pass", "left_over", "reconcile", "browser_idle_pass"]
    assert calls.count("browser_idle_pass") == 2


def test_the_test_runs_wait_for_the_volume_and_the_vm_reconciliation_waits_for_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HOT-25: `TestRuns.reconcile` answers None while the volume of the slot homes is away; each round asks again, and
    the work VM reconciliation, which deletes the run VMs, runs only after it kept their logs."""
    monkeypatch.setattr(tasks, "INTERVAL", 0.01)
    answers = iter([None, None, 0])

    class HeldRuns(FakeRuns):
        async def reconcile(self) -> int | None:  # type: ignore[override]
            self.workvms.calls.append("runs")
            return next(answers)

    monkeypatch.setattr(tasks, "runs_of", lambda context, workvms: HeldRuns(workvms))

    async def run() -> list[str]:
        stopping = asyncio.Event()
        workvms = FakeWorkVms(stopping, passes=3)
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        await asyncio.wait_for(tasks.run_workvm(SimpleNamespace(stopping=stopping)), 5)
        return workvms.calls

    # the look at the volume comes first in every round: the retries read it (review 1 of HOT-25)
    assert asyncio.run(run()) == [
        "check_volume",
        "left_over",
        "runs",
        "volume_pass",
        "runs",
        *ROUND[1:],
        "volume_pass",
        "runs",
        "left_over",
        "reconcile",
        *ROUND[1:],
        *ROUND,
    ]


def test_a_stop_during_the_wait_ends_the_task_without_another_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "INTERVAL", 60.0)

    async def run() -> list[str]:
        stopping = asyncio.Event()
        workvms = FakeWorkVms(stopping, passes=0)
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        task = asyncio.ensure_future(tasks.run_workvm(SimpleNamespace(stopping=stopping)))
        for _ in range(5):
            await asyncio.sleep(0)
        stopping.set()
        await asyncio.wait_for(task, 5)
        return workvms.calls

    assert asyncio.run(run()) == [
        "check_volume",
        "left_over",
        "runs",
        "reconcile",
        *ROUND,
    ]


def test_a_stopped_daemon_reconciles_only(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> list[str]:
        stopping = asyncio.Event()
        stopping.set()
        workvms = FakeWorkVms(stopping, passes=0)
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        await tasks.run_workvm(SimpleNamespace(stopping=stopping))
        return workvms.calls

    assert asyncio.run(run()) == ["check_volume", "left_over", "runs", "reconcile"]


def test_an_assigned_pool_entry_refills_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "INTERVAL", 60.0)

    async def run() -> list[str]:
        stopping = asyncio.Event()
        workvms = FakeWorkVms(stopping, passes=2)
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        task = asyncio.ensure_future(tasks.run_workvm(SimpleNamespace(stopping=stopping)))
        for _ in range(5):
            await asyncio.sleep(0)
        workvms.pool_wanted.set()
        await asyncio.wait_for(task, 5)
        return workvms.calls

    assert asyncio.run(run()) == [
        "check_volume",
        "left_over",
        "runs",
        "reconcile",
        *ROUND * 2,
    ]


def test_the_disk_task_asks_the_wrappers_every_interval_until_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1855: the slots' wrappers are asked in a task of their own, outside every lock; a failing pass never ends it."""
    monkeypatch.setattr(tasks, "DISK_INTERVAL", 0.01)

    async def run() -> int:
        stopping = asyncio.Event()
        passes: list[int] = []

        async def refresh_disk() -> int:
            passes.append(1)
            if len(passes) == 3:
                stopping.set()
            if len(passes) == 1:
                raise OSError("the first pass fails; the task goes on")
            return 1

        class Disk:
            deps = SimpleNamespace(log=print, refresh_disk=refresh_disk)
            alarm = PassAlarm(print, "workvm")

        monkeypatch.setattr(tasks, "workvms_for", lambda context: Disk())
        await asyncio.wait_for(tasks.run_workvm_disk(SimpleNamespace(stopping=stopping)), 5)
        return len(passes)

    assert asyncio.run(run()) == 3


def test_the_proof_task_answers_every_interval_until_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "PROOF_INTERVAL", 0.01)

    async def run() -> int:
        stopping = asyncio.Event()
        workvms = SimpleNamespace(deps=SimpleNamespace(log=print), alarm=PassAlarm(print, "workvm"))
        asked: list[Any] = []

        async def answer(found: Any) -> None:
            asked.append(found)
            if len(asked) == 3:
                stopping.set()
            if len(asked) == 1:
                raise OSError("the first pass fails; the task goes on")

        monkeypatch.setattr(proof, "answer", answer)
        monkeypatch.setattr(tasks, "workvms_for", lambda context: workvms)
        await asyncio.wait_for(tasks.run_workvm_proof(SimpleNamespace(stopping=stopping)), 5)
        assert asked == [workvms] * 3
        return len(asked)

    assert asyncio.run(run()) == 3
