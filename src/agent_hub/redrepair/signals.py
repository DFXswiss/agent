"""The moments of other areas a repair waits for (ADR-4983, points 6 and 8; ADR-027 section 4; E-105).

- `session.ready` (`task_id`): a session of the task waits for its first prompt. `session.rested` (`task_id`): a turn of
  a session ended, or the session did. Both come after the commit of the transition (`agent_hub.sessions.transitions`).
  The task is noted for the job `redrepair.tell`, which tells the device when a message waits for the task and wakes the
  sweep when its repair names the wait for the start; without it both would wait for a timer.
- `measuring.moved` with `run_id`: a measuring run got its plan, moved on or ended (`agent_hub.measuring.rules.MOVED`).
  A repair of expired rows is tied to such a run, so the sweep looks at it at once. What happened to a single VM
  (`job_id`) changes no repair.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import redrepair, signals
from agent_hub.measuring.rules import MOVED
from agent_hub.sessions.transitions import READY_SIGNAL, RESTED_SIGNAL


def on_free(_name: str, ids: Mapping[str, Any]) -> None:
    redrepair.free(ids["task_id"])


def on_run(_name: str, ids: Mapping[str, Any]) -> None:
    if ids.get("run_id") is not None:
        redrepair.announce()


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    READY_SIGNAL: [on_free],
    RESTED_SIGNAL: [on_free],
    MOVED: [on_run],
}
