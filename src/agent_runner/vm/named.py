"""The VM the hub names for a session (rule E-110, 05-runner.md section 3.3; feature `vm.named`).

The hub decides the VM of every session; the device carries out exactly this one. The order has one form in both places
it comes in - the entry of the session in the device state (`sessions[].vm`, 03-api.md section 4.6.1) and the answer of
an accepted `subagent.request` (`child_vm`):

    {"id": "vm-1a2b3c4d", "create": null}
    {"id": "vm-1a2b3c4d", "create": {"cpus": 4, "memory_mib": 8192, "disk_gib": 60, "image": "session"}}

`create` null: the VM exists on the device. Otherwise it is made under this ID, with this size, from the newest golden
the device holds for sessions (`image`), unless the device has it already. `parse` reads the closed form and refuses
every other one; null or no value at all is no decision (`MISSING`): the session is refused, and the device never puts a
VM of its own choice in its place.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

MISSING = "sessions.vm"
"""The decision the hub left out (`decision_missing sessions.vm`): the entry of a session to start or resume, or the
answer that carries a child session, names no VM."""
IMAGE = "session"
"""The one image a session's VM is made from: the newest ready golden."""
_ID_RE = re.compile(r"vm-[0-9a-f]{8}")
_SIZES = ("cpus", "memory_mib", "disk_gib")


@dataclass(frozen=True)
class NewVm:
    """The size of a VM the hub orders to be made."""

    cpus: int
    memory_mib: int
    disk_gib: int


@dataclass(frozen=True)
class NamedVm:
    """The VM the hub named for a session; `create` None: it exists."""

    id: str
    create: NewVm | None = None


def parse(value: object) -> NamedVm | None:
    """The named VM, None without a decision; `ValueError` with the field for anything that has not the exact form."""
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != {"id", "create"}:
        raise ValueError("vm")
    vm_id, create = value["id"], value["create"]
    if not isinstance(vm_id, str) or _ID_RE.fullmatch(vm_id) is None:
        raise ValueError("vm.id")
    if create is None:
        return NamedVm(vm_id)
    if not isinstance(create, Mapping) or set(create) != {*_SIZES, "image"} or create["image"] != IMAGE:
        raise ValueError("vm.create")
    sizes = [create[name] for name in _SIZES]
    if any(type(size) is not int or size < 1 for size in sizes):
        raise ValueError("vm.create")
    return NamedVm(vm_id, NewVm(*sizes))
