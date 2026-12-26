"""A session beside a running VM of its workgroup is placed by the disk that is really free (ADR-2928,
`agent_hub.scheduler.core.Candidate.free_holds`), judged without a database.

Production, 2026-12-26: sessions waited while devices had hundreds of GiB of disk and RAM free, because the hub asked
for a whole new session VM beside the running one and took the free space less what every disk could take at most.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import RUNNING, STOPPED, Candidate, Capacity, Vm
from agent_hub.scheduler.diskroom import Reserved

GIB = 1024
RUNS = (Vm("vm-1", RUNNING, 3),)


def device(
    free_mib: int, growth_gib: int, size_gib: int = 926, *, vms: tuple[Vm, ...] = RUNS, **more: Any
) -> Candidate:
    """A device with this disk and plenty of RAM; each session lets expect one work VM of 15 GiB and 2 GiB of RAM."""
    capacity = {
        "vm_memory_budget_mib": 512 * GIB,
        "vm_memory_used_mib": 0,
        "vm_slots_total": 8,
        "vm_slots_free": 8,
        "pool_ready": 0,
        "memory_free_mib": 319 * GIB,
        diskroom.CONTAINER_FREE: free_mib,
        diskroom.CONTAINER_GROWTH: growth_gib * GIB,
        diskroom.CONTAINER_SIZE: size_gib * GIB,
    }
    known: dict[str, Any] = {
        "session_cpus": 4,
        "session_disk_mib": 60 * GIB,
        "work_disk_mib": 15 * GIB,
        "work_memory_mib": 2 * GIB,
    }
    return Candidate("d", True, Capacity.of(capacity), vms=vms, **{**known, **more})


def level(item: Candidate) -> int:
    return item.fit(expect_work=True).level


@pytest.mark.parametrize(
    ("free_gib", "growth_gib", "size_gib", "pending"),
    [
        (1503, 1061, 7400, 25),  # the device that closed at 25 pending sessions with 1503 GiB free
        (512, 456, 926, 10),  # 56 GiB of room by the worst case: never enough for a session VM and a work VM
        (512, 487, 926, 10),  # 25 GiB
    ],
)
def test_the_waiting_sessions_are_placed_beside_the_running_vm(
    free_gib: int, growth_gib: int, size_gib: int, pending: int
) -> None:
    waiting = device(free_gib * GIB, growth_gib, size_gib, pending=pending)
    assert not waiting.disk_fits(1, waiting.expected_work_vms() * waiting.work_disk_mib)  # the rule before refused it
    assert level(waiting) == 1
    # a workgroup without a running VM there needs a whole new session VM: the worst case decides, as before
    assert level(device(free_gib * GIB, growth_gib, size_gib, pending=pending, vms=())) == 0
    stopped = (Vm("vm-1", STOPPED, 0, 60 * GIB),)
    assert level(device(free_gib * GIB, growth_gib, size_gib, pending=pending, vms=stopped)) == 0


def test_a_disk_that_really_runs_short_takes_no_new_session() -> None:
    """The limit to the MiB: the reserve and the session's work VM must be free, whatever CPU and RAM are free."""
    reserve = 926 * GIB // 10
    growth = 900
    assert level(device(reserve + 15 * GIB, growth)) == 1
    assert level(device(reserve + 15 * GIB - 1, growth)) == 0
    # with every session already placed there the next one needs more
    assert level(device(reserve + 15 * GIB, growth, pending=1)) == 0
    assert level(device(reserve + 30 * GIB, growth, pending=1)) == 1
    # a session that lets expect no work VM (a child, a resume) is held back by the reserve as well
    assert device(reserve, growth).fit().level == 1
    assert device(reserve - 1, growth).fit().level == 0
    # a small container keeps 20 GiB
    assert level(device(35 * GIB, growth, 100)) == 1
    assert level(device(35 * GIB - 1, growth, 100)) == 0


def test_what_the_hub_promised_there_is_not_free() -> None:
    free = 926 * GIB // 10 + 100 * GIB
    assert level(device(free, 900, reserved=Reserved(work_mib=85 * GIB))) == 1
    assert level(device(free, 900, reserved=Reserved(work_mib=85 * GIB + 1))) == 0


def test_figures_that_say_nothing_are_never_read_as_free() -> None:
    """Without measured figures, with incomplete ones and beside a reservation judged against other figures nothing is
    free by this rule."""
    figures = {diskroom.CONTAINER_FREE: 500 * GIB, diskroom.CONTAINER_GROWTH: 0}
    assert diskroom.really_free_mib(figures) == 480 * GIB
    assert diskroom.really_free_mib({}) is None
    assert diskroom.really_free_mib({diskroom.CONTAINER_FREE: 500 * GIB}) is None
    other = Reserved(image_figures=((diskroom.CONTAINER_FREE, 1),))
    assert diskroom.really_free_mib(figures, other) is None
