"""The refusal of a VM's start as the device reports it (`agent_runner.vm.refused`, ADR-5880, VM-REFUSAL.md): the error
carries the figures, and only a hub that names `refusal_reports` gets the counter of the VMs being started."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import refused
from agent_runner.vm.lifecycle import VmManager

from .guests import Harness
from .test_choice import rows_only


def test_a_refusal_names_what_the_vm_needs_and_what_was_free() -> None:
    exc = refused.VmRefused("memory", 8400, -20)
    assert (exc.code, exc.name) == (refused.REASON, "memory")
    # a device with less than its reserve has nothing free, not a negative amount
    assert refused.refusal_of(exc) == {"resource": "memory", "need_mib": 8400, "free_mib": 0}


def test_only_a_shortage_of_memory_or_disk_carries_figures() -> None:
    """A start without a golden names none, and neither does one turned away for its turn: that is no shortage of the
    VM, so the hub stores nothing of it."""
    assert refused.refusal_of(refused.VmRefused("disk", 16384, 9000)) is not None
    assert refused.refusal_of(refused.VmRefused("turn", 8400, 100)) is None
    assert refused.refusal_of(RunnerError(refused.REASON, "golden")) is None


@pytest.mark.parametrize(
    ("desired", "reads"),
    [
        pytest.param({"refusal_reports": True}, True, id="this hub"),
        pytest.param({"refusal_reports": False}, False, id="named false"),
        pytest.param({"refusal_reports": "true"}, False, id="no boolean"),
        pytest.param({}, False, id="the hub of the release before"),
        pytest.param(None, False, id="no device state yet"),
    ],
)
def test_the_heartbeat_names_the_starting_vms_only_to_a_hub_that_reads_them(
    harness: Harness, desired: dict[str, Any] | None, reads: bool
) -> None:
    async def figures() -> dict[str, int]:
        return {"disk_container_free_mib": 300_000, refused.CONTAINER_STARTING: 16_384}

    async def body(manager: VmManager) -> Any:
        manager.env.desired = lambda: desired
        manager.env.figures = figures
        return await manager.report()

    report = harness.run(rows_only(body), reconcile=False)
    assert refused.reported(desired) is reads
    assert report["disk_container_free_mib"] == 300_000
    assert report.get(refused.CONTAINER_STARTING) == (16_384 if reads else None)
