"""After-commit work of the contexts area on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `task.links` (`task_id`; `agent_hub.sessions.taskstate.LINKS_SIGNAL`): a task closed or opened again, another person
  is responsible for it, an obligation of it opened or moved on, or a device's replay of its link marked links same. The
  stored states and figures of the pull request links are worked out from it (`agent_hub.contexts.linkstates`), so the
  job `contexts.link_states` begins its pass now instead of at its interval (KONZEPT E-105). No statement and
  no call: the emitter's request is not longer for it, and several signals before the pass begins are one pass.
  With `wg_id`, `epoch` and `tag` that link became another task's (`agent_hub.contexts.store.take_adopted`): the pass
  works it out with the totals of both tasks whatever its state, as it looks only for links that go on by itself.
- `link.involved` (`wg_id`, `epoch`, `tag`; `agent_hub.contexts.involvement.INVOLVED_SIGNAL`): a task took part in the
  pull request of that link, so it may be the watching one of a link that ended and owes an obligation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.contexts import linkstates
from agent_hub.contexts.involvement import INVOLVED_SIGNAL
from agent_hub.sessions.taskstate import LINKS_SIGNAL


def on_task_links(_name: str, ids: Mapping[str, Any]) -> None:
    """`task.links`: the pass that works out every link that goes on, those of this task that owe an obligation, and the
    link named."""
    linkstates.TASKS.add([UUID(str(ids["task_id"]))])
    if "tag" in ids:
        linkstates.ASKED.add(ids["wg_id"], [(ids["epoch"], ids["tag"])])
    linkstates.wake_named()


def on_involved(_name: str, ids: Mapping[str, Any]) -> None:
    """`link.involved`: the link is worked out whatever its state; the route wakes the pass after it."""
    linkstates.ASKED.add(ids["wg_id"], [(ids["epoch"], ids["tag"])])


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    LINKS_SIGNAL: [on_task_links],
    INVOLVED_SIGNAL: [on_involved],
}
