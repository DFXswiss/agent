"""After-commit work of the hub's CI controller on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `task.links` (`task_id`; `agent_hub.sessions.taskstate.LINKS_SIGNAL`): a task closed or opened again, got
  another assignee, or what ties it to a pull request moved or was sent again. Whether a task
  leads a pull request, and so whether its light checks wait for a Review 1 (`store.UNLED`), follows from the state of
  its tasks, and no change of the pull request tells that: `cicontrol.plan` begins its pass now instead of at its
  interval (KONZEPT E-105). That pass opens the head of one no task leads any more, or wakes the next one for the end of
  its wait (`store.settles`). No statement and no call: the emitter's request is not longer for it, and several signals
  before the pass begins are one pass.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.cicontrol import PLAN_JOB
from agent_hub.jobs import wake
from agent_hub.sessions.taskstate import LINKS_SIGNAL


def on_task_links(_name: str, _ids: Mapping[str, Any]) -> None:
    """`task.links`: the pass that takes the heads of the pull requests no task leads."""
    wake(PLAN_JOB)


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {LINKS_SIGNAL: [on_task_links]}
