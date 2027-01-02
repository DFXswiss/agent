"""The coordinator's step after a turn (ADR-027 section 4, ADR-3487 amendment "The step runs in a job of its own").

- `session.rested` (`task_id`; `agent_hub.sessions.transitions.record_all`): the turn of a session of the task ended, or
  the session did.
- `task.state` (`task_id`, `state`; `agent_hub.sessions.taskstate`) with a state in which nobody of the task works
  (`RESTS`): the last operation a resting session waited for ended, or the task was closed, so the pull requests it
  drove need another leader (ADR-1417, addendum "The way back").

Both note the task for the job `coordinator.step` (`agent_hub.coordinator.noted`), so neither its next job nor the
notice that the hub no longer leads a pull request waits for a sweep. The note is one entry in memory, on the emitter's
thread; whether the task is in the mode is read by the job.

`log.appended` (`org_id`; `agent_hub.orgs.routes`): an entry of the membership log can change who reads which workgroup,
so the open pull requests per responsible person are counted for the present access at once
(`agent_hub.coordinator.readers`). One entry in memory as well.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.coordinator import noted, readers
from agent_hub.sessions.derive import CLOSED, FAILED, IDLE
from agent_hub.sessions.taskstate import SIGNAL as TASK_STATE
from agent_hub.sessions.transitions import RESTED_SIGNAL

RESTS = frozenset({IDLE, FAILED, CLOSED})


def on_rested(_name: str, ids: Mapping[str, Any]) -> None:
    """`session.rested`: the task's next step."""
    noted.note_task(ids["task_id"])


def on_task_state(_name: str, ids: Mapping[str, Any]) -> None:
    """`task.state`: the next step of a task nobody works on any more."""
    if ids["state"] in RESTS:
        noted.note_task(ids["task_id"])


def on_log_appended(_name: str, ids: Mapping[str, Any]) -> None:
    """`log.appended`: the figures per responsible person of the organization."""
    readers.ask(ids["org_id"])


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    RESTED_SIGNAL: [on_rested],
    TASK_STATE: [on_task_state],
    "log.appended": [on_log_appended],
}
