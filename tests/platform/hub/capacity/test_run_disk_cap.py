"""The capped disk of the VM of a CI check (ADR-1085 addendum of 2026-12-22, contracts/changes/ADR-1085-run-disk.md).

The cap applies to the VM of a CI check only; the test VM of a `test.run` keeps the disk of its cores on both sides.

The scene of production on 2026-12-22 at 13:51 UTC: the operator's CI device 01a20903 (class M5) measured 1362174 MiB
free in its VM container and a growth of 1314720 MiB - about 11 CI VMs of 8 cores, each cloned at the 120 GiB of its
cores although a check writes a few GiB. The room the hub judges (free less growth) was 47454 MiB; less its
reservations, not even the 15 GiB of a one-core work VM fit, and work VMs and CI checks ended `workvm_unavailable` after
300 s. With the cap, the same VMs with the same written bytes are clones of the class's `run_disk_gib` (15 GiB): the
runner's measured growth counts that, and both rooms - the work start (`disk.judge`) and the session placement
(`diskroom.session_room_mib`) - hold a one-core work VM and a four-core session VM again.
"""

from __future__ import annotations

from agent_hub import vm_size as hub_size
from agent_hub.capacity import disk, starts
from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import Capacity
from agent_runner import vm_size as runner_size
from agent_runner.vm import diskfit
from agent_runner.workvm.manager import CI_SCOPE, RUN_SCOPE, clone_gib, run_cap_gib
from tests.platform.hub.capacity.test_moves import ROOM

MIB = 1024 * 1024
GIB_MIB = 1024
CLASS = "M5"
FREE_MIB = 1362174
"""`disk_container_free_mib` of 01a20903 at 13:51 UTC."""
GROWTH_MIB = 1314720
"""`disk_container_growth_mib` of 01a20903 at 13:51 UTC."""
CI_VMS = 11
CI_CPUS = 8
BASE_GIB = 15
"""The work image's clone base (ADR-1085 addendum of 2026-12-19, point 2)."""
CORES_GIB = runner_size.CLASSES[CLASS].size(CI_CPUS).disk_gib  # type: ignore[union-attr]
"""The disk of the cores of such a check on M5: 120 GiB."""
WRITTEN_MIB = (CI_VMS * CORES_GIB * GIB_MIB - GROWTH_MIB) // CI_VMS
"""What each CI VM wrote on its own at 13:51 UTC, as the figures give it: the growth is its nominal disk less it."""


def figures(disk_gib: int) -> dict[str, int]:
    """The heartbeat's disk figures of 01a20903 with its 11 CI VMs cloned at `disk_gib`, each with `WRITTEN_MIB` of
    its own (`diskfit.figures`, the runner's measurement)."""
    disks = [
        diskfit.Disk(disk_gib * 1024 * MIB, (BASE_GIB * GIB_MIB + WRITTEN_MIB) * MIB, True, BASE_GIB * GIB_MIB * MIB)
        for _ in range(CI_VMS)
    ]
    found = diskfit.figures(FREE_MIB * MIB, None, disks)
    assert found is not None
    return {**ROOM, **found.heartbeat(), disk.BASE: BASE_GIB * GIB_MIB, disk.RECLAIM: 0}


def ci_clone_gib() -> int:
    """The disk the runner gives the clone of a CI check of 8 cores on M5 (`WorkVms._clone_gib`)."""
    return clone_gib(CORES_GIB, BASE_GIB, run_cap_gib(CI_SCOPE, CLASS))


def test_the_figures_of_13_51_are_eleven_ci_vms_at_the_disk_of_their_cores() -> None:
    """The scene as it was: at 120 GiB per CI VM the measured growth is exactly production's; with one more CI check of
    8 cores granted since the measurement (its grant reserved the disk of its cores, `diskroom.reservations`) neither a
    one-core work VM nor a four-core session VM fits - the waits of 13:26, 13:37 and 13:47 UTC."""
    measured = figures(CORES_GIB)
    assert measured[diskroom.CONTAINER_GROWTH] == GROWTH_MIB
    granted = diskroom.Reserved(work_mib=CORES_GIB * GIB_MIB)
    assert disk.judge(Capacity.of(measured), disk.need_mib(1, CLASS), reserved=granted) == disk.LATER
    room = diskroom.session_room_mib(measured, granted)
    assert room is not None
    assert room < hub_size.disk_gib(4, CLASS) * GIB_MIB


def test_a_ci_vm_is_cloned_at_the_cap_whatever_its_cores() -> None:
    assert run_cap_gib(CI_SCOPE, CLASS) == runner_size.run_disk_gib(CLASS) == 15
    assert run_cap_gib("task", CLASS) is None  # an ordinary work VM keeps the disk of its cores
    assert run_cap_gib(RUN_SCOPE, CLASS) is None  # and so does the test VM of a test.run
    assert ci_clone_gib() == 15
    assert clone_gib(CORES_GIB, BASE_GIB, None) == CORES_GIB
    # Lima never shrinks a clone: a base larger than the cap gives its own disk, which the row books and growth counts
    assert clone_gib(CORES_GIB, 50, 15) == 50


def test_with_the_cap_a_one_core_work_vm_and_a_four_core_session_vm_fit_with_the_same_written_bytes() -> None:
    capped = figures(ci_clone_gib())
    assert capped[diskroom.CONTAINER_GROWTH] == CI_VMS * (15 * GIB_MIB - WRITTEN_MIB)
    # the further CI check granted since the measurement reserves the disk its clone gets, the cap
    granted = diskroom.Reserved(work_mib=disk.clone_mib(Capacity.of(capped), disk.need_mib(CI_CPUS, CLASS, "ci")))
    assert granted.work_mib == 15 * GIB_MIB
    # the work start (`starts._admit`): a one-core work VM fits now
    assert disk.judge(Capacity.of(capped), disk.need_mib(1, CLASS), reserved=granted) == disk.FITS
    # so does a further CI check of 8 cores: the hub's need is the cap the runner clones
    assert disk.judge(Capacity.of(capped), disk.need_mib(CI_CPUS, CLASS, "ci"), reserved=granted) == disk.FITS
    # the session placement (`Candidate.fit`): the container's room holds a four-core session VM
    room = diskroom.session_room_mib(capped, granted)
    assert room is not None
    assert room >= hub_size.disk_gib(4, CLASS) * GIB_MIB


def test_the_hubs_need_of_a_test_or_ci_start_is_the_disk_its_clone_gets() -> None:
    assert disk.need_mib(CI_CPUS, CLASS, "ci") == 15 * GIB_MIB
    assert disk.need_mib(CI_CPUS, CLASS, "test_run") == CORES_GIB * GIB_MIB
    assert disk.need_mib(CI_CPUS, CLASS) == disk.need_mib(CI_CPUS, CLASS, "work") == CORES_GIB * GIB_MIB
    for vm_class in hub_size.CLASSES:
        assert hub_size.CLASSES[vm_class].run_disk_gib == runner_size.run_disk_gib(vm_class)


def test_a_multi_core_test_run_keeps_the_disk_of_its_cores_on_both_sides_and_a_ci_vm_gets_the_cap() -> None:
    """The cap is the exception of the VM of a CI check only: on every class and every size of more than one core, the
    runner clones a test run's VM at the disk of its cores and the hub needs exactly that, while a CI VM of the same
    cores is cloned at `run_disk_gib` and the hub needs that."""
    for vm_class, found in runner_size.CLASSES.items():
        cap = runner_size.run_disk_gib(vm_class)
        for size in found.sizes:
            if size.cpus == 1:
                continue
            run_gib = clone_gib(size.disk_gib, BASE_GIB, run_cap_gib(RUN_SCOPE, vm_class))
            ci_gib = clone_gib(size.disk_gib, BASE_GIB, run_cap_gib(CI_SCOPE, vm_class))
            assert run_gib == size.disk_gib == hub_size.disk_gib(size.cpus, vm_class) > cap
            assert disk.need_mib(size.cpus, vm_class, "test_run") == run_gib * GIB_MIB
            assert ci_gib == cap == 15
            assert disk.need_mib(size.cpus, vm_class, "ci") == ci_gib * GIB_MIB


def test_a_work_start_names_the_purpose_that_sizes_its_disk() -> None:
    session = "01a23640-0acc-7a10-bd28-7c9c4c0abcfb"
    base = {"session_id": session, "ticket": "0123456789abcdef", "cpus": 8, "action": "poll"}
    assert starts.Request.model_validate({**base, "kind": "ci", "purpose": "ci"}).disk_purpose == "ci"
    # an older runner names no purpose and clones even a CI VM at the disk of its cores: the hub reserves that disk
    assert starts.Request.model_validate({**base, "kind": "ci"}).disk_purpose == "work"
    assert starts.Request.model_validate({**base, "kind": "work"}).disk_purpose == "work"
    # the work start of a test run names its purpose (ADR-1836), which sizes it at the disk of its cores
    test_run = starts.Request.model_validate({**base, "kind": "work", "purpose": "test_run"})
    assert test_run.disk_purpose == "test_run"
    assert disk.need_mib(test_run.cpus, CLASS, test_run.disk_purpose) == CORES_GIB * GIB_MIB
