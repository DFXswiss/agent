"""The size of a VM of this runner: a number of packages of 1 CPU core, 2 GiB RAM and 15 GiB disk (rule E-83,
ADR-1085).

Every VM the runner starts - a workgroup (session) VM, a work VM, a test run VM, a browser VM, a login VM, a CI VM and
the VMs of both warm pools - has N packages, 1 <= N <= 12: N CPU cores, `2048 * N` MiB RAM and `15 * N` GiB disk.
The number of cores is the only input of a size; RAM and disk follow (`catalogue`, a copy of the one catalogue
`contracts/vm/packages.json` that a test compares with it). A size name (`standard`, `large`, `xlarge`) is no input
any more: it is read only from stored history and from an older device configuration (`from_old_name`).

Every invalid or missing size is the one error `vm_size_invalid` (`VmSizeInvalid`), whose message starts with
`SENTENCE` and ends with one short reason (`CORES_MISSING`, `out_of_range`, `not_twice`, `name_gone`).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

MIN_CPUS = 1
MAX_CPUS = 12
MIB_PER_CPU = 2048
"""The RAM of one package."""
GIB_PER_CPU = 15
"""The disk of one package (ADR-1085 D3)."""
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


def memory_mib(cpus: int) -> int:
    """The RAM of a VM of `cpus` cores in MiB."""
    return MIB_PER_CPU * cpus


def disk_gib(cpus: int) -> int:
    """The disk of a VM of `cpus` cores in GiB: 15 per core, free with every core and never chosen on its own
    (ADR-1085 D3)."""
    return GIB_PER_CPU * cpus


def catalogue() -> Mapping[int, tuple[int, int, int]]:
    """The 12 sizes: cores -> `(cores, memory_mib, disk_gib)`."""
    return MappingProxyType({n: (n, memory_mib(n), disk_gib(n)) for n in range(MIN_CPUS, MAX_CPUS + 1)})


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
