"""The result files of test runs a device keeps for later runs of the task."""

NEEDS = "20261224093107_test_run_files"
"""The migration this module needs; the daemon refuses to start on a store without it."""


def ready(applied: set[str]) -> bool:
    return NEEDS in applied
