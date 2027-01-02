"""After-commit work of the platform overview on internal signals (ADR-027 section 4): `device.vms`
(`agent_hub.outbox.handlers_vm.CHANGED`) says that a device reported another state of a VM or another set of goldens, so
an open overview is built again at once and its readers are told (`agent_hub.platform.fleet_store.changed`, rule E-105).
The subscriber only wakes the builder and never holds up the emitter."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.outbox.handlers_vm import CHANGED
from agent_hub.platform import fleet_store


def on_vms(_name: str, _ids: Mapping[str, Any]) -> None:
    fleet_store.changed()


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {CHANGED: [on_vms]}
