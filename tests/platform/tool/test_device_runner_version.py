"""`agent-platform device list` prints the hub's judgment of the runner version (KONZEPT E-88, ADR-1299): the row of a
device carries `runner_version` as the hub sends it, and nothing when an older hub sends none."""

from __future__ import annotations

from agent_platform import devices


def test_the_device_list_prints_the_runner_version_the_hub_judged() -> None:
    judged = {"state": "below_minimum_version", "running": None, "expected": 1}
    row = devices._hub_row({"online": True, "runner_version": judged})
    assert row["runner_version"] == judged
    assert "runner_version" not in devices._hub_row({"online": True})
    assert "runner_version" not in devices._hub_row({"online": True, "runner_version": "1"})
