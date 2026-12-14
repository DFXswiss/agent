"""The VM packages of the hub (rule E-84, ADR-1085; 13-work-vm.md section 2).

A Lima VM has `N` packages, `N` one of `SIZES` (1, 2, 4, 8 and 12; owner decision of 2026-12-14: "sowas wie 11 CPU
oder 9 wird eh niemand kaufen"), the one list of what can be ordered, for every class. The number of cores `N` is the
only size input; RAM and disk follow from it and from the class of the device the VM runs on (`hub.device.vm_class`,
owner decision of 2026-12-14):

- class M6, the class sold to every organization: 2 GiB RAM and 15 GiB disk per core (ADR-1085 D3), except that its
  largest size, 12 cores, gets all the memory the device makes available to VMs (`top_size_memory`
  `device_budget`, owner decision of 2026-12-14), still billed as 12 packages with 180 GiB disk;
- class M5, the operator's own workspace devices: never sold and never charged, only for the workgroups of the
  device's own organization; for the time being (`interim`) with the ratio of M6, 2 GiB RAM and 15 GiB disk per core;
- `memory_mib(N, class)`, `disk_gib(N, class)` and `catalogue(class)`, the tuples `(N, memory_mib, disk_gib)` of the
  offered sizes; `SIZES` and `CLASSES` are a copy of the one catalogue `contracts/vm/packages.json` (ADR-1085 D14; the
  contracts directory is not installed with the package, and a test compares the two), like `SENTENCE`, whose RAM
  figures are those of M6; `next_size(n)` is the smallest offered size of at least `n` packages.

`check_cpus` takes a requested size and answers `N` or raises `VmSizeInvalid`, whose message starts with the fixed
sentence `SENTENCE` and ends with one short reason (missing, not offered - any other value, also a text that is no
former size name -, or a size name; the hub takes no RAM as an input); `invalid` turns it into the API refusal
`400 vm_size_invalid` with the pointer of the field and the reason code (`detail.reason`).

`OLD_NAMES` maps the size names of the time before the packages (`standard`, `large`, `xlarge`) to their number of
cores for history and device configuration only (ADR-1085 D4); no request takes a size name. `HISTORY_CAPACITY` is
what a VM of an old size name really had, so a record or an item of an older runner that names only its size is
billed and recorded as it was started (ADR-1085, "Running VMs"). `packages(cpus, memory_mib)` is the number of packages
a VM is billed for: its cores, or more where an older VM had more RAM than twice its cores.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from agent_hub.errors import HubError

SIZES: tuple[int, ...] = (1, 2, 4, 8, 12)
"""The offered sizes in cores (`sizes` of `contracts/vm/packages.json`): nothing else can be ordered."""
MIN_CPUS = SIZES[0]
MAX_CPUS = SIZES[-1]
MIB_PER_CPU = 2048
"""The RAM of one package of the class sold (M6) in MiB (2 GiB)."""
DISK_GIB_PER_CPU = 15
"""The disk of one package of the class sold (M6) in GiB (ADR-1085 D3)."""


@dataclass(frozen=True)
class VmClass:
    """A device class (owner decision of 2026-12-14): the RAM and disk per core of its VMs and whether it is sold."""

    memory_mib_per_core: int
    disk_gib_per_core: int
    sold: bool
    interim: bool = False
    """The ratio is set for the time being (owner decision of 2026-12-14); it is used like any other."""
    top_size_memory: str = "per_core"
    """The RAM of the largest size (`MAX_CPUS`): `PER_CORE` like every other size, or `DEVICE_BUDGET` - all the memory
    the device makes available to VMs (owner decision of 2026-12-14: "wer 12 Kerne kauft bekommt allen RAM")."""


PER_CORE = "per_core"
DEVICE_BUDGET = "device_budget"
"""`top_size_memory` of a class whose largest size gets the device's whole VM memory budget (`vm_memory_budget_mib` of
its capacity report, `agent_hub.scheduler.core.CAPACITY_KEYS`)."""
SOLD = "M6"
"""The class sold to every organization, charged by the price list."""
WORKSPACE = "M5"
"""The operator's own workspace devices: never sold, never charged, only for the workgroups of the device's own
organization (`agent_hub.scheduler.load`)."""
CLASSES: Mapping[str, VmClass] = {
    SOLD: VmClass(
        memory_mib_per_core=MIB_PER_CPU, disk_gib_per_core=DISK_GIB_PER_CPU, sold=True, top_size_memory=DEVICE_BUDGET
    ),
    WORKSPACE: VmClass(memory_mib_per_core=2048, disk_gib_per_core=15, sold=False, interim=True),
}
"""The classes of `contracts/vm/packages.json`."""
SENTENCE = (
    "A VM size is one of 1, 2, 4, 8 or 12 CPU cores; RAM is 2 GiB per core: 1/2, 2/4, 4/8 or 8/16 (cores/GiB), "
    "and 12 cores get all the VM memory of the device."
)
"""The fixed first sentence of every refusal `vm_size_invalid` (hub, runner, guest, CLI and web; ADR-1085 D2)."""
OLD_NAMES: Mapping[str, int] = {"standard": 4, "large": 8, "xlarge": 12}
"""The cores of the size names before the packages: history and device configuration only, never a request."""
SESSION_NAME = "session"
"""The former size name of a session VM in the price lists of the size form; refused as a size like the others."""
HISTORY_CAPACITY: Mapping[str, tuple[int, int, int]] = {
    "standard": (4, 8192, 50),
    "large": (8, 16384, 100),
    "xlarge": (16, 32768, 200),
}
"""Cores, MiB and disk GiB a work VM of an old size name really had (13-work-vm.md section 2 before the packages):
the capacity of a stored record or an item of an older runner that names only the size."""
DEFAULT_SESSION_CPUS = 4
"""The session VM of every workgroup that existed before the packages (the device default of 4 cores / 8 GiB, set by
the migration `20261214082227_session_vm_cpus`), and the packages of a session VM of a runtime item of an older runner
that names no capacity."""


class VmSizeInvalid(ValueError):
    """A requested size that is no package size; `code` is the reason code of `detail.reason`, `reason` the short
    reason of the message."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{SENTENCE} {reason}")
        self.code = code
        self.reason = reason


def memory_mib(cpus: int, vm_class: str = SOLD, budget_mib: int | None = None) -> int:
    """The RAM of a VM of `cpus` packages of the class in MiB: per core, except the largest size of a class with
    `top_size_memory` `device_budget`, which gets `budget_mib`, the device's VM memory budget (per core while it is
    unknown, the least the device promises)."""
    found = CLASSES[vm_class]
    if cpus == MAX_CPUS and found.top_size_memory == DEVICE_BUDGET and budget_mib:
        return max(budget_mib, found.memory_mib_per_core * cpus)
    return found.memory_mib_per_core * cpus


def top_size_takes_budget(vm_class: str = SOLD) -> bool:
    """Whether the largest size of the class gets the device's whole VM memory budget."""
    return CLASSES[vm_class].top_size_memory == DEVICE_BUDGET


def disk_gib(cpus: int, vm_class: str = SOLD) -> int:
    """The disk of a VM of `cpus` packages of the class in GiB."""
    return CLASSES[vm_class].disk_gib_per_core * cpus


def catalogue(vm_class: str = SOLD) -> tuple[tuple[int, int, int], ...]:
    """The offered sizes `(cores, MiB, disk GiB)` of the class (`SIZES`)."""
    return tuple((cpus, memory_mib(cpus, vm_class), disk_gib(cpus, vm_class)) for cpus in SIZES)


CATALOGUE: tuple[tuple[int, int, int], ...] = catalogue(SOLD)
"""The offered sizes of the class sold (M6)."""


def next_size(packages_needed: int) -> int | None:
    """The smallest offered size of at least `packages_needed` packages, None beyond the largest."""
    return next((cpus for cpus in SIZES if cpus >= packages_needed), None)


def check_cpus(value: object) -> int:
    """The number of cores of a requested size, or `VmSizeInvalid` (module docstring): no rounding, no default; a
    number that is not one of `SIZES` is `cores_not_offered`."""
    if value is None:
        raise VmSizeInvalid("cores_missing", "cores missing")
    if isinstance(value, str) and (value in OLD_NAMES or value == SESSION_NAME):
        raise VmSizeInvalid("size_name", f"size names are gone: {value}")
    if isinstance(value, bool) or not isinstance(value, int) or value not in SIZES:
        raise VmSizeInvalid("cores_not_offered", f"cores not offered: {str(value)[:32]}")
    return value


def invalid(error: VmSizeInvalid, pointer: str) -> HubError:
    """The API refusal of a size (`400 vm_size_invalid`, the pointer of the field and the reason code)."""
    return HubError("vm_size_invalid", detail={"pointers": [pointer], "reason": error.code})


def packages(cpus: int, memory: int) -> int:
    """The packages a VM of `cpus` cores and `memory` MiB is billed for: its cores, or the RAM in whole packages where
    a VM of an older size had more (12-billing.md section 2). The largest size is always `MAX_CPUS` packages, also
    with all the device's VM memory (owner decision of 2026-12-14: the price stays 12 packages)."""
    if cpus == MAX_CPUS:
        return MAX_CPUS
    return max(cpus, math.ceil(memory / MIB_PER_CPU))
