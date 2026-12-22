"""`agent-platform device list` prints the hub's judgment of a device's start failures (rule E-78 point 6, task
01a29cae): the row of a device carries `start_failures` as the hub sends it, and nothing when an older hub sends none
or a value that is no object."""

from __future__ import annotations

from agent_platform import devices


def test_the_device_list_prints_the_start_failures_the_hub_judged() -> None:
    judged = {"count": 17, "failing": True, "threshold": 3, "window_seconds": 1800}
    row = devices._hub_row({"online": True, "start_failures": judged})
    assert row["start_failures"] == judged
    assert "start_failures" not in devices._hub_row({"online": True})
    assert "start_failures" not in devices._hub_row({"online": True, "start_failures": 17})
