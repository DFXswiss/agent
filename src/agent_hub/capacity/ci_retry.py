"""The retry schedule of the CI controller's checks (`ci_retry` of `GET /v1/device/state`, contracts/changes/
CI-RETRY.md).

The hub decides it and sends it; the controller on a pool device only carries it out (KONZEPT E-76, ADR-820 section 4:
"the retry schedule of an operation as a field", "the thresholds as fields of the device's desired state"). A check
that ended `error` with one of `REASONS` - a fault of the platform's infrastructure, never of the check's command - is
queued again after `BACKOFF_S[n - 1]` seconds (the last value for every later retry), as long as it ran fewer than
`ATTEMPTS` times; its commit status says `pending` "retry <n>/<attempts> after <reason>" meanwhile. A check that
`failed` (its command's exit code), `timed_out` (its command's own time limit) or `passed` is never queued again, and
neither is one `cancelled`. A device that gets no `ci_retry` repeats nothing (no default of its own).

`REASONS` is closed: the refusals of a CI VM (`workvm_unavailable`, `upstream_error` of a start Lima failed,
`device_short`, `volume_failed`, the queue's `timeout`), a VM that stopped answering or was gone (`vm_lost`), the
transfer or start of the command in the VM (`transfer_failed`, `start_failed`), a runner that restarted under a
running check (`runner_restarted`). Each has a producer in the runner's CI area or the controller (a reason no producer
writes is not listed). `timeout` here is the CI VM's capacity queue (`OperationFailed("timeout")` of the work VMs),
never the command's own time limit: that ends a check `timed_out`, which is no `error`.

A run that a restart of the runner cut gave no result, so it does not count (`UNCOUNTED`): the check runs again however
often that happens and is never left `error` by it. The next runner takes a running check over in its VM, so this is the
case of a check that could not be handed over, for example after a reboot (ADR-1929, amendment of 2026-12-30).

A heavy check has a schedule of its own (`heavy`): only one a restart of the runner cut (`HEAVY_REASONS`) runs again by
itself, on the same head after the same wait (ADR-1929, amendment of 2026-12-28). Every other end of a heavy check waits
for a person's command, as before (ADR-902). `HEAVY_ATTEMPTS` bounds a controller from before `uncounted`.
"""

from __future__ import annotations

from typing import Any

ATTEMPTS = 3
"""Runs of one check at most, the first included."""
BACKOFF_S = (60, 300)
"""Seconds before the second run, and before every later one."""
REASONS = (
    "workvm_unavailable",
    "upstream_error",
    "device_short",
    "volume_failed",
    "timeout",
    "vm_lost",
    "transfer_failed",
    "start_failed",
    "runner_restarted",
)
UNCOUNTED = ("runner_restarted",)
"""The ends after which a check runs again without using up one of its runs, light or heavy."""
HEAVY_ATTEMPTS = 2
"""Runs of one heavy check at most, the first included, that end with a counted reason; none is listed today."""
HEAVY_REASONS = ("runner_restarted",)
"""The ends after which a heavy check runs again by itself: only the platform's own restart."""


def policy() -> dict[str, Any]:
    """The field `ci_retry` as every device gets it; a runner before `heavy` or `uncounted` reads past them."""
    return {
        "api": 1,
        "attempts": ATTEMPTS,
        "backoff_s": list(BACKOFF_S),
        "reasons": list(REASONS),
        "uncounted": list(UNCOUNTED),
        "heavy": {"attempts": HEAVY_ATTEMPTS, "reasons": list(HEAVY_REASONS)},
    }
