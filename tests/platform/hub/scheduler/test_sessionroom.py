"""U-HUB-scheduler (ADR-3028, rule E-110): whether a session VM has room is the hub's judgement alone
(`agent_hub.scheduler.sessionroom`). The bounds are held here with fixed figures, read from a VM's row as the placement
reads it (`sessionvms`)."""

from __future__ import annotations

import inspect
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.agents.combinations import CLAUDE_CODE
from agent_hub.monitoring import read as monitoring
from agent_hub.scheduler import sessionroom, sessionvms
from agent_hub.scheduler.sessionroom import Figures

MIB = 1024 * 1024
Session = tuple[str, str, int, bool]
"""One session on the VM: its task, its state, the RAM it uses in MiB, whether the guest reports it."""
ONE: tuple[Session, ...] = (("a", "working", 900, True),)
TWO_TASKS: tuple[Session, ...] = (("a", "working", 900, True), ("a", "idle", 300, True), ("b", "working", 1100, True))
STARTING: tuple[Session, ...] = (("a", "working", 700, True), ("b", "agent_starting", 40, True))
UNREPORTED: tuple[Session, ...] = (("a", "working", 700, True), ("c", "requested", 0, False))


def takes(
    sessions: tuple[Session, ...] = (),
    *,
    size: tuple[int, int] = (4, 8192),
    free: int = 8192,
    load: float = 0.0,
    some: float = 0.0,
    full: float = 0.0,
) -> bool:
    """The hub's answer from the row `sessionvms.STATEMENT` gives for the VM."""
    body: dict[str, Any] = {
        "cpus": size[0],
        "memory": size[1],
        "available": free * MIB,
        "load": load,
        "some": some,
        "full": full,
        "young": False,
        "sessions": [
            [task, CLAUDE_CODE, state, used * MIB if reported else None, reported]
            for task, state, used, reported in sessions
        ],
    }
    figures = sessionvms._figures(body, 0)
    assert figures is not None
    return sessionroom.takes(figures)


@pytest.mark.parametrize(
    ("sessions", "size", "bound"),
    [
        ((), (1, 2048), 2048),  # nothing on it: the reserve alone, 2 GiB in a small VM
        ((), (4, 8192), 2048),
        ((), (12, 24576), 6144),  # a quarter of a large one
        (ONE, (4, 8192), 2048 + 900),  # one more task as large as the largest
        (TWO_TASKS, (4, 8192), 2048 + 1200),  # a task is all its sessions together
        (STARTING, (4, 8192), 2048 + 700 + 700),  # one that still starts keeps room of its own
        (UNREPORTED, (4, 8192), 2048 + 700 + 700),
    ],
)
def test_a_session_fits_as_long_as_the_reserve_stays_free(
    sessions: tuple[Session, ...], size: tuple[int, int], bound: int
) -> None:
    assert takes(sessions, size=size, free=bound)
    assert not takes(sessions, size=size, free=bound - 1)


def test_the_load_after_one_more_task_stays_below_its_bound() -> None:
    """0.85 per core: with one task on a 4-core VM the load after is twice the measured one."""
    assert takes(ONE, load=1.7)
    assert not takes(ONE, load=1.71)
    assert takes(load=3.4)
    assert not takes(load=3.41)


def test_a_vm_under_memory_pressure_takes_no_session() -> None:
    assert takes(ONE, some=0.1)
    assert not takes(ONE, some=0.11)
    assert not takes(ONE, full=0.01)


def test_the_constants_of_the_formula() -> None:
    assert (sessionroom.RESERVE_FRACTION, sessionroom.RESERVE_MIB) == (0.25, 2048)
    assert (sessionroom.PRESSURE_SOME, sessionroom.LOAD_MAX) == (0.1, 0.85)
    assert (sessionroom.PENDING_MIB, sessionroom.PENDING_LOAD) == (512, 0.5)
    assert timedelta(seconds=30) == sessionvms.AWAIT
    assert sessionvms.FRESH.total_seconds() == monitoring.STALE_SECONDS


def test_no_number_of_sessions_decides() -> None:
    """Forty small tasks fit where one more of their size leaves the reserve; two large ones do not."""
    small = Figures(4, 8192, 4096, tasks={f"t{n}": (90, 1) for n in range(40)})
    large = Figures(4, 8192, 4096, tasks={"a": (2100, 1), "b": (1900, 1)})
    assert sessionroom.takes(small)
    assert not sessionroom.takes(large)


@pytest.mark.parametrize(("size", "burst"), [((1, 2048), 1), ((2, 4096), 4), ((4, 8192), 7), ((12, 24576), 21)])
def test_a_new_vm_holds_a_burst_of_starts_by_the_same_formula(size: tuple[int, int], burst: int) -> None:
    """What a VM takes before any session on it is measured: the formula with each of them pending, at least one."""
    assert sessionroom.burst(*size) == burst
    assert [sessionroom.vms_for(count, *size) for count in (0, 1, burst, burst + 1)] == [0, 1, 1, 2]


def test_the_formula_takes_no_count() -> None:
    assert list(inspect.signature(sessionroom.takes).parameters) == ["vm"]
    assert not {name for name in Figures.__dataclass_fields__ if "session" in name or "slot" in name}
