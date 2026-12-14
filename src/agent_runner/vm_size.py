"""The size of a VM of this runner: a number of packages of 1 CPU core, 2 GiB RAM and 15 GiB disk (rule E-83,
ADR-1085).

Every VM the runner starts - a workgroup (session) VM, a work VM, a test run VM, a browser VM, a login VM, a CI VM and
the VMs of both warm pools - has N packages, 1 <= N <= 12: N CPU cores, `2048 * N` MiB RAM and `15 * N` GiB disk.
The number of cores is the only input of a size; RAM and disk follow (`catalogue`, a copy of the one catalogue
`contracts/vm/packages.json` that a test compares with it). A size name (`standard`, `large`, `xlarge`) is no input
any more: it is read only from stored history and from an older device configuration (`from_old_name`).

Every invalid or missing size is the one error `vm_size_invalid` (`VmSizeInvalid`), whose message starts with
`SENTENCE` and ends with one short reason (`CORES_MISSING`, `out_of_range`, `not_twice`, `name_gone`,
`disk_not_per_core`).

**Device classes** (owner decision of 2026-12-14, `classes` of the catalogue): the RAM and disk of a core depend on the
class of the device the VM runs on - `M6`, sold to every organization, 2 GiB RAM and 15 GiB disk per core; `M5`, an
operator's own workspace device, never sold and never charged, for the time being with the ratio of `M6` (`interim`:
the owner decides its own ratio later; the runner uses the ratio like any other). The class is a property of the
device that the hub keeps and delivers (`vm_class` of the device state); the runner never chooses it.
A request still names only cores, and the declarations of ADR-390 keep the package's figures (`memory_of`, `disk_of`:
twice the cores in GiB, 15 GiB per core - the public rule); the VM gets the RAM and disk of its device's class
(`memory_mib(cpus, vm_class)`, `disk_gib(cpus, vm_class)`, `catalogue(vm_class)`). Without a class - an older hub, or
before the first device state - every value is the one of `M6` (`DEFAULT_CLASS`), the packages as they were sold
before the classes. The names the CI area uses (`VmSizeInvalid`, `cpus`, `name_gone`, `CODE`, `message`,
`catalogue()`, `CATALOGUE`) keep their meaning: without a class they are the `M6` figures.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

MIN_CPUS = 1
MAX_CPUS = 12
MIB_PER_CPU = 2048
"""The RAM of one package (class `M6`)."""
GIB_PER_CPU = 15
"""The disk of one package (class `M6`, ADR-1085 D3)."""


@dataclass(frozen=True)
class VmClass:
    """A device class of the catalogue (`classes.<name>` of `contracts/vm/packages.json`)."""

    name: str
    memory_mib_per_core: int
    disk_gib_per_core: int
    sold: bool
    interim: bool = False
    """The ratio is set for the time being (`interim` of the catalogue)."""


M6 = "M6"
M5 = "M5"
CLASSES: Mapping[str, VmClass] = MappingProxyType(
    {
        M6: VmClass(M6, MIB_PER_CPU, GIB_PER_CPU, sold=True),
        # for the time being the ratio of M6 (owner decision of 2026-12-14); verified for the operator's M5 devices:
        # 6 GiB and 24 GiB per core would be the largest that fit (18 x 6 <= 124 GiB, 36 x 6 <= 232 GiB for VMs; 36 x 24
        # GiB on a 1 TB M5 Ultra SSD with the host reserve)
        M5: VmClass(M5, MIB_PER_CPU, GIB_PER_CPU, sold=False, interim=True),
    }
)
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


CODE = "vm_size_invalid"
SENTENCE = (
    "A VM size is the number of CPU cores, 1 to 12; RAM is twice the cores in GiB: 1/2, 2/4, 3/6, 4/8, 5/10, 6/12,"
    " 7/14, 8/16, 9/18, 10/20, 11/22 or 12/24 (cores/GiB)."
)
CORES_MISSING = "cores missing"
OLD_NAMES: Mapping[str, int] = MappingProxyType({"standard": 4, "large": 8, "xlarge": 12})
"""The former size names and their cores, for stored history and an older device configuration only; never accepted
in a request."""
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


def out_of_range(value: object) -> str:
    return f"cores out of range: {_shown(value)}"


def not_twice(value: object) -> str:
    return f"RAM {_shown(value)} is not twice the cores"


def name_gone(name: object) -> str:
    return f"size names are gone: {_shown(name)}"


def disk_not_per_core(value: object) -> str:
    return f"disk {_shown(value)} is not {GIB_PER_CPU} GiB per core"


def memory_mib(cpus: int, vm_class: str = DEFAULT_CLASS) -> int:
    """The RAM of a VM of `cpus` cores in MiB on a device of the class."""
    return CLASSES[vm_class].memory_mib_per_core * cpus


def disk_gib(cpus: int, vm_class: str = DEFAULT_CLASS) -> int:
    """The disk of a VM of `cpus` cores in GiB on a device of the class: free with every core and never chosen on its
    own (ADR-1085 D3)."""
    return CLASSES[vm_class].disk_gib_per_core * cpus


def catalogue(vm_class: str = DEFAULT_CLASS) -> Mapping[int, tuple[int, int, int]]:
    """The 12 sizes of the class: cores -> `(cores, memory_mib, disk_gib)`."""
    return MappingProxyType(
        {n: (n, memory_mib(n, vm_class), disk_gib(n, vm_class)) for n in range(MIN_CPUS, MAX_CPUS + 1)}
    )


CATALOGUE = catalogue()


def cpus(value: object) -> int:
    """`value` as a number of cores (an integer 1..12, never a boolean); `VmSizeInvalid` otherwise, also for None."""
    if value is None:
        raise VmSizeInvalid(CORES_MISSING)
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_CPUS <= value <= MAX_CPUS:
        raise VmSizeInvalid(out_of_range(value))
    return value


def memory_of(cores: int, mib: int, shown: str | None = None) -> int:
    """`mib` checked as the RAM of a VM of `cores` cores: exactly `2048 * cores`; `VmSizeInvalid` otherwise, naming
    the RAM as `shown` (as it was written) or in MiB."""
    if mib != memory_mib(cores):
        raise VmSizeInvalid(not_twice(shown or f"{mib}MiB"))
    return mib


def disk_of(cores: int, gib: int, shown: str | None = None) -> int:
    """`gib` checked as the disk of a VM of `cores` cores: exactly `15 * cores` GiB; `VmSizeInvalid` otherwise, naming
    the disk as `shown` (as it was written) or in GiB (ADR-1085 D3: the disk follows the cores)."""
    if gib != disk_gib(cores):
        raise VmSizeInvalid(disk_not_per_core(shown or f"{gib}GiB"))
    return gib


def requested(params: Mapping[str, object], key: str = "cpus") -> int | None:
    """The cores a request names (`key`), None when it names none; a size name (`size`) or an invalid number is
    `VmSizeInvalid`."""
    if "size" in params:
        raise VmSizeInvalid(name_gone(params["size"]))
    if key not in params:
        return None
    return cpus(params[key])


def from_old_name(name: str) -> int:
    """The cores of a former size name (history and device configuration only); `VmSizeInvalid` for another text."""
    found = OLD_NAMES.get(name)
    if found is None:
        raise VmSizeInvalid(name_gone(name))
    return found


def label(cores: int, mib: int | None = None) -> str:
    """`4 CPU / 8 GiB` (the RAM of the package unless `mib` names another, e.g. of an older VM)."""
    mib = memory_mib(cores) if mib is None else mib
    gib = str(mib // 1024) if mib % 1024 == 0 else f"{mib / 1024:.1f}"
    return f"{cores} CPU / {gib} GiB"
