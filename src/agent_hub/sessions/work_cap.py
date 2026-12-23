"""The most cores of a work VM (ADR-1836 and ADR-2054, the switches `work_vm_one_core` and `work_vm_one_core_all`).

The owner's short-term decision of 2026-12-19: while `work_vm_one_core` is on, an ordinary work VM - the task and
session VMs of `workvm.request`, `workvm_exec` and `workvm_browse`, of main sessions and subagents alike, and the
platform browser - has exactly one core. The two kinds of test VM keep the sizes of the class table: the one-run test VM
of `test.run` (scope `run`) and the VM of a CI check (scope `ci`), both started by the runner's own executors, never by
a size a session names. The Claude session hosts (`session_vm_cpus`, the placement of subagents), the login VMs of
the providers and the dedicated Macs are not touched, and neither is the catalogue `contracts/vm/packages.json` nor a
device's `decisions.workvm.max_size`.

The owner's decision of 2026-12-22 (KONZEPT E-97, ADR-2054), in the owner's words: "das ist ein problem, es sollen nur
1 core arbeits vm erlaubt sein". While `work_vm_one_core_all` is on, every work VM has exactly one core, the test VM of
one `test.run` included: the device state names the cap also when `work_vm_one_core` is off (the new switch implies
it), the scopes add `run`, and the hub's admission of work starts refuses a ticket of the kind `work` above the cap
(`start_cap`, `start_refused`), whatever the device asks. The rule does not touch the VM of one CI check (kind and
scope `ci`), which keeps its cores, or a login VM.

The hub names the cap in the device state (`work_max_cpus`); the device applies it and has none of its own (rule E-76,
ADR-820). Switching it off is the one line of the switch in `agent_hub/features.json`: the device state then names null
and the sizes of the class table apply again.

`report_vm_purpose` tells the runner that this hub takes the purpose of a work VM in its metric samples (ADR-1836
section 4): the runner names it only while the device state carries the field, so a newer runner never sends a field an
older hub refuses.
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


WORK_CAP_SCOPES = ("task", "session", "browser")
"""The scopes of the ordinary work VMs the cap of `work_vm_one_core` holds for: the task and session VMs of
`workvm.request`, `workvm_exec` and `workvm_browse` (main sessions and subagents) and the platform browser. Not the
test VM of one `test.run` (`run`), the VM of one CI check (`ci`) or a login VM (`login`): the runner sets those scopes
itself, never a caller."""
ALL_WORK_SCOPES = (*WORK_CAP_SCOPES, "run")
"""The scopes the cap holds for while `work_vm_one_core_all` is on (ADR-2054): the ordinary ones and the test VM of one
`test.run`. Never `ci` or `login`."""
WORK = "work"
"""The kind of a work start (`POST /v1/device/work-start`) that `start_cap` caps; the kind `ci` never is."""
RUN = "run"
"""The kind of the start of a placed test run (ADR-1776), which `start_cap` caps as well: its VM is the test VM of one
`test.run`."""
CAPPED_KINDS = (WORK, RUN)
CAP = "cap"
"""The reason of the final answer `impossible` to a work start above the cap (`start_refused`)."""
RULE = "owner decision of 2026-12-22, KONZEPT E-97, ADR-2054"
"""Where the rule of `work_vm_one_core_all` is recorded, named in every refusal of it."""


def all_work(switches: Switches | None) -> bool:
    """The cap holds for every work VM, `test.run` included (`work_vm_one_core_all`, ADR-2054)."""
    return switches is not None and switches.enabled(WORK_VM_ONE_CORE_ALL)


def work_max_cpus(switches: Switches | None) -> int | None:
    """`work_max_cpus` of the device state: `WORK_MAX_CPUS` while either switch is on (`work_vm_one_core_all` implies
    the cap), else None (the class table applies)."""
    if switches is None or not (switches.enabled(WORK_VM_ONE_CORE) or all_work(switches)):
        return None
    return WORK_MAX_CPUS


def work_cap_scopes(switches: Switches | None) -> list[str] | None:
    """`work_cap_scopes` of the device state: the scopes the cap holds for while a switch of it is on, with `run` while
    `work_vm_one_core_all` is on, else None."""
    if work_max_cpus(switches) is None:
        return None
    return list(ALL_WORK_SCOPES if all_work(switches) else WORK_CAP_SCOPES)


def start_cap(switches: Switches | None, kind: str) -> int | None:
    """The most cores the hub admits for a work start of `kind` (ADR-2054): `WORK_MAX_CPUS` for the kind `work` while
    `work_vm_one_core_all` is on, else None (the class table of the device decides as before). A ticket of the kind
    `work` comes from every VM of a session the runner starts through the hub - task, session, subagent, browser and
    the test VM of `test.run` -, so no scope a device names moves a start out of it; the kind `run` of a placed test run
    (ADR-1776) is that test VM's start and is capped alike."""
    if kind not in CAPPED_KINDS or not all_work(switches):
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
        "message": f"{vm_size.WORK_SENTENCE} This start asks for {cpus}; the test VM of test.run is a work VM too. Ask"
        f" again without a size or with cpus {cap}, and lower a resource declaration (agent-resources) to cpus={cap}"
        f" or remove it. A test that cannot run on {cap} core and its 2 GiB of RAM is an open decision of the owner.",
    }
