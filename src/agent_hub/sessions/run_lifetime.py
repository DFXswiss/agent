"""The hard lifetime of a disposable test or CI VM (ADR-1849, the switch `run_vm_lifetime`).

The owner fixed one upper bound for the VM of one `test.run` and the VM of one CI check or central build: 90 minutes
from its allocation, including its start, the transfer of the workspace or head archive and every setup step, never
the time it waited in the device's queue before. The hub owns the whole policy (rule E-76): `policy` is the value of
`run_vm_lifetime` in the device state - the bound (`limit_seconds`), the window before its end for the output tail and
memory timeline of the ended job (`finalize_seconds`) and the window for the deletion of the VM (`teardown_seconds`) -
while the switch is on, else None (the runner then keeps its behaviour of before). The runner applies it on the host's
own clock, also while it does not reach the hub, and has no value of its own (`agent_runner.workvm.lifetime`).
Constants: no statement of the database is behind them, so the device state answers as before (ADR-1191).
"""

from __future__ import annotations

from agent_hub.features import RUN_VM_LIFETIME, Switches

LIMIT_SECONDS = 5400
"""90 minutes: the owner's fixed maximum life of a test or CI VM (decision of 2026-12-19)."""
FINALIZE_SECONDS = 60
"""The most time the output tail and the memory timeline of an ended job may take before the VM goes."""
TEARDOWN_SECONDS = 60
"""The time kept for the deletion of the VM before its deadline: deletions took 1.35 s median and 9.9 s at most in the
24 hours to 2026-12-19 19:15 Zurich time (213 of 213 test VMs)."""


def policy(switches: Switches | None) -> dict[str, int] | None:
    """The `run_vm_lifetime` of the device state: the bound and its two windows while the switch `run_vm_lifetime` is
    on, else None."""
    if switches is None or not switches.enabled(RUN_VM_LIFETIME):
        return None
    return {
        "limit_seconds": LIMIT_SECONDS,
        "finalize_seconds": FINALIZE_SECONDS,
        "teardown_seconds": TEARDOWN_SECONDS,
    }
