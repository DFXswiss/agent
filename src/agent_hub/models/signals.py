"""After-commit work of the models area on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `access.pending` (no IDs): a committed request or device push wrote open rows of `hub.access_pending`; the
  notification worker decides them right after the answer (`agent_hub.models.pending.drain`)
  and then continues the tasks that waited for a login (`agent_hub.sessions.model_wake.on_access`, ADR-4686).
- `access.candidate_rows` (`org`, `owner` or `platform`): a committed write moved prepared candidate lists; the
  notification worker builds them right after the answer (`agent_hub.models.candidate_rows.after_answer`, ADR-1963).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from agent_hub import signals
from agent_hub.models import candidate_rows, pending
from agent_hub.sessions import model_wake

SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    pending.SIGNAL: [pending.on_pending, model_wake.on_access],
    candidate_rows.SIGNAL: [candidate_rows.on_moved],
}
