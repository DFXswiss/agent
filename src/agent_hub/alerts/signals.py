"""The events that begin an evaluation of the alert rules at once (ADR-4754, KONZEPT E-105).

The connection of a device is an event the hub itself knows: `device.presence` says that one came or went (also that its
heartbeat ended), `device.retired` and `device.decertified` that one counts no more. Each wakes the job `alerts.evaluate`
(`agent_hub.alerts.jobs.tell`) in the process that announces it, after its commit; every hub process that holds device
sockets runs the job, so nothing travels between processes and one of an earlier release meets no frame it does not know.
The other rules judge figures the hub samples; they announce nothing and keep the job's interval.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.alerts import jobs


def on_device(_name: str, _ids: Mapping[str, Any]) -> None:
    """A device came, went or counts no more: the next evaluation begins now."""
    jobs.tell()


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    "device.presence": [on_device],
    "device.retired": [on_device],
    "device.decertified": [on_device],
}
