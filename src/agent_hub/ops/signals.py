"""After-commit work of the operations page on internal signals (ADR-027 section 4, ADR-4753): `device.presence`,
`device.renewed` and `device.capacity` (`agent_hub.stream.presence`) say that a device came or went, connected anew
while it was still online - with another runner version or name, perhaps -, or reported another capacity, which can
restrict it, and `device.reachable` (`agent_hub.outbox.handlers_metrics`) that its newest sample changed whether it is
reachable. So the collection runs now and an open page shows it in under a second. A connection can also bring another
name of the device, which the line of a firing alert shows, so it wakes the job of the alerts too. The subscribers only
wake the jobs and never hold up the emitter; however many devices report at once, the passes keep
`agent_hub.ops.SPACING_SECONDS` apart."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.jobs import wake
from agent_hub.ops import ALERTS_JOB, COLLECT_JOB, told


def on_device(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.capacity`, `device.reachable`: collect the items again."""
    told.about(COLLECT_JOB, ids["device_id"])
    wake(COLLECT_JOB)


def on_connection(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.presence`, `device.renewed`: collect the items and store the lines of the alerts again."""
    for job in (COLLECT_JOB, ALERTS_JOB):
        told.about(job, ids["device_id"])
        wake(job)


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    "device.presence": [on_connection],
    "device.renewed": [on_connection],
    "device.capacity": [on_device],
    "device.reachable": [on_device],
}
