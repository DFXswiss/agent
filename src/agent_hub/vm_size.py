"""The VM sizes of the hub (rule E-84, ADR-1085; 13-work-vm.md section 2).

A Lima VM has `N` cores, `N` one of the sizes of the class of the device it runs on; the number of cores is the only
size input, RAM and disk follow from that row of the class's size table (`CLASSES`, read from `CATALOGUE_FILE`, the
byte copy of the one catalogue `contracts/vm/packages.json` the hub ships, ADR-1085 D14, D16; a test keeps the two
equal). Today the catalogue holds:

- class M6, the class sold to every organization (`sold`, not `overcommit`): 1, 2, 4, 8 and 12 cores with 2 GiB RAM
  per core and 15 GiB disk per core; the catalogue gives 12 cores all the memory the device makes available to VMs
  (`DEVICE_BUDGET`, owner decision of 2026-12-14, decided but not built: the runner gives them 24 GiB), still billed as
  12 packages with 180 GiB disk;
- class M5, the operator's own workspace devices: never sold and never charged, handed out several times over as
  before the packages (`overcommit`): 1, 2, 4, 8 and 16 cores (16 with 48 GiB RAM), disk 15 GiB per core, 15 to
  240 GiB (ADR-1085 addendum of 2026-12-19);
- `memory_mib(N, class)`, `disk_gib(N, class)` and `catalogue(class)`, the tuples `(N, memory_mib, disk_gib)` of the
  sizes of a class; `work_disk_gib(N, class, purpose)` the disk of a work VM, the class's `run_disk_gib` for the VM of
  a CI check whatever its cores, the disk of its cores for every other (ADR-1085 addendum of 2026-12-22); `SIZES`
  are the sizes of the class sold, the offer of every organization (ADR-1085 D1);
  `ALL_SIZES` every size of any class; `next_size(n)` is the smallest size sold of at least `n` packages.

The class of a device (ADR-1085 D15, D16) is stored in `hub.device.vm_class` and decided by the operator, not by the
device: the hub derives it once from the chip family of the first hardware name the runner reports (`hub.device.
name_hint`, for example "Mac Studio M5 Ultra"; `chip_family`, `class_of_chip`, `agent_hub.device.name_hint`), the
migration `20261214163000_device_class_from_chip` did the same for the devices that existed, and a platform operator
sets another one (`agent_hub.platform.vm_class`); a later hardware name changes nothing. A device of a chip no class
names has no class (NULL) and gets no new VM until an operator sets one (`class_sql`, fail closed - never a fallback
class). `offered_sql` is the condition that the class of a device offers a size, which the scheduler asks for every
placement.

`check_cpus` takes a requested size and answers `N` or raises `VmSizeInvalid`, whose message starts with the fixed
sentence `SENTENCE` and ends with one short reason (missing, not offered - any other value, also a text that is no
former size name -, or a size name; the hub takes no RAM as an input); `invalid` turns it into the API refusal
`400 vm_size_invalid` with the pointer of the field and the reason code (`detail.reason`).

`OLD_NAMES` maps the size names of the time before the packages (`standard`, `large`, `xlarge`) to their number of
cores in the class sold, for history and device configuration only (ADR-1085 D4); no request takes a size name.
`HISTORY_CAPACITY` is what a VM of an old size name really had, so a record or an item of an older runner that names
only its size is billed and recorded as it was started (ADR-1085, "Running VMs"). `packages(cpus, memory_mib)` is the
number of packages a VM is billed for: its cores, or more where an older VM had more RAM than twice its cores.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from importlib import resources
from types import MappingProxyType
from typing import Any

from agent_hub.errors import HubError

DEVICE_BUDGET = "device_budget"
"""`memory_mib` of a size that gets all the memory the device makes available to VMs (`vm_memory_budget_mib` of its
capacity report, `agent_hub.scheduler.core.CAPACITY_KEYS`): such a VM occupies the whole device."""
MIB_PER_CPU = 2048
"""The RAM of one package of the class sold (M6) in MiB (2 GiB); also the RAM per core of a size the table of a class
does not hold (an older VM of history)."""
DISK_GIB_PER_CPU = 15
"""The disk of one package of the class sold (M6) in GiB (ADR-1085 D3)."""


@dataclass(frozen=True)
class Size:
    """One row of the size table of a class: its cores, its RAM in MiB (None: `DEVICE_BUDGET`) and its disk in GiB."""

    cpus: int
    memory_mib: int | None
    disk_gib: int


@dataclass(frozen=True)
class VmClass:
    """A device class of the catalogue (owner decision of 2026-12-14)."""

    sold: bool
    """Sold to every organization and charged by the price list; else the operator's own workspace devices."""
    overcommit: bool
    """Handed out several times over (as before the packages); false: the disks of a device's VMs fit on it (D3)."""
    chips: tuple[str, ...]
    """The chip families of the devices of the class."""
    sizes: tuple[Size, ...]
    legacy_names: Mapping[str, int]
    """The cores of the former size names in this class (the CI files of a repository during the transition)."""
    run_disk_gib: int
    """The disk of the VM of every CI check of the class in GiB, whatever its cores (`run_disk_gib` of the catalogue,
    ADR-1085 addendum of 2026-12-22): a real cap of the VM disk; a test run and an image build keep the disk of their
    cores."""

    @property
    def cpus(self) -> tuple[int, ...]:
        """The offered sizes of the class in cores."""
        return tuple(size.cpus for size in self.sizes)

    def size(self, cpus: int) -> Size | None:
        """The row of `cpus` cores, None when the class offers no such size."""
        return next((size for size in self.sizes if size.cpus == cpus), None)


CATALOGUE_FILE = "vm_packages.json"
"""The catalogue the hub ships (package data): a byte copy of `contracts/vm/packages.json`, the one configured value
of every class (a test keeps the two equal); no class, size or sentence is a constant of the code (ADR-1085 D16)."""
CLASS_FORMAT = re.compile(r"^[A-Z][A-Z0-9]{0,15}$")
"""The form of a class name (`classes` of the catalogue, `common.json#/$defs/vm_class`, the CHECKs of the columns
`hub.device.vm_class` and `hub.unheld_cost_hour.vm_class`): which names exist only the catalogue says."""


def _size(entry: Mapping[str, Any]) -> Size:
    memory = entry["memory_mib"]
    return Size(int(entry["cpus"]), None if memory == DEVICE_BUDGET else int(memory), int(entry["disk_gib"]))


_CATALOGUE: dict[str, Any] = json.loads(
    resources.files("agent_hub").joinpath(CATALOGUE_FILE).read_text(encoding="utf-8")
)
CLASSES: Mapping[str, VmClass] = MappingProxyType(
    {
        name: VmClass(
            sold=bool(entry["sold"]),
            overcommit=bool(entry["overcommit"]),
            chips=tuple(str(chip) for chip in entry["chips"]),
            sizes=tuple(_size(size) for size in entry["sizes"]),
            legacy_names=MappingProxyType({str(key): int(value) for key, value in entry["legacy_names"].items()}),
            run_disk_gib=int(entry["run_disk_gib"]),
        )
        for name, entry in _CATALOGUE["classes"].items()
    }
)
"""The classes of `contracts/vm/packages.json`."""


class CatalogueInvalid(ValueError):
    """The catalogue breaks a rule the code relies on; the hub does not start with it."""


def sold_class(classes: Mapping[str, VmClass]) -> str:
    """The one class sold (ADR-1085 D16: exactly one class is sold today). A new class that is not sold needs no code
    change; a second sold class does - here, in the refusal sentence and in the contract `vm_cpus_sold` - so a
    catalogue that names none or several is `CatalogueInvalid` with a clear message, never a bare unpacking error."""
    found = [name for name, entry in classes.items() if entry.sold]
    if len(found) != 1:
        raise CatalogueInvalid(
            f"{CATALOGUE_FILE} must name exactly one class sold, it names {len(found)}: {', '.join(found) or 'none'};"
            " a second sold class needs a code change (ADR-1085 D16)"
        )
    return found[0]


SOLD = sold_class(CLASSES)
"""The class sold to every organization, charged by the price list (exactly one in the catalogue)."""
SIZES: tuple[int, ...] = CLASSES[SOLD].cpus
"""The sizes of the class sold in cores (1, 2, 4, 8 and 12): what every organization can order."""
ALL_SIZES: tuple[int, ...] = tuple(sorted({cpus for found in CLASSES.values() for cpus in found.cpus}))
"""Every size of any class (1, 2, 4, 8, 12 and 16): the outer bound of a stored size."""
MIN_CPUS = SIZES[0]
MAX_CPUS = SIZES[-1]
"""The largest size of the class sold (12)."""
SENTENCE = str(_CATALOGUE["message"])
"""The fixed first sentence of every refusal `vm_size_invalid` of a session or CI VM (hub, runner, guest, CLI and web;
ADR-1085 D2)."""
WORK_CPUS: tuple[int, ...] = tuple(int(cpus) for cpus in _CATALOGUE["work_vm"]["cpus"])
"""The work-VM view of the catalogue (`work_vm.cpus`, owner decision of 2026-12-22, KONZEPT E-97, ADR-2054): the only
size a work VM - task, session, subagent and browser VM and the test VM of `test.run` - is offered in, 1 core. The
class table (`SIZES`, `ALL_SIZES`) is not changed by it: this rule does not touch the session VM of a workgroup
(`session_vm_cpus`), a CI VM (which keeps its cores) or history."""
WORK_SENTENCE = str(_CATALOGUE["work_vm"]["message"])
"""The fixed first sentence of a refused work VM size (`work_vm.message`)."""
OLD_NAMES: Mapping[str, int] = CLASSES[SOLD].legacy_names
"""The cores of the size names before the packages in the class sold: history and configuration only, never a
request."""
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
_CHIP_RE = re.compile(r"\b(M[0-9]+)\b")


class VmSizeInvalid(ValueError):
    """A requested size that is no offered size; `code` is the reason code of `detail.reason`, `reason` the short
    reason of the message."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{SENTENCE} {reason}")
        self.code = code
        self.reason = reason


def memory_mib(cpus: int, vm_class: str = SOLD, budget_mib: int | None = None) -> int:
    """The RAM of a VM of `cpus` cores of the class in MiB: its row of the size table; a `DEVICE_BUDGET` size gets
    `budget_mib`, the device's VM memory budget (2 GiB per core while it is unknown, the least the device promises); a
    size the class does not hold (history) 2 GiB per core."""
    found = CLASSES[vm_class].size(cpus)
    if found is None:
        return MIB_PER_CPU * cpus
    if found.memory_mib is None:
        return max(budget_mib or 0, MIB_PER_CPU * cpus)
    return found.memory_mib


def takes_budget(cpus: int, vm_class: str = SOLD) -> bool:
    """Whether a VM of `cpus` cores of the class gets all the device's VM memory and occupies the whole device."""
    found = CLASSES[vm_class].size(cpus)
    return found is not None and found.memory_mib is None


def top_size_takes_budget(vm_class: str = SOLD) -> bool:
    """Whether the largest size of the class gets the device's whole VM memory budget."""
    return takes_budget(CLASSES[vm_class].cpus[-1], vm_class)


def disk_gib(cpus: int, vm_class: str = SOLD) -> int:
    """The disk of a VM of `cpus` cores of the class in GiB (15 GiB per core for a size the class does not hold)."""
    found = CLASSES[vm_class].size(cpus)
    return DISK_GIB_PER_CPU * cpus if found is None else found.disk_gib


TEST_PURPOSES = frozenset({"test_run", "ci"})
"""The purposes of a work VM that make it a test VM (ADR-1836): the test VM of one `test.run`, the VM of one CI check.
Such a VM is recorded as a test VM (`agent_hub.outbox.handlers_metrics`, `hub.test_vm`); only the VM of a CI check has
a capped disk (`CAPPED_PURPOSES`), the test VM of a `test.run` keeps the disk of its cores."""
CAPPED_PURPOSES = frozenset({"ci"})
"""The purposes whose disk is the class's `run_disk_gib` instead of the disk of its cores (`work_disk_gib`, ADR-1085
addendum of 2026-12-22): only the VM of a CI check; a test run and an image build keep the disk of their cores."""


def work_disk_gib(cpus: int, vm_class: str, purpose: str) -> int:
    """The disk of a work VM of `cpus` cores of the class for `purpose` in GiB: the VM of a CI check
    (`CAPPED_PURPOSES`) gets the class's `run_disk_gib` whatever its cores, every other work VM - also the test VM of a
    `test.run` - the disk of its cores (`disk_gib`)."""
    return CLASSES[vm_class].run_disk_gib if purpose in CAPPED_PURPOSES else disk_gib(cpus, vm_class)


def catalogue(vm_class: str = SOLD) -> tuple[tuple[int, int, int], ...]:
    """The sizes `(cores, MiB, disk GiB)` of the class (a `DEVICE_BUDGET` size with its least RAM, 2 GiB per core)."""
    return tuple((cpus, memory_mib(cpus, vm_class), disk_gib(cpus, vm_class)) for cpus in CLASSES[vm_class].cpus)


CATALOGUE: tuple[tuple[int, int, int], ...] = catalogue(SOLD)
"""The offered sizes of the class sold (M6)."""


def offered(classes: Iterable[str]) -> tuple[int, ...]:
    """The sizes the classes offer together, ascending."""
    return tuple(sorted({cpus for name in classes if name in CLASSES for cpus in CLASSES[name].cpus}))


def chip_family(name: str | None) -> str | None:
    """The chip family a device's hardware name names (`M5` of "Mac Studio M5 Ultra"), None without one."""
    found = None if name is None else _CHIP_RE.search(name)
    return None if found is None else found.group(1)


def class_of_chip(chip: str | None) -> str | None:
    """The class whose `chips` name the chip family, None for a chip no class names (no new VM, never a fallback)."""
    return next((name for name, found in CLASSES.items() if chip is not None and chip in found.chips), None)


def class_of_name(name_hint: str | None) -> str | None:
    """The class of the chip a hardware name names: what the hub stores once for a device that has no hardware name
    yet (`agent_hub.device.name_hint.record_name`); None for a name without a chip of a class."""
    return class_of_chip(chip_family(name_hint))


def is_class(value: object) -> bool:
    """`value` is the name of a class of the catalogue (an operator's choice, a class a runner reports)."""
    return isinstance(value, str) and CLASS_FORMAT.match(value) is not None and value in CLASSES


def sold(vm_class: str | None) -> bool:
    """Whether the stored class is a class sold; None (no class) and a name the catalogue does not hold are not."""
    return vm_class is not None and vm_class in CLASSES and CLASSES[vm_class].sold


def class_sql(alias: str = "d") -> str:
    """SQL of the stored class of the device `alias` (module docstring): NULL for a device without a class."""
    return f"{alias}.vm_class"


def offered_sql(alias: str, cpus: str) -> str:
    """SQL: the class of the device `alias` offers a VM of `cpus` (an SQL expression) cores (false without a class)."""
    rows = ", ".join(f"('{name}', {size})" for name, found in CLASSES.items() for size in found.cpus)
    return f"(({class_sql(alias)}), ({cpus})) IN (VALUES {rows})"


def next_size(packages_needed: int) -> int | None:
    """The smallest size sold of at least `packages_needed` packages, None beyond the largest."""
    return next((cpus for cpus in SIZES if cpus >= packages_needed), None)


DEFAULT_CPUS = 1
"""The cores of a VM request that names no size (owner decision of 2026-12-15, KONZEPT E-84 point 2: "wenn man nichts
mitgibt bekommt man 1 Kern")."""


def default_cpus(vm_class: str | None) -> int | None:
    """The cores the hub gives a `workvm.request`, a `test.run` or the implicit start of `workvm_exec` /
    `workvm_browse` that names no size - no `cpus` and no resource declaration -, for every guest: `DEFAULT_CPUS`
    (KONZEPT E-84 point 2, ADR-1085 addendum of 2026-12-15). Sent in every device state (`default_cpus`,
    `agent_hub.sessions.device_state`), so the runner decides nothing (rule E-76); None for a device without a class or
    of a class that does not offer it (such a device gets no new VM)."""
    if vm_class is None or vm_class not in CLASSES or CLASSES[vm_class].size(DEFAULT_CPUS) is None:
        return None
    return DEFAULT_CPUS


def check_cpus(value: object, allowed: Iterable[int] = SIZES) -> int:
    """The number of cores of a requested size, or `VmSizeInvalid` (module docstring): no rounding, no default; a
    number that is not one of `allowed` (the sizes sold unless the requester may order more) is `cores_not_offered`."""
    if value is None:
        raise VmSizeInvalid("cores_missing", "cores missing")
    if isinstance(value, str) and (value in OLD_NAMES or value == SESSION_NAME):
        raise VmSizeInvalid("size_name", f"size names are gone: {value}")
    if isinstance(value, bool) or not isinstance(value, int) or value not in tuple(allowed):
        raise VmSizeInvalid("cores_not_offered", f"cores not offered: {str(value)[:32]}")
    return value


def invalid(error: VmSizeInvalid, pointer: str) -> HubError:
    """The API refusal of a size (`400 vm_size_invalid`, the pointer of the field and the reason code)."""
    return HubError("vm_size_invalid", detail={"pointers": [pointer], "reason": error.code})


def packages(cpus: int, memory: int) -> int:
    """The packages a VM of `cpus` cores and `memory` MiB is billed for: its cores for a size of a class table (also a
    `DEVICE_BUDGET` size with all the device's VM memory: the price stays its cores), else the RAM in whole packages
    where a VM of an older size had more (12-billing.md section 2)."""
    for found in CLASSES.values():
        size = found.size(cpus)
        if size is not None and (size.memory_mib is None or size.memory_mib == memory):
            return cpus
    return max(cpus, math.ceil(memory / MIB_PER_CPU))
