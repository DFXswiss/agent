"""The coordinator's step after a turn (ADR-027 section 4, ADR-3487 amendment "The step runs in a job of its own").

`session.rested` (`task_id`; `agent_hub.sessions.transitions.record_all`): the turn of a session of the task ended, or
the session did. The task is noted for the job `coordinator.step` (`agent_hub.coordinator.noted`), so its next job does
not wait for the sweep. The note is one entry in memory, on the emitter's thread; whether the task is in the mode is
read by the job.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.coordinator import noted
from agent_hub.sessions.transitions import RESTED_SIGNAL


def on_rested(_name: str, ids: Mapping[str, Any]) -> None:
    """`session.rested`: the task's next step."""
    noted.note_task(ids["task_id"])


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {RESTED_SIGNAL: [on_rested]}
