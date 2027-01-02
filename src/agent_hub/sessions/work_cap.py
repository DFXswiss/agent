"""The most cores of a work VM (ADR-1836 and ADR-2054, the switches `work_vm_one_core` and `work_vm_one_core_all`).

The owner's short-term decision of 2026-12-19: while `work_vm_one_core` is on, an ordinary work VM - the task and
session VMs of `workvm.request`, `workvm_exec` and `workvm_browse`, of main sessions and subagents alike, and the
platform browser - has exactly one core. The two kinds of test VM keep the sizes of the class table: the one-run test VM
of `test.run` (scope `run`) and the VM of a CI check (scope `ci`), both started by the runner's own executors, never by
a size a session names. The Claude session hosts (`session_vm_cpus`, the placement of subagents), the login VMs of
the providers and the dedicated Macs are not touched, and neither is the catalogue `contracts/vm/packages.json` nor a
device's `decisions.workvm.max_size`.

The owner's decision of 2026-12-22 (KONZEPT E-97, ADR-2054), in the owner's words: "das ist ein problem, es sollen nur
1 core arbeits vm erlaubt sein". While `work_vm_one_core_all` is on, the device state names the cap also when
`work_vm_one_core` is off (the switch implies it), and the hub's admission of work starts refuses a ticket of the kind
`work` above the cap (`start_cap`, `start_refused`), whatever the device asks. The words are about work VMs only: #2054
counted the test VM of `test.run` among them, a wrong reading of the owner's words, corrected on 2026-12-24 ("test vm
sollen beliegib viele kerne haben dürfen"). So no scope `run` is capped, no ticket of the kind `run` (ADR-1776), and
no ticket of the kind `work` whose source names it the test VM (scope `run`) while its session runs a `test.run`
(`agent_hub.capacity.starts._exempt`); every other start of that session stays capped. The rule does not touch the VM
of one CI check (kind and scope `ci`) or a login VM either.

The hub names the cap in the device state (`work_max_cpus`); the device applies it and has none of its own (rule E-76,
ADR-820). Switching it off is the one line of the switch in `agent_hub/features.json`: the device state then names null
and the sizes of the class table apply again.

`report_vm_purpose` tells the runner that this hub takes the purpose of a work VM in its metric samples (ADR-1836
section 4): the runner names it only while the device state carries the field, so a newer runner never sends a field an
older hub refuses.

`work_start_scope` tells the runner that this hub takes the scope of a work start (`POST /v1/device/work-start`,
`scope`) and names it in the orders of a placement (`work_placements`, `scope`): the runner names it only while the
device state carries the field (and asks once more without it when a hub refuses it), and as the target of a placement
takes an order without it for an ordinary work VM only then (contracts/changes/ML-18-PLACED-VM-SCOPE.md).
"""

from __future__ import annotations

from typing import Any

from agent_hub import vm_size
from agent_hub.features import WORK_VM_ONE_CORE, WORK_VM_ONE_CORE_ALL, Switches

WORK_MAX_CPUS = max(vm_size.WORK_CPUS)
"""The cores of a work VM while a switch of the cap is on: the work-VM view of the catalogue (`work_vm.cpus`), 1."""
REPORT_VM_PURPOSE = True
"""The value of `report_vm_purpose` in every device state of this hub."""
REPORT_VM_ASSIGNMENT = True
"""The value of `report_vm_assignment` in every device state of this hub: it takes the `assignment` of a work VM
sample (contracts/changes/FLEET-ASSIGNMENT.md); the runner names it only while the field is there."""
REPORT_JOB_DISK = True
"""The value of `report_job_disk` in every device state of this hub: it takes the `disk` of an item `job_memory`
(contracts/changes/JOB-DISK.md); the runner asks its work VMs for it only while the field is there."""
REPORT_RUN_REMAINS = True
"""The value of `report_run_remains` in every device state of this hub: it takes the remains of ended test runs
(`run_remains`, `run_remains_bytes`) of a device sample (contracts/changes/PR-5940.md); the runner names them only while
the field is there."""
WORK_START_SCOPE = True
"""The value of `work_start_scope` in every device state of this hub: it takes the `scope` of a work start and names it
in `work_placements` (contracts/changes/ML-18-PLACED-VM-SCOPE.md); the runner names it only while the field is there."""


WORK_CAP_SCOPES = ("task", "session", "browser")
"""The scopes of the work VMs the cap holds for: the task and session VMs of `workvm.request`, `workvm_exec` and
`workvm_browse` (main sessions and subagents) and the platform browser. Not the test VM of one `test.run` (`run`), the
VM of one CI check (`ci`) or a login VM (`login`): the runner sets those scopes itself, never a caller."""
WORK = "work"
"""The one kind of a work start (`POST /v1/device/work-start`) that `start_cap` caps; the kinds `ci` and `run` never
are."""
CAP = "cap"
"""The reason of the final answer `impossible` to a work start above the cap (`start_refused`)."""
RULE = "owner decision of 2026-12-22, KONZEPT E-97, ADR-2054"
"""Where the rule of `work_vm_one_core_all` is recorded, named in every refusal of it."""


def all_work(switches: Switches | None) -> bool:
    """The hub's admission holds the cap as well (`work_vm_one_core_all`, ADR-2054)."""
    return switches is not None and switches.enabled(WORK_VM_ONE_CORE_ALL)


def work_max_cpus(switches: Switches | None) -> int | None:
    """`work_max_cpus` of the device state: `WORK_MAX_CPUS` while either switch is on (`work_vm_one_core_all` implies
    the cap), else None (the class table applies)."""
    if switches is None or not (switches.enabled(WORK_VM_ONE_CORE) or all_work(switches)):
        return None
    return WORK_MAX_CPUS


def work_cap_scopes(switches: Switches | None) -> list[str] | None:
    """`work_cap_scopes` of the device state: the scopes the cap holds for while a switch of it is on, else None."""
    return None if work_max_cpus(switches) is None else list(WORK_CAP_SCOPES)


def start_cap(switches: Switches | None, kind: str) -> int | None:
    """The most cores the hub admits for a work start of `kind` (ADR-2054): `WORK_MAX_CPUS` for the kind `work` while
    `work_vm_one_core_all` is on, else None (the class table of the device decides). A ticket of the kind `work` comes
    from every VM of a session the runner starts through the hub, so no scope a device names moves a start out of it;
    the start of a `test.run`'s test VM, which has this kind too, is told apart by its source's word together with the
    hub's own record of the operation (`agent_hub.capacity.starts._exempt`)."""
    if kind != WORK or not all_work(switches):
        return None
    return WORK_MAX_CPUS


def start_refused(cpus: int, cap: int) -> dict[str, Any]:
    """The final answer to a work start of `cpus` cores above `cap` (`contracts/api/device-work-start.response.json`):
    the state `impossible` with the reason `cap`, the cores asked and allowed, and a message that names the rule and
    what the requester can do (printable ASCII, at most 400 characters)."""
    return {
        "state": "impossible",
        "reason": CAP,
        "cpus": cpus,
        "max_cpus": cap,
        "message": f"{vm_size.WORK_SENTENCE} This start asks for {cpus}. Ask again without a size or with cpus {cap},"
        f" and lower a resource declaration (agent-resources) to cpus={cap} or remove it. Tests run in a test VM of"
        f" test.run, which this rule does not cap.",
    }
