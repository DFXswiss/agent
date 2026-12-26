"""U-HUB-scheduler (ADR-3028): the hub judges the room of a session VM by the formula and the constants of the runner's
check before the placement (`agent_runner.vm.room.judge`): the same figures give the same answer in both."""

from __future__ import annotations

import inspect
import itertools
from typing import Any

import pytest

from agent_hub.agents.combinations import CLAUDE_CODE
from agent_hub.monitoring import read as monitoring
from agent_hub.placement import density
from agent_hub.scheduler import sessionroom, sessionvms
from agent_hub.scheduler.sessionroom import Figures
from agent_runner import config as runner_config
from agent_runner.metrics.memory import VmMemory
from agent_runner.metrics.parsers import GuestMetrics, GuestSession
from agent_runner.vm import lifecycle, room

MIB = 1024 * 1024
Session = tuple[str, str, int, bool]
"""One session on the VM: its task, its state, the RAM it uses in MiB, whether the guest reports it."""
GROUPS: dict[str, tuple[Session, ...]] = {
    "empty": (),
    "one": (("a", "working", 900, True),),
    "two tasks": (("a", "working", 900, True), ("a", "idle", 300, True), ("b", "working", 1100, True)),
    "a tie": (("a", "working", 600, True), ("b", "working", 300, True), ("b", "idle", 300, True)),
    "starting": (("a", "working", 700, True), ("b", "agent_starting", 40, True)),
    "starting and large": (("a", "working", 700, True), ("b", "agent_starting", 512, True)),
    "unreported": (("a", "working", 700, True), ("c", "requested", 0, False), ("d", "vm_ready", 0, False)),
    "full": tuple((f"t{n}", "working", 450, True) for n in range(12)),
}


def _runner(size: tuple[int, int], free: int, load: float, psi: tuple[float, float], group: str) -> bool:
    """The runner's answer (no swap in use, the VM's disk free: the two figures the hub does not have)."""
    cpus, memory = size
    sessions = GROUPS[group]
    ids = [f"0193000a-0000-7000-8000-{n:012d}" for n in range(len(sessions))]
    some, full = psi
    metrics = GuestMetrics(
        {
            "mem_total_bytes": memory * MIB,
            "mem_used_bytes": (memory - free) * MIB,
            "disk_total_bytes": 60 * 1024 * MIB,
            "disk_used_bytes": 0,
        },
        load,
        tuple(
            GuestSession(ids[n], state, {"mem_current_bytes": used * MIB})
            for n, (_task, state, used, reported) in enumerate(sessions)
            if reported
        ),
        VmMemory(
            total_bytes=memory * MIB,
            available_bytes=free * MIB,
            psi_some_avg10=some,
            psi_some_avg60=some,
            psi_full_avg10=full,
            psi_full_avg60=full,
            swap_used_bytes=0,
        ),
    )
    tasks = {ids[n]: session[0] for n, session in enumerate(sessions)}
    default = runner_config._INTEGERS["VM_LOAD_MAX_PERCENT"][0] / 100
    return room.judge(metrics, cpus, default, tasks).fits


def _hub(size: tuple[int, int], free: int, load: float, psi: tuple[float, float], group: str) -> bool:
    """The hub's answer from the row `sessionvms.STATEMENT` gives for the same VM."""
    body: dict[str, Any] = {
        "cpus": size[0],
        "memory": size[1],
        "available": free * MIB,
        "load": load,
        "some": psi[0],
        "full": psi[1],
        "young": False,
        "sessions": [
            [task, CLAUDE_CODE, state, used * MIB if reported else None, reported]
            for task, state, used, reported in GROUPS[group]
        ],
    }
    figures = sessionvms._figures(body, 0)
    assert figures is not None
    return sessionroom.takes(figures)


@pytest.mark.parametrize("group", list(GROUPS))
def test_the_hub_and_the_runner_answer_alike(group: str) -> None:
    answers = set()
    grid = itertools.product(
        ((1, 2048), (4, 8192), (12, 24576)),
        (0, 1024, 2047, 2048, 2560, 3072, 3400, 4096, 8192),
        (0.0, 0.8, 1.7, 2.9, 3.4, 3.5, 10.0),
        ((0.0, 0.0), (0.1, 0.0), (0.11, 0.0), (0.0, 0.01)),
    )
    for size, free, load, psi in grid:
        if free > size[1]:
            continue
        runner = _runner(size, free, load, psi, group)
        assert _hub(size, free, load, psi, group) is runner, (size, free, load, psi)
        answers.add(runner)
    assert answers == {True, False}  # the grid saw both answers


def test_the_constants_are_the_runners() -> None:
    assert (sessionroom.RESERVE_FRACTION, sessionroom.RESERVE_MIB) == (room.RESERVE_FRACTION, room.RESERVE_MIB)
    assert sessionroom.PRESSURE_SOME == room.PRESSURE_SOME_THRESHOLD
    assert (sessionroom.PENDING_MIB, sessionroom.PENDING_LOAD) == (room.PENDING_MIB, room.PENDING_LOAD)
    assert sessionroom.LOAD_MAX * 100 == runner_config._INTEGERS["VM_LOAD_MAX_PERCENT"][0]
    assert frozenset(sessionvms.STARTING) == room.STARTING
    assert sessionvms.AWAIT.total_seconds() == lifecycle.JOIN_WAIT_S
    assert sessionvms.FRESH.total_seconds() == monitoring.STALE_SECONDS
    assert density.OPEN_TARGETS is sessionroom.OPEN_TARGETS


def test_no_number_of_sessions_decides() -> None:
    """Forty small tasks fit where one more of their size leaves the reserve; two large ones do not."""
    small = Figures(4, 8192, 4096, tasks={f"t{n}": (90, 1) for n in range(40)})
    large = Figures(4, 8192, 4096, tasks={"a": (2100, 1), "b": (1900, 1)})
    assert sessionroom.takes(small)
    assert not sessionroom.takes(large)


@pytest.mark.parametrize(("size", "burst"), [((1, 2048), 1), ((2, 4096), 4), ((4, 8192), 7), ((12, 24576), 21)])
def test_a_new_vm_holds_a_burst_of_starts_by_the_same_formula(size: tuple[int, int], burst: int) -> None:
    """What a VM takes before any session on it is measured: the formula with every one of them pending, at least one."""
    assert sessionroom.burst(*size) == burst
    assert [sessionroom.vms_for(count, *size) for count in (0, 1, burst, burst + 1)] == [0, 1, 1, 2]


def test_the_formula_takes_no_count() -> None:
    assert list(inspect.signature(sessionroom.takes).parameters) == ["vm"]
    assert not {name for name in Figures.__dataclass_fields__ if "session" in name or "slot" in name}
