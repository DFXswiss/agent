"""The size of a VM of this runner: a number of CPU cores, a size of the table of the device's class (rule E-84,
ADR-1085).

Every VM the runner starts - a workgroup (session) VM, a work VM, a test run VM, a browser VM, a login VM, a CI VM and
the VMs of both warm pools - has N cores, N a size of the table of the device's class; RAM and disk follow from that
row of the table (`catalogue`, read from the one catalogue `contracts/vm/packages.json` the runner ships, a byte copy a
test compares with it). A size name (`standard`, `large`, `xlarge`) is no input any more: it is read only from stored
history, from an older device configuration and, during the transition, from the CI file of a repository
(`from_old_name`, by the class's `legacy_names`). The one exception is a session whose guest is older than the cores
(no contract change `ADR-1085-vm-cpus`, ADR-1085 addendum of 2026-12-15): its contract can name no cores, so its
former size name is mapped by the class's `legacy_names` (`older_guest_params`) and a new work VM it names no size for
gets the former default size (`fallback_cpus`) instead of a refusal the session cannot fix.

Every invalid or missing size is the one error `vm_size_invalid` (`VmSizeInvalid`), whose message starts with
`SENTENCE` and ends with one short reason (`CORES_MISSING`, `not_offered`, `memory_not_following`, `name_gone`,
`disk_not_following`).

**Device classes** (ADR-1085 D15, D16, `classes` of the catalogue): `M6`, sold to every organization (1, 2, 4, 8 and
12 cores; 12 cores get all the device's VM memory, `DEVICE_BUDGET`; that its cores are never handed out more than once
is decided but not built - the admission counts RAM and disk, not cores, ADR-1085 "What stays open"), and `M5`, the
operator's own workspace devices, never charged and handed out several times over as before the packages (1, 2, 4, 8
and 16 cores). The class is a property of the device that the hub keeps and delivers (`vm_class` of the device state);
the runner never chooses it. Without a class - an older hub, or before the first device state - every value is the one
of `M6` (`DEFAULT_CLASS`).

Only a class that is not handed out several times over (`overcommit` false, M6) never overbooks the disk
(`vm.capacity.disk_room_gib`); on a device of another class (M5) the disk checks stay as before the packages: they
count the former disks (`former_disk_gib`), so such a device holds at least as many VMs at once as before. The
declarations of ADR-390 name the cores and may name RAM and disk; these must be exactly those of that size in the
table of the device's class (`memory_of`, `disk_of`).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from importlib import resources
from types import MappingProxyType
from typing import Any

CATALOGUE_FILE = "vm_packages.json"
"""The catalogue the runner ships (package data): a byte copy of `contracts/vm/packages.json`, the one configured value
of every class's size table (a test keeps the two equal); no figure of a class is a constant of the code."""
DEVICE_BUDGET = "device_budget"
"""`memory_mib` of a size that gets all the memory the device makes available to VMs: it occupies the whole device."""


@dataclass(frozen=True)
class Size:
    """One row of a size table: cores, RAM in MiB (None: `DEVICE_BUDGET`) and disk in GiB."""

    cpus: int
    memory_mib: int | None
    disk_gib: int


@dataclass(frozen=True)
class VmClass:
    """A device class of the catalogue (`classes.<name>` of `contracts/vm/packages.json`)."""

    name: str
    sold: bool
    overcommit: bool
    chips: tuple[str, ...]
    sizes: tuple[Size, ...]
    legacy_names: Mapping[str, int]

    @property
    def cpus(self) -> tuple[int, ...]:
        return tuple(size.cpus for size in self.sizes)

    def size(self, cpus: int) -> Size | None:
        return next((size for size in self.sizes if size.cpus == cpus), None)


def _load() -> dict[str, Any]:
    return dict(json.loads(resources.files("agent_runner").joinpath(CATALOGUE_FILE).read_text(encoding="utf-8")))


def _size(entry: Mapping[str, Any]) -> Size:
    memory = entry["memory_mib"]
    return Size(int(entry["cpus"]), None if memory == DEVICE_BUDGET else int(memory), int(entry["disk_gib"]))


_CATALOGUE = _load()
M6 = "M6"
M5 = "M5"
CLASSES: Mapping[str, VmClass] = MappingProxyType(
    {
        name: VmClass(
            name,
            sold=bool(entry["sold"]),
            overcommit=bool(entry["overcommit"]),
            chips=tuple(str(chip) for chip in entry["chips"]),
            sizes=tuple(_size(size) for size in entry["sizes"]),
            legacy_names=MappingProxyType({str(key): int(value) for key, value in entry["legacy_names"].items()}),
        )
        for name, entry in _CATALOGUE["classes"].items()
    }
)
ALL_SIZES: tuple[int, ...] = tuple(sorted({cpus for found in CLASSES.values() for cpus in found.cpus}))
"""Every size of any class: the outer bound of a stored size."""
MIN_CPUS = ALL_SIZES[0]
MAX_CPUS = ALL_SIZES[-1]
MIB_PER_CPU = 2048
"""The RAM of one package of the class sold (2 GiB); also the RAM per core of a size a table does not hold (history)."""
GIB_PER_CPU = 15
"""The disk of one package of the class sold (ADR-1085 D3); also of a size a table does not hold (history)."""
DEFAULT_CLASS = M6
"""The class of a device whose hub names none (an older hub) and before the first device state (module docstring)."""


def vm_class(value: object) -> str:
    """`value` as a device class: None (not named) is `DEFAULT_CLASS`, a name of `CLASSES` itself; `ValueError` for any
    other value (the hub's answer is then malformed)."""
    if value is None:
        return DEFAULT_CLASS
    if not isinstance(value, str) or value not in CLASSES:
        raise ValueError("vm_class")
    return value


CODE = str(_CATALOGUE["error_code"])
SENTENCE = str(_CATALOGUE["message"])
CORES_MISSING = "cores missing"
OLD_NAMES: Mapping[str, int] = CLASSES[M6].legacy_names
"""The former size names and their cores in the class sold, for stored history and an older device configuration
only; never accepted in a request (`from_old_name` takes the names of the device's class)."""
HISTORY_CPUS: Mapping[str, int] = MappingProxyType({"standard": 4, "large": 8, "xlarge": 16})
"""The cores a VM of each former size really had before the packages (13-work-vm.md section 2 then; the hub's
`agent_hub.vm_size.HISTORY_CAPACITY`): what a record of an older runner that names only its size had - never the
`legacy_names` of a class, which translate a name into a size of today (`from_old_name`)."""
FORMER_DISK_GIB: Mapping[str, int] = MappingProxyType({"standard": 50, "large": 100, "xlarge": 200})
"""The disk of a work VM of each former size (ADR-390 section 3): what a device of a class that is handed out several
times over counts in the work VMs' own disk quota, so it holds as many VMs as before the packages
(`former_disk_gib`)."""


def sold(vm_class: str) -> bool:
    """Whether the class is sold (`sold` of the catalogue)."""
    return CLASSES[vm_class].sold


def overcommit(vm_class: str) -> bool:
    """Whether the class is handed out several times over (`overcommit`): only a class that is not never overbooks the
    disk (ADR-1085 D3)."""
    return CLASSES[vm_class].overcommit


def former_disk_gib(cpus: int) -> int:
    """The disk of the smallest former size with at least `cpus` cores: 50 GiB up to 4 cores, 100 up to 8, 200 above -
    the figure the disk checks of today count on a device of a class that is handed out several times over."""
    if cpus <= 4:
        return FORMER_DISK_GIB["standard"]
    return FORMER_DISK_GIB["large"] if cpus <= 8 else FORMER_DISK_GIB["xlarge"]


_REASON_LIMIT = 64
"""Characters of a value named in a reason at most (a long or odd value is cut, never echoed whole)."""


class VmSizeInvalid(Exception):
    """An invalid or missing VM size: `code` is always `vm_size_invalid`, `message` the sentence and the reason."""

    code = CODE

    def __init__(self, reason: str) -> None:
        self.reason = reason
        self.message = message(reason)
        super().__init__(self.message)


def message(reason: str) -> str:
    """The message of `vm_size_invalid`: the fixed sentence, then the reason."""
    return f"{SENTENCE} {reason}."


def _shown(value: object) -> str:
    """A value for a reason: printable ASCII, at most `_REASON_LIMIT` characters."""
    text = "".join(char if " " <= char <= "~" else "?" for char in str(value))
    return text if len(text) <= _REASON_LIMIT else text[: _REASON_LIMIT - 3] + "..."


def not_offered(value: object, vm_class: str | None = None) -> str:
    """The reason of a number of cores no size offers: with the device's class, that class and its sizes (the fixed
    sentence names the offer of the class sold, which another class does not have; Review 1 of 817a5f5)."""
    if vm_class is None:
        return f"cores not offered: {_shown(value)}"
    offer = ", ".join(str(cpus) for cpus in CLASSES[vm_class].cpus)
    return f"cores not offered on class {vm_class}: {_shown(value)} (offered: {offer})"


def memory_not_following(value: object) -> str:
    return f"RAM {_shown(value)} does not follow from the cores"


def name_gone(name: object) -> str:
    return f"size names are gone: {_shown(name)}"


def disk_not_following(value: object) -> str:
    return f"disk {_shown(value)} does not follow from the cores"


def memory_mib(cpus: int, vm_class: str = DEFAULT_CLASS, budget_mib: int | None = None) -> int:
    """The RAM of a VM of `cpus` cores in MiB on a device of the class: its row of the table; a `DEVICE_BUDGET` size
    gets `budget_mib`, the device's VM memory budget (2 GiB per core while it is unknown); a size the table does not
    hold (history) 2 GiB per core."""
    found = CLASSES[vm_class].size(cpus)
    if found is None:
        return MIB_PER_CPU * cpus
    if found.memory_mib is None:
        return max(budget_mib or 0, MIB_PER_CPU * cpus)
    return found.memory_mib


def takes_budget(cpus: int, vm_class: str = DEFAULT_CLASS) -> bool:
    """Whether a VM of `cpus` cores of the class gets all the device's VM memory (`DEVICE_BUDGET`)."""
    found = CLASSES[vm_class].size(cpus)
    return found is not None and found.memory_mib is None


def disk_gib(cpus: int, vm_class: str = DEFAULT_CLASS) -> int:
    """The disk of a VM of `cpus` cores in GiB on a device of the class: free with the cores and never chosen on its
    own (ADR-1085 D3); 15 GiB per core for a size the table does not hold (history)."""
    found = CLASSES[vm_class].size(cpus)
    return GIB_PER_CPU * cpus if found is None else found.disk_gib


def catalogue(vm_class: str = DEFAULT_CLASS) -> Mapping[int, tuple[int, int, int]]:
    """The sizes of the class: cores -> `(cores, memory_mib, disk_gib)` (a `DEVICE_BUDGET` size with its least RAM)."""
    return MappingProxyType({n: (n, memory_mib(n, vm_class), disk_gib(n, vm_class)) for n in CLASSES[vm_class].cpus})


CATALOGUE = catalogue()


def offered(vm_class: str | None = None) -> tuple[int, ...]:
    """The sizes of the class; every size of any class for None (a check before the class is known)."""
    return ALL_SIZES if vm_class is None else CLASSES[vm_class].cpus


def cpus(value: object, vm_class: str | None = None) -> int:
    """`value` as a number of cores, a size of the table of `vm_class` (any class for None; never a boolean);
    `VmSizeInvalid` otherwise, also for None."""
    if value is None:
        raise VmSizeInvalid(CORES_MISSING)
    if isinstance(value, bool) or not isinstance(value, int) or value not in offered(vm_class):
        raise VmSizeInvalid(not_offered(value, vm_class))
    return value


def _classes_of(cores: int, vm_class: str | None) -> tuple[str, ...]:
    """The classes a value is judged by: `vm_class`, or every class that offers `cores` (the class sold when none does)
    for None (a declaration read before the device's class is applied)."""
    if vm_class is not None:
        return (vm_class,)
    return tuple(name for name, found in CLASSES.items() if cores in found.cpus) or (DEFAULT_CLASS,)


def memory_of(cores: int, mib: int, shown: str | None = None, vm_class: str | None = DEFAULT_CLASS) -> int:
    """`mib` checked as the RAM of a VM of `cores` cores: exactly the RAM of that size in the class's table (for a
    `DEVICE_BUDGET` size its least RAM, 2 GiB per core; None: of any class that offers the size); `VmSizeInvalid`
    otherwise, naming the RAM as `shown` (as it was written) or in MiB."""
    if all(mib != memory_mib(cores, name) for name in _classes_of(cores, vm_class)):
        raise VmSizeInvalid(memory_not_following(shown or f"{mib}MiB"))
    return mib


def disk_of(cores: int, gib: int, shown: str | None = None, vm_class: str | None = DEFAULT_CLASS) -> int:
    """`gib` checked as the disk of a VM of `cores` cores: exactly the disk of that size in the class's table (None: of
    any class that offers the size); `VmSizeInvalid` otherwise, naming the disk as `shown` (as it was written) or in
    GiB (ADR-1085 D3)."""
    if all(gib != disk_gib(cores, name) for name in _classes_of(cores, vm_class)):
        raise VmSizeInvalid(disk_not_following(shown or f"{gib}GiB"))
    return gib


def requested(params: Mapping[str, object], key: str = "cpus", vm_class: str | None = None) -> int | None:
    """The cores a request names (`key`), None when it names none; a size name (`size`) or a number that is no size
    of the class (any class for None) is `VmSizeInvalid`."""
    if "size" in params:
        raise VmSizeInvalid(name_gone(params["size"]))
    if key not in params:
        return None
    return cpus(params[key], vm_class)


def from_old_name(name: str, vm_class: str = DEFAULT_CLASS) -> int:
    """The cores of a former size name in the class (`legacy_names`: history, device configuration and the CI file
    of a repository during the transition); `VmSizeInvalid` for another text."""
    found = CLASSES[vm_class].legacy_names.get(name)
    if found is None:
        raise VmSizeInvalid(name_gone(name))
    return found


FORMER_DEFAULT_NAME = "standard"
"""The size a VM got before the packages when a request named none (13-work-vm.md section 2 then): what the harness
rules of a guest without the contract change `ADR-1085-vm-cpus` still promise (`fallback_cpus`)."""


def fallback_cpus(vm_class: str = DEFAULT_CLASS) -> int:
    """The cores of the former default size in the class (`legacy_names`, 4 in M6 and M5): the size of a new work VM
    of a session whose guest cannot name cores (no `cpus` in its tools and operations) where neither its request nor a
    resource declaration names any (ADR-1085 addendum of 2026-12-15, the owner's decision of that day). Never used for a
    guest that can name them. A fallback on the device, registered as item WV-48 of the runner logic inventory with the
    verdict "removed" (ADR-820): it goes with the last golden whose guest lacks the change."""
    return CLASSES[vm_class].legacy_names[FORMER_DEFAULT_NAME]


def older_guest_params(params: Mapping[str, object], vm_class: str = DEFAULT_CLASS) -> dict[str, object]:
    """The parameters of a `workvm.request` or `test.run` of a guest without the contract change `ADR-1085-vm-cpus`:
    its former size name `size` (`standard`, `large`, `xlarge`, the only sizes its contract offers) becomes the cores of
    that name in the device's class (`from_old_name`), a `cpus` it names stays; a value that is no former size name of
    the class is `VmSizeInvalid` (ADR-1085 addendum of 2026-12-15). Parameters without `size` stay as they are."""
    out = {key: value for key, value in params.items() if key != "size"}
    if "size" not in params:
        return out
    name = params["size"]
    if not isinstance(name, str):
        raise VmSizeInvalid(name_gone(name))
    cores = from_old_name(name, vm_class)
    out.setdefault("cpus", cores)
    return out


def history_cpus(name: str) -> int:
    """The cores a VM of a former size name really had (`HISTORY_CPUS`: `xlarge` 16), for a record of an older runner;
    `VmSizeInvalid` for another text."""
    found = HISTORY_CPUS.get(name)
    if found is None:
        raise VmSizeInvalid(name_gone(name))
    return found


def legacy_names(vm_classes: Iterable[str] | None = None) -> frozenset[str]:
    """The former size names of the classes (every class for None)."""
    names = CLASSES if vm_classes is None else vm_classes
    return frozenset(key for name in names for key in CLASSES[name].legacy_names)


def label(cores: int, mib: int | None = None) -> str:
    """`4 CPU / 8 GiB` (the RAM of the size in the class sold unless `mib` names another, e.g. of an older VM)."""
    mib = memory_mib(cores) if mib is None else mib
    gib = str(mib // 1024) if mib % 1024 == 0 else f"{mib / 1024:.1f}"
    return f"{cores} CPU / {gib} GiB"
