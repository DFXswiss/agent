"""After-commit work of the contexts area on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `task.links` (`task_id`; `agent_hub.sessions.taskstate.LINKS_SIGNAL`): a task closed or opened again, another person
  is responsible for it, an obligation of it opened or moved on, or a device's replay of its link marked links same. The
  stored states and figures of the pull request links are worked out from it (`agent_hub.contexts.linkstates`), so the
  job `contexts.link_states` begins its pass now instead of at its interval (KONZEPT E-105). No statement and
  no call: the emitter's request is not longer for it, and several signals before the pass begins are one pass.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.contexts import linkstates
from agent_hub.sessions.taskstate import LINKS_SIGNAL


def on_task_links(_name: str, ids: Mapping[str, Any]) -> None:
    """`task.links`: the pass that works out every link that goes on, and those of this task that owe an obligation."""
    linkstates.TASKS.add([UUID(str(ids["task_id"]))])
    linkstates.wake()


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {LINKS_SIGNAL: [on_task_links]}
