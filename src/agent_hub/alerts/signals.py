"""The signals the alerts area follows (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`, ADR-4754).

A device that connected or lost its connection (`device.presence`), one that became an active device
(`device.certified`) and one that is none any more (`device.retired`, `device.decertified`) wake the job
`alerts.connections`, which judges the rule about the connections at once (KONZEPT E-105). The emitter only wakes the job: nothing is read or judged in its thread. A signal and a wake
stay in their process, so no hub process of another release is told anything new.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from agent_hub.alerts.jobs import CONNECTIONS
from agent_hub.jobs import wake
from agent_hub.signals import Ids, Subscriber


def on_connection(_name: str, _ids: Ids) -> None:
    """The connection of a device changed, or a device came or left."""
    wake(CONNECTIONS)


SUBSCRIBERS: Mapping[str, Sequence[Subscriber]] = {
    "device.presence": [on_connection],
    "device.certified": [on_connection],
    "device.retired": [on_connection],
    "device.decertified": [on_connection],
}
