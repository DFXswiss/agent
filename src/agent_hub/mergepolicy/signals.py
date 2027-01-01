"""After-commit work of the merge policy area on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `event.appended` (`agent_hub.events.notify`): the hub took a new `settings.workgroup` event of a workgroup, so the
  merge constraints it keeps are those of an older one until the event's publication (`stale`, ADR-1316 D-7): the open
  pages of the workgroup's readers get the live frame `merge_constraints` (`constraints.announce`). In memory only, no
  statement; an event of any other kind does nothing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.mergepolicy import constraints

APPENDED = "event.appended"
"""The signal of every newly stored event after its commit (`agent_hub.events.notify.SIGNAL`)."""


def on_event(_name: str, ids: Mapping[str, Any]) -> None:
    """`event.appended`: a newer settings event of a workgroup (module docstring)."""
    if ids["kind"] == constraints.KIND:
        constraints.announce(UUID(str(ids["org_id"])), UUID(str(ids["scope_id"])))


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {APPENDED: [on_event]}
