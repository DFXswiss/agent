"""The moment a session can take the order of a repair (ADR-4983, point 6; ADR-027 section 4).

`session.ready` (`task_id`): a session of the task waits for its first prompt. `session.rested` (`task_id`): a turn of a
session ended, or the session did. Both come after the commit of the transition (`agent_hub.sessions.transitions`). The
task is noted for the job `redrepair.tell`, which tells the device when a message waits for the task; without it the
order would wait until the device asks by itself (E-105)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import redrepair, signals
from agent_hub.sessions.transitions import READY_SIGNAL, RESTED_SIGNAL


def on_free(_name: str, ids: Mapping[str, Any]) -> None:
    redrepair.free(ids["task_id"])


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {READY_SIGNAL: [on_free], RESTED_SIGNAL: [on_free]}
