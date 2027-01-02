"""The VM the hub of a test names for a session (rule E-110, `agent_runner.vm.named`) on the wire.

- `vm_wire(vm)` is the order as the hub sends it (`sessions[].vm`, `child_vm`).
- `without_named(answer)` is an answer of the hub for the check against the contract files: the two fields belong to the
  hub's half of the change (#5888), which brings their contract. The runner's own strict reading of them is tested in
  `tests/platform/runner/vm/test_placement.py`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.vm.named import IMAGE, NamedVm, NewVm

SIZE = NewVm(cpus=4, memory_mib=8192, disk_gib=60)


def vm_wire(vm: NamedVm | None) -> dict[str, Any] | None:
    if vm is None:
        return None
    create = None if vm.create is None else {**vm.create.__dict__, "image": IMAGE}
    return {"id": vm.id, "create": create}


def without_named(answer: Any) -> Any:
    """`answer` without `child_vm` and the `vm` of each listed session (module docstring)."""
    if not isinstance(answer, Mapping):
        return answer
    found = {key: value for key, value in answer.items() if key != "child_vm"}
    if isinstance(found.get("sessions"), list):
        found["sessions"] = [
            {key: value for key, value in item.items() if key != "vm"} if isinstance(item, Mapping) else item
            for item in found["sessions"]
        ]
    return found
