"""After-commit work of the operations page on internal signals (ADR-027 section 4, ADR-4753): `device.presence` and
`device.capacity` (`agent_hub.stream.presence`) say that a device came or went, or reported another capacity, which can
restrict it, and `device.reachable` (`agent_hub.outbox.handlers_metrics`) that its newest sample changed whether it is
reachable. So the collection runs now and an open page shows it in under a second. The subscriber only wakes the job and
never holds up the emitter; however many devices report at once, the passes keep `agent_hub.ops.SPACING_SECONDS`
apart."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.jobs import wake
from agent_hub.ops import COLLECT_JOB


def on_device(_name: str, _ids: Mapping[str, Any]) -> None:
    """`device.presence`, `device.capacity`, `device.reachable`: collect the items again."""
    wake(COLLECT_JOB)


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    "device.presence": [on_device],
    "device.capacity": [on_device],
    "device.reachable": [on_device],
}
