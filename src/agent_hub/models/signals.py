"""After-commit work of the models area on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `access.pending` (no IDs): a committed request or device push wrote open rows of `hub.access_pending`; the
  notification worker decides them right after the answer (`agent_hub.models.pending.drain`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from agent_hub import signals
from agent_hub.models import pending

SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {pending.SIGNAL: [pending.on_pending]}
