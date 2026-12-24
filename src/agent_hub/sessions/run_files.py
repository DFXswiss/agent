"""The result files of a test run (ADR-2488, the switch `test_run_files`).

A `test.run` names files of its work folder (`files`); the device takes them out of the run's VM before it deletes it
and keeps them, sealed with the task's key, for a later run of the same task (`files_from`). The hub stores no copy,
also no sealed one (owner decision of 2026-12-12), but it owns the limits (rule E-76): `policy` is the value of
`test_run_files` in the device state while the switch is on, else None (the runner then refuses a run that names files).
The runner has no value of its own (`agent_runner.workvm.resultfiles`). Constants: no statement of the database is
behind them (ADR-1191).
"""

from __future__ import annotations

from agent_hub.features import TEST_RUN_FILES, Switches

MIB = 1024 * 1024
MAX_FILES = 2000
"""The most files one run hands over (coverage data, reports and traces of one part of a suite)."""
MAX_BYTES = 256 * MIB
"""The most bytes of one run: half of what a workspace may hold in a VM (`agent_runner.workvm.sync.MAX_BYTES`), which
the files of the earlier runs share with the checkout in the run that combines them."""
TASK_BYTES = 2048 * MIB
"""The most bytes the runs of one task keep on a device."""
DEVICE_BYTES = 16 * 1024 * MIB
"""The most bytes the runs of all tasks keep on a device together: eight tasks at their limit, a small part of a
device's disk."""
KEEP_SECONDS = 24 * 3600
"""How long the files of a run are kept from its end: a suite's parts and their combination belong to one day's work."""


def policy(switches: Switches | None) -> dict[str, int] | None:
    """The `test_run_files` of the device state: the limits while the switch `test_run_files` is on, else None."""
    if switches is None or not switches.enabled(TEST_RUN_FILES):
        return None
    return {
        "max_files": MAX_FILES,
        "max_bytes": MAX_BYTES,
        "task_bytes": TASK_BYTES,
        "device_bytes": DEVICE_BYTES,
        "keep_seconds": KEEP_SECONDS,
    }
