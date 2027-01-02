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


def test_the_device_list_prints_the_newest_refused_vm_start() -> None:
    """ADR-5880: the row carries `vm_refusal` as the hub sends it, and none while the hub sends none or no object."""
    refusal = {
        "resource": "memory",
        "need_mib": 8400,
        "free_mib": 8192,
        "refused_at": "2027-01-02T10:15:00.000Z",
        "changed_at": None,
    }
    assert devices._hub_row({"online": True, "vm_refusal": refusal})["vm_refusal"] == refusal
    assert "vm_refusal" not in devices._hub_row({"online": True})
    assert "vm_refusal" not in devices._hub_row({"online": True, "vm_refusal": "memory"})
