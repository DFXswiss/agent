"""The most cores of an ordinary work VM (ADR-1836, the switch `work_vm_one_core`).

The owner's short-term decision of 2026-12-19: while the switch is on, an ordinary work VM - the task and session VMs of
`workvm.request`, `workvm_exec` and `workvm_browse`, of main sessions and subagents alike, and the platform browser - has
exactly one core. The two kinds of test VM keep the sizes of the class table: the one-run test VM of `test.run` (scope
`run`) and the VM of a CI check (scope `ci`), both started by the runner's own executors, never by a size a session
names. The Claude session hosts (`session_vm_cpus`, the placement of subagents), the login VMs of the providers and the
dedicated Macs are not touched, and neither is the catalogue `contracts/vm/packages.json` nor a device's
`WORKVM_MAX_CPUS`.

The hub names the cap in the device state (`work_max_cpus`); the device applies it and has none of its own (rule E-76,
ADR-820). Switching it off is the one line of the switch in `agent_hub/features.json`: the device state then names null
and the sizes of the class table apply again.

`report_vm_purpose` tells the runner that this hub takes the purpose of a work VM in its metric samples (ADR-1836
section 4): the runner names it only while the device state carries the field, so a newer runner never sends a field an
older hub refuses.
"""

from __future__ import annotations

from agent_hub.features import WORK_VM_ONE_CORE, Switches

WORK_MAX_CPUS = 1
"""The cores of an ordinary work VM while the switch is on."""
REPORT_VM_PURPOSE = True
"""The value of `report_vm_purpose` in every device state of this hub."""


def work_max_cpus(switches: Switches | None) -> int | None:
    """`work_max_cpus` of the device state: `WORK_MAX_CPUS` while the switch is on, else None (the class table
    applies)."""
    if switches is None or not switches.enabled(WORK_VM_ONE_CORE):
        return None
    return WORK_MAX_CPUS
