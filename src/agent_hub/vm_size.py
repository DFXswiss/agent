"""The VM packages of the hub (rule E-83, ADR-1085; 13-work-vm.md section 2).

A Lima VM is sold only in packages of 1 CPU core, 2 GiB RAM and 15 GiB disk: a VM has `N` packages,
`MIN_CPUS <= N <= MAX_CPUS`, so exactly twelve sizes exist. The number of cores `N` is the only size input; everything
else follows from it (ADR-1085 D3):

- `memory_mib(N)` = 2048 x N;
- `disk_gib(N)` = 15 x N, given with every core, never chosen on its own and without a price of its own;
- `CATALOGUE`: the twelve tuples `(N, memory_mib, disk_gib)`, a copy of the one catalogue `contracts/vm/packages.json`
  (ADR-1085 D14; the contracts directory is not installed with the package, and a test compares the two), like
  `SENTENCE`.

`check_cpus` takes a requested size and answers `N` or raises `VmSizeInvalid`, whose message starts with the fixed
sentence `SENTENCE` and ends with one short reason (missing, out of range - any other value, also a text that is no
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

from agent_hub.errors import HubError

MIN_CPUS = 1
MAX_CPUS = 12
MIB_PER_CPU = 2048
"""The RAM of one package in MiB (2 GiB)."""
DISK_GIB_PER_CPU = 15
"""The disk of one package in GiB (ADR-1085 D3)."""
SENTENCE = (
    "A VM size is the number of CPU cores, 1 to 12; RAM is twice the cores in GiB: 1/2, 2/4, 3/6, 4/8, 5/10, 6/12, "
    "7/14, 8/16, 9/18, 10/20, 11/22 or 12/24 (cores/GiB)."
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


def memory_mib(cpus: int) -> int:
    """The RAM of a VM of `cpus` packages in MiB."""
    return MIB_PER_CPU * cpus


def disk_gib(cpus: int) -> int:
    """The disk of a VM of `cpus` packages in GiB."""
    return DISK_GIB_PER_CPU * cpus


CATALOGUE: tuple[tuple[int, int, int], ...] = tuple(
    (cpus, memory_mib(cpus), disk_gib(cpus)) for cpus in range(MIN_CPUS, MAX_CPUS + 1)
)
"""The twelve sizes `(cores, MiB, disk GiB)` of `contracts/vm/packages.json`."""


def check_cpus(value: object) -> int:
    """The number of cores of a requested size, or `VmSizeInvalid` (module docstring): no rounding, no default."""
    if value is None:
        raise VmSizeInvalid("cores_missing", "cores missing")
    if isinstance(value, str) and (value in OLD_NAMES or value == SESSION_NAME):
        raise VmSizeInvalid("size_name", f"size names are gone: {value}")
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_CPUS <= value <= MAX_CPUS:
        raise VmSizeInvalid("cores_out_of_range", f"cores out of range: {str(value)[:32]}")
    return value


def invalid(error: VmSizeInvalid, pointer: str) -> HubError:
    """The API refusal of a size (`400 vm_size_invalid`, the pointer of the field and the reason code)."""
    return HubError("vm_size_invalid", detail={"pointers": [pointer], "reason": error.code})


def packages(cpus: int, memory: int) -> int:
    """The packages a VM of `cpus` cores and `memory` MiB is billed for: its cores, or the RAM in whole packages where
    a VM of an older size had more (12-billing.md section 2)."""
    return max(cpus, math.ceil(memory / MIB_PER_CPU))
