"""The hard lifetime of a disposable test or CI VM (ADR-1849, the switch `run_vm_lifetime`).

The owner fixed one upper bound for the VM of one `test.run` and the VM of one CI check or central build: 90 minutes
from its allocation, including its start, the transfer of the workspace or head archive and every setup step, never
the time it waited in the device's queue before. The hub owns the bound: `seconds` is the value of
`run_vm_lifetime_seconds` in the device state - `SECONDS` while the switch is on, else None (the runner then keeps its
behaviour of before). The runner applies it on the host's own clock, also while it does not reach the hub, and has no
bound of its own besides the same ceiling (`agent_runner.workvm.lifetime`). A constant: no statement of the database
is behind it, so the device state answers as before (ADR-1191).
"""

from __future__ import annotations

from agent_hub.features import RUN_VM_LIFETIME, Switches

SECONDS = 5400
"""90 minutes: the owner's fixed maximum life of a test or CI VM (decision of 2026-12-19)."""


def seconds(switches: Switches | None) -> int | None:
    """The `run_vm_lifetime_seconds` of the device state: `SECONDS` while the switch `run_vm_lifetime` is on, else
    None."""
    if switches is None or not switches.enabled(RUN_VM_LIFETIME):
        return None
    return SECONDS
