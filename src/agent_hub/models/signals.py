"""After-commit work of the models area on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `access.pending` (no IDs): a committed request or device push wrote open rows of `hub.access_pending`; a thread of
  the notification worker of their own decides them right after the answer (`agent_hub.models.pending.drain`).
- `access.pending_child` (no IDs): the same for the first decision of a subagent, on another thread, so it waits for no
  decision made again.
- `access.candidate_rows` (`org`, `owner` or `platform`): a committed write moved prepared candidate lists; the
  notification worker builds them right after the answer (`agent_hub.models.candidate_rows.after_answer`, ADR-1963).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from agent_hub import signals
from agent_hub.models import candidate_rows, pending

SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    pending.SIGNAL: [pending.on_pending],
    pending.CHILD_SIGNAL: [pending.on_pending_child],
    candidate_rows.SIGNAL: [candidate_rows.on_moved],
}
