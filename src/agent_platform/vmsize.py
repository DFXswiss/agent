"""The size of a VM: packages of 1 CPU core, 2 GiB RAM and 15 GiB disk (owner rules of 2026-12-14; twin of
`web/src/core/vmsize.ts`).

A VM is N packages, N = 1 to 12: N CPU cores, 2*N GiB RAM (`memory_mib` 2048*N) and N*`DISK_GIB_PER_CPU` GiB disk;
RAM and disk come free with the cores („der festplattenplatz wird analog dem ram gratis zur cpu dazugegeben“), the
price is per package and hour. The only size input is the number of cores (the workgroup's `session_vm_cpus`); a RAM
or disk given as well must be exactly what the cores give. There is no rounding, no fallback and no default for a
request: anything else is `vm_size_invalid`, whose message is the fixed `SENTENCE` and one short reason.

The size names `standard`, `large` and `xlarge` are gone from every input; stored records keep them as history, and
every reader still shows them (`OLD_SIZES`: standard 4 cores, large 8, xlarge 12). A record written since names
`cpus`, `memory_mib` and `disk_gib` without a size name.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from agent_platform.errors import PlatformError

# The package catalogue is `contracts/vm/packages.json` (the single source); these constants are its values, kept
# equal to it by `tests/platform/tool/test_vmsize.py` (the vector pattern of `contracts/tasks/agent-name.json`), so the
# installed tool needs no contract file. The sizes and the sentence are derived from them, never typed by hand.
CODE = "vm_size_invalid"
MIN_CPUS = 1
MAX_CPUS = 12
ALLOWED = tuple(range(MIN_CPUS, MAX_CPUS + 1))
MIB_PER_CPU = 2048
GIB_PER_CPU = MIB_PER_CPU // 1024
DISK_GIB_PER_CPU = 15
"""The disk of one package in GiB (owner decision of 2026-12-14)."""


def _sentence() -> str:
    pairs = [f"{cpus}/{GIB_PER_CPU * cpus}" for cpus in ALLOWED]
    return (
        f"A VM size is the number of CPU cores, {MIN_CPUS} to {MAX_CPUS}; RAM is twice the cores in GiB: "
        f"{', '.join(pairs[:-1])} or {pairs[-1]} (cores/GiB)."
    )


SENTENCE = _sentence()
"""The fixed sentence of `vm_size_invalid` (`message` of the catalogue)."""
OLD_SIZES: Mapping[str, int] = {"standard": 4, "large": 8, "xlarge": 12}
"""The size names of the records written before the packages, with their number of cores (history only)."""
SESSION_DEFAULT = 4
"""The cores a workgroup that existed before the packages got (`session_vm_cpus`), and the value the web form shows
first; never a default of a request."""
MAX_VALUE_CHARS = 40


def memory_mib(cpus: int) -> int:
    return MIB_PER_CPU * cpus


def disk_gib(cpus: int) -> int:
    return DISK_GIB_PER_CPU * cpus


def shown(value: object) -> str:
    """A refused value as the reason names it: a string as it is, anything else as JSON; at most `MAX_VALUE_CHARS`."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=True, default=str)
    return text if len(text) <= MAX_VALUE_CHARS else text[: MAX_VALUE_CHARS - 3] + "..."


def refused(reason: str) -> PlatformError:
    """`vm_size_invalid` with its reason and the whole message (the fixed sentence, then the reason)."""
    return PlatformError(CODE, reason=reason, message=f"{SENTENCE} {reason}")


def _integer(text: object) -> int | None:
    if type(text) is int:
        return text
    if isinstance(text, str) and text.strip().isascii() and text.strip().lstrip("-").isdigit():
        return int(text.strip())
    return None


def cpus_of(value: object) -> int:
    """The cores of an input (an integer or its text): `vm_size_invalid` for none (`cores missing`), an old size name
    (`size names are gone`) or anything but an integer from 1 to 12 (`cores out of range`)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise refused("cores missing")
    if isinstance(value, str) and value.strip().lower() in (*OLD_SIZES, "session"):
        raise refused(f"size names are gone: {shown(value.strip())}")
    cpus = _integer(value)
    if cpus is None or not MIN_CPUS <= cpus <= MAX_CPUS:
        raise refused(f"cores out of range: {shown(value)}")
    return cpus


def memory_of(cpus: int, memory_gib: object) -> int:
    """The RAM in MiB of `cpus` cores; a RAM given in GiB (an integer or its text, `16` or `16GiB`) must be exactly
    twice the cores (`RAM <v> is not twice the cores`)."""
    if memory_gib is None:
        return memory_mib(cpus)
    text = str(memory_gib).strip()
    if text.lower().endswith("gib"):
        text = text[:-3].strip()
    if _integer(text) != GIB_PER_CPU * cpus:
        raise refused(f"RAM {shown(memory_gib)} is not twice the cores")
    return memory_mib(cpus)


def disk_of(cpus: int, disk: object) -> int:
    """The disk in GiB of `cpus` cores; a disk given in GiB (an integer or its text, `30` or `30GiB`) must be exactly
    `DISK_GIB_PER_CPU` per core (`disk <v> is not 15 GiB per core`)."""
    if disk is None:
        return disk_gib(cpus)
    text = str(disk).strip()
    if text.lower().endswith("gib"):
        text = text[:-3].strip()
    if _integer(text) != disk_gib(cpus):
        raise refused(f"disk {shown(disk)} is not {DISK_GIB_PER_CPU} GiB per core")
    return disk_gib(cpus)


def size_label(record: Mapping[str, Any]) -> str | None:
    """How a reader names the size of a record: `N cores / 2N GiB` of its `cpus` and `memory_mib`, else its old size
    name (history), else None."""
    cpus, memory = record.get("cpus"), record.get("memory_mib")
    if type(cpus) is int and cpus > 0:
        gib = memory / 1024 if type(memory) is int else GIB_PER_CPU * cpus
        return f"{cpus} cores / {gib:g} GiB"
    size = record.get("size")
    return size if isinstance(size, str) else None


def cpus_of_record(record: Mapping[str, Any]) -> int | None:
    """The cores of a stored record: its `cpus`, else the cores of its old size name (`OLD_SIZES`), else None."""
    cpus = record.get("cpus")
    if type(cpus) is int and cpus > 0:
        return cpus
    size = record.get("size")
    return OLD_SIZES.get(size) if isinstance(size, str) else None
